"""Etapa 5: tokenização BPE 32k (train.bin/val.bin uint16), contagem tripla de tokens e relatórios."""

import csv
import hashlib
import json
import os
import re
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import tiktoken
from tokenizers import Tokenizer, decoders, models, pre_tokenizers, trainers

from ses_proc.config import CPF_RE, MARKERS, OUT_ROOT, PCDT_BPE_TOKENIZER
from ses_proc.utils import write_json_atomic

RAW_LEAK_RE = re.compile(r"(?i)https?[:/]|www\.|[A-Za-z0-9_%+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9.-]+")

_WORKER_TOK_CL100K = None
_WORKER_TOK_PCDT = None


def _init_count_worker():
    global _WORKER_TOK_CL100K, _WORKER_TOK_PCDT
    _WORKER_TOK_CL100K = tiktoken.get_encoding("cl100k_base")
    if PCDT_BPE_TOKENIZER.is_file():
        _WORKER_TOK_PCDT = Tokenizer.from_file(str(PCDT_BPE_TOKENIZER))


def _count_batch_worker(texts: list[str]) -> tuple[list[int], list[int]]:
    cl_counts = [len(_WORKER_TOK_CL100K.encode_ordinary(t)) for t in texts]
    if _WORKER_TOK_PCDT is not None:
        pcdt_encs = _WORKER_TOK_PCDT.encode_batch(texts, add_special_tokens=False)
        pcdt_counts = [len(e.ids) for e in pcdt_encs]
    else:
        pcdt_counts = [0] * len(texts)
    return cl_counts, pcdt_counts


def _build_audit_samples(out_dir: Path, corpus_rows: list[dict], by_uf: dict, funil: dict, resumo: dict) -> None:
    """Gera README.md e amostras_auditoria.md com amostras reais mantidas, descartadas e antes/depois OCR."""
    lines_aud = ["# Amostras de Auditoria — Base SES Processada\n"]

    lines_aud.append("## 1. Amostras Mantidas no Corpus Final (10 registros)\n")
    step = max(1, len(corpus_rows) // 10)
    for r in corpus_rows[::step][:10]:
        lines_aud.append(
            f"- **`{r['source']}`** (pág. {r['page']}, `{r['tipo']}`, `{r['origem_texto']}` — *{r['titulo'][:70]}*):\n"
            f"  > {r['text'][:260]}\n"
        )

    lines_aud.append("\n## 2. Descartados por Anonimização / Tabelas Nominais / PII\n")
    anon_drop = out_dir / "descartes_anonimizacao.jsonl"
    if anon_drop.is_file():
        cnt = 0
        with anon_drop.open(encoding="utf-8") as f:
            for ln in f:
                o = json.loads(ln)
                lines_aud.append(
                    f"- **`{o.get('uf','')}/{o.get('doc_id','')}`** ({o.get('nivel')}, motivo=`{o.get('motivo')}` — *{str(o.get('titulo',''))[:60]}*)\n"
                )
                cnt += 1
                if cnt >= 10:
                    break

    lines_aud.append("\n## 3. Descartados na Limpeza (1 página, gráficos/tabelas numéricas, bibliografia)\n")
    rev_path = out_dir / "revisao.jsonl"
    if rev_path.is_file():
        by_cat: dict[str, list[dict]] = defaultdict(list)
        with rev_path.open(encoding="utf-8") as f:
            for ln in f:
                o = json.loads(ln)
                m = o.get("motivo", "")
                cat = "1_pagina" if "1_pag" in m else "grafico_tabela" if any(k in m for k in ("grafico", "tabela", "letras", "numerico")) else "outros"
                if len(by_cat[cat]) < 4:
                    by_cat[cat].append(o)
                if sum(len(v) for v in by_cat.values()) >= 12:
                    break
        for cat, items in by_cat.items():
            lines_aud.append(f"\n### Categoria: `{cat}`\n")
            for o in items:
                lines_aud.append(
                    f"- **`{o.get('uf','')}/{o.get('doc_id','')}`** (pág. {o.get('page')}, motivo=`{o.get('motivo')}` — *{str(o.get('titulo',''))[:55]}*):\n"
                    f"  > {str(o.get('trecho',''))[:200]}\n"
                )

    lines_aud.append("\n## 4. Pares Antes vs Depois do CV-OCR em Português (RTX 3070)\n")
    test_ocr = out_dir / "teste_cv_ocr.json"
    if test_ocr.is_file():
        t_obj = json.loads(test_ocr.read_text(encoding="utf-8"))
        for item in t_obj.get("amostras", [])[:5]:
            lines_aud.append(
                f"- **`{item['doc_id']}` pág. {item['pagina']}** (*{item.get('titulo','')[:60]}*, status=`{item['status']}`, conf=`{item['conf']}`):\n"
                f"  - Antes (WinRT en-US): `{item.get('antes_winrt','')[:220]}`\n"
                f"  - Depois (EasyOCR pt): `{item.get('depois_cv_ocr','')[:220]}`\n"
            )

    (out_dir / "amostras_auditoria.md").write_text("\n".join(lines_aud), encoding="utf-8")

    # README.md no padrão de data/pcdt_processado/README.md
    readme = [
        "# SES Estaduais — Base Processada (Grupo 3 / MedLab)\n",
        "Corpus público das 27 Secretarias Estaduais de Saúde processado com pipeline próprio: "
        "pré-filtro documental + reparo de colunas nativas, anonimização-primeiro com descarte de tabelas nominais, "
        "CV-OCR em português na GPU (RTX 3070), limpeza de prosa/gráficos/documentos de 1 página, "
        "deduplicação cruzada contra as bases existentes e interna via MinHashLSH, e tokenização BPE 32k.\n",
        "## Funil e Totais Líquidos (Somente Esta Nova Base)\n",
        "| Indicador | Quantidade |",
        "|---|---:|",
        f"| Documentos de entrada (`corpus_candidato.jsonl`) | {funil['etapa0_pre_layout']['docs_entrada']:,} |",
        f"| Páginas de entrada | {funil['etapa0_pre_layout']['paginas_entrada']:,} |",
        f"| Tokens brutos de entrada (`cl100k_base`) | {funil['etapa0_pre_layout']['tokens_brutos_entrada']:,} |",
        f"| Documentos finais mantidos (líquidos) | {resumo['documentos']:,} |",
        f"| Páginas finais mantidas (líquidas) | {resumo['paginas']:,} |",
        f"| Tokens `cl100k_base` líquidos (somente base SES) | {resumo['tokens_cl100k_base']:,} |",
        f"| Tokens no tokenizador `pcdt_processado` (sem EOS / com EOS) | {resumo['tokens_vocab_pcdt_sem_eos']:,} / {resumo['tokens_vocab_pcdt_sem_eos'] + resumo['paginas']:,} |",
        f"| Tokens BPE local SES 32k (`train` + `val`, com EOS) | {resumo['tokens']['total_com_eos']:,} |",
        f"| Tokens BPE local SES 32k (`train` / `val`, com EOS) | {resumo['tokens']['train']:,} / {resumo['tokens']['val']:,} |",
        f"| Tokens BPE local SES 32k (sem EOS) | {resumo['tokens']['total_sem_eos']:,} |\n",
    ]
    (out_dir / "README.md").write_text("\n".join(readme), encoding="utf-8")


def run(workers: int = 6) -> dict:
    """Executa Etapa 5 e grava BPE, binários uint16, índice, funil e resumo por UF."""
    corpus_path = OUT_ROOT / "corpus.jsonl"
    bpe_dir = OUT_ROOT / "bpe_local"
    bpe_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict] = []
    doc_sources = set()
    by_uf_docs: dict[str, set[str]] = defaultdict(set)
    by_uf_pages: Counter[str] = Counter()
    by_tipo_pages: Counter[str] = Counter()

    with corpus_path.open("rb") as f:
        for line in f:
            r = json.loads(line)
            txt = r["text"]
            if "@" in txt or "http" in txt.lower() or "www." in txt.lower():
                if RAW_LEAK_RE.search(txt):
                    raise ValueError(f"URL ou e-mail residual em {r['source']} p.{r['page']}: {RAW_LEAK_RE.search(txt).group(0)}")
            if CPF_RE.search(txt):
                raise ValueError(f"CPF cru residual em {r['source']} p.{r['page']}")
            rows.append(r)
            doc_sources.add(r["source"])
            by_uf_docs[r["uf"]].add(r["doc_id"])
            by_uf_pages[r["uf"]] += 1
            by_tipo_pages[r["tipo"]] += 1

    # Split train/val determinístico por documento inteiro (~1% em val)
    val_sources = set()
    for src in doc_sources:
        digest = hashlib.sha256(src.encode("utf-8")).digest()
        if int.from_bytes(digest[:8], "big") % 100 == 0:
            val_sources.add(src)
    if not val_sources and doc_sources:
        val_sources.add(min(doc_sources))

    for r in rows:
        r["_split"] = "val" if r["source"] in val_sources else "train"

    print(
        f"[Etapa 5] Corpus validado: {len(doc_sources):,} docs ({len(val_sources):,} val), {len(rows):,} páginas.",
        flush=True,
    )

    # Treina BPE ByteLevel 32k no conjunto de treino (mesmos marcadores do pcdt/tokenizacao/bpe.py)
    tok = Tokenizer(models.BPE(unk_token="<unk>"))
    tok.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
    tok.decoder = decoders.ByteLevel()
    trainer = trainers.BpeTrainer(
        vocab_size=32000,
        min_frequency=2,
        initial_alphabet=pre_tokenizers.ByteLevel.alphabet(),
        special_tokens=MARKERS,
        show_progress=False,
    )
    train_texts_iter = (r["text"] for r in rows if r["_split"] == "train")
    print("[Etapa 5] Treinando BPE ByteLevel 32k...", flush=True)
    tok.train_from_iterator(train_texts_iter, trainer=trainer)
    tok_path = bpe_dir / "tokenizer.json"
    tok.save(str(tok_path))
    tok = Tokenizer.from_file(str(tok_path))

    ids = {m: tok.token_to_id(m) for m in MARKERS}
    assert all(tok.encode(m).ids == [v] for m, v in ids.items())
    eos_id = ids["<eos>"]
    assert tok.get_vocab_size() <= 65536

    # Contagem de tokens cl100k_base e vocabulário pcdt_processado em paralelo
    print("[Etapa 5] Calculando cl100k_base e tokens no vocab pcdt_processado...", flush=True)
    text_batches = [
        [r["text"] for r in rows[i : i + 256]]
        for i in range(0, len(rows), 256)
    ]
    cl_per_row: list[int] = []
    pcdt_per_row: list[int] = []
    with ProcessPoolExecutor(max_workers=workers, initializer=_init_count_worker) as pool:
        for cl_b, pc_b in pool.map(_count_batch_worker, text_batches):
            cl_per_row.extend(cl_b)
            pcdt_per_row.extend(pc_b)

    by_uf_cl100k: Counter[str] = Counter()
    by_uf_pcdt: Counter[str] = Counter()
    by_uf_bpe: Counter[str] = Counter()
    by_tipo_cl100k: Counter[str] = Counter()
    by_tipo_bpe: Counter[str] = Counter()
    marker_counts: Counter[str] = Counter()
    split_tokens = Counter()
    split_pages = Counter()

    idx_path = bpe_dir / "indice.jsonl"
    idx_part = idx_path.with_name(idx_path.name + ".part")
    bin_paths = {s: bpe_dir / f"{s}.bin" for s in ("train", "val")}
    bin_parts = {s: bpe_dir / f"{s}.bin.part" for s in ("train", "val")}

    pos = {"train": 0, "val": 0}
    with (
        idx_part.open("w", encoding="utf-8", newline="\n") as idx_out,
        bin_parts["train"].open("wb") as f_train,
        bin_parts["val"].open("wb") as f_val,
    ):
        handles = {"train": f_train, "val": f_val}
        for i in range(0, len(rows), 128):
            batch = rows[i : i + 128]
            encs = tok.encode_batch([r["text"] for r in batch], add_special_tokens=False)
            for j, (r, enc) in enumerate(zip(batch, encs, strict=True)):
                gidx = i + j
                sp = r["_split"]
                seq = enc.ids + [eos_id]
                for m in MARKERS[3:]:
                    mc = seq.count(ids[m])
                    assert mc == r["text"].count(m), f"Marcador {m} divergente em {r['source']} p.{r['page']}"
                    marker_counts[m] += mc
                arr = np.asarray(seq, dtype="<u2")
                handles[sp].write(arr.tobytes())
                idx_out.write(json.dumps({
                    "source": r["source"],
                    "page": r["page"],
                    "split": sp,
                    "offset": pos[sp],
                    "length": len(seq),
                }, ensure_ascii=False) + "\n")
                pos[sp] += len(seq)
                split_tokens[sp] += len(seq)
                split_pages[sp] += 1

                uf = r["uf"]
                tp = r["tipo"]
                by_uf_bpe[uf] += len(seq)
                by_uf_cl100k[uf] += cl_per_row[gidx]
                by_uf_pcdt[uf] += pcdt_per_row[gidx]
                by_tipo_bpe[tp] += len(seq)
                by_tipo_cl100k[tp] += cl_per_row[gidx]

    os.replace(idx_part, idx_path)
    for sp in ("train", "val"):
        assert bin_parts[sp].stat().st_size == 2 * pos[sp]
        os.replace(bin_parts[sp], bin_paths[sp])

    total_cl100k = sum(cl_per_row)
    total_pcdt_vocab = sum(pcdt_per_row)
    total_bpe_eos = pos["train"] + pos["val"]
    total_bpe_no_eos = total_bpe_eos - len(rows)

    def _read_json_if(name: str) -> dict:
        p = OUT_ROOT / name
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}

    e0 = _read_json_if("estatisticas_etapa0.json")
    e1 = _read_json_if("estatisticas_etapa1.json")
    e2 = _read_json_if("estatisticas_etapa2.json")
    e3 = _read_json_if("extracao.json")
    e4 = _read_json_if("dedup_resumo.json")

    funil = {
        "etapa0_pre_layout": e0.get("stats", {}),
        "etapa0_motivos_descarte": e0.get("motivos_descarte", {}),
        "etapa1_anonimizacao": e1.get("stats", {}),
        "etapa1_marcadores": e1.get("marcadores", {}),
        "etapa1_motivos_descarte": e1.get("motivos_descarte", {}),
        "etapa2_cv_ocr": e2.get("stats", {}),
        "etapa3_limpeza": e3,
        "etapa4_deduplicacao": e4,
        "etapa5_final_liquido": {
            "documentos": len(doc_sources),
            "paginas": len(rows),
            "tokens_cl100k_base": total_cl100k,
            "tokens_bpe_ses_com_eos": total_bpe_eos,
            "tokens_bpe_ses_sem_eos": total_bpe_no_eos,
            "tokens_vocab_pcdt_sem_eos": total_pcdt_vocab,
            "tokens_vocab_pcdt_com_eos": total_pcdt_vocab + len(rows),
        },
    }
    write_json_atomic(OUT_ROOT / "funil_processamento.json", funil)

    resumo = {
        "documentos": len(doc_sources),
        "documentos_val": len(val_sources),
        "paginas": len(rows),
        "paginas_por_split": dict(split_pages),
        "vocabulario": tok.get_vocab_size(),
        "ids": ids,
        "tokens": {
            "train": pos["train"],
            "val": pos["val"],
            "total_com_eos": total_bpe_eos,
            "total_sem_eos": total_bpe_no_eos,
        },
        "tokens_cl100k_base": total_cl100k,
        "tokens_vocab_pcdt_sem_eos": total_pcdt_vocab,
        "tokens_vocab_pcdt_com_eos": total_pcdt_vocab + len(rows),
        "marcadores": dict(marker_counts),
        "por_tipo": {
            tp: {"paginas": by_tipo_pages[tp], "tokens_cl100k": by_tipo_cl100k[tp], "tokens_bpe_com_eos": by_tipo_bpe[tp]}
            for tp in sorted(by_tipo_pages)
        },
        "limpeza": e3,
        "deduplicacao": e4.get("stats", {}),
        "bases_comparadas": e4.get("bases_comparadas", {}),
    }
    write_json_atomic(bpe_dir / "resumo.json", resumo)

    # CSV por UF
    uf_csv_path = OUT_ROOT / "resumo_por_uf.csv"
    with uf_csv_path.open("w", encoding="utf-8", newline="") as cf:
        w = csv.writer(cf)
        w.writerow(["uf", "docs_liquidos", "paginas_liquidas", "tokens_cl100k_base", "tokens_bpe_ses_com_eos", "tokens_vocab_pcdt_sem_eos"])
        for uf in sorted(by_uf_pages):
            w.writerow([uf, len(by_uf_docs[uf]), by_uf_pages[uf], by_uf_cl100k[uf], by_uf_bpe[uf], by_uf_pcdt[uf]])

    _build_audit_samples(OUT_ROOT, rows, by_uf_docs, funil, resumo)

    print(
        f"[Etapa 5] concluida | docs={len(doc_sources):,} | pags={len(rows):,} | "
        f"cl100k={total_cl100k:,} | bpe_ses(com_eos)={total_bpe_eos:,} | pcdt_vocab={total_pcdt_vocab:,}",
        flush=True,
    )
    return resumo

