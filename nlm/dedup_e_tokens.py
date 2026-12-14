"""Deduplicação em disco (interna e cruzada), contagem de tokens BPE/cl100k e consolidação de entregas."""

import csv
import gzip
import hashlib
import json
import sqlite3
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import tiktoken
from tokenizers import Tokenizer

from nlm.config import (
    BOOKSHELF_BASE_URL,
    CORPUS_CANDIDATO,
    DATA_DIR,
    DEDUP_DB_PATH,
    DUPLICATAS_JSONL,
    EOS_ID,
    MANIFEST_CSV,
    PCDT_CORPUS,
    RESUMO_JSON,
    REVISAO_JSONL,
    ROOT,
    SES_CORPUS,
    SES_TOKENIZER,
    ensure_dirs,
    utc_now_iso,
)
from nlm.estado import get_conn, update_pub

BATCH_TOK_SIZE = 256


def normalize_for_hash(text: str) -> str:
    """Normaliza caixa e espaços preservando números, decimais e unidades clínicas."""
    return " ".join((text or "").casefold().split())


def sha256_digest(norm_text: str) -> bytes:
    return hashlib.sha256(norm_text.encode("utf-8")).digest()


def _init_dedup_db(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        PRAGMA journal_mode = WAL;
        PRAGMA synchronous = NORMAL;
        PRAGMA temp_store = MEMORY;
        CREATE TABLE IF NOT EXISTS meta (
            chave TEXT PRIMARY KEY,
            valor TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS hashes_externos (
            h BLOB PRIMARY KEY,
            origem TEXT NOT NULL,
            ref TEXT NOT NULL
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS hashes_internos (
            h BLOB PRIMARY KEY,
            nbk TEXT NOT NULL,
            ref TEXT NOT NULL
        ) WITHOUT ROWID;
        """
    )


def _file_fingerprint(p: Path) -> str:
    st = p.stat()
    return f"{p}:{st.st_size}:{int(st.st_mtime)}"


def _detect_external_manifest_status() -> dict[str, Any]:
    """Verifica disponibilidade de bases locais do MedLab e outras frentes."""
    status: dict[str, Any] = {
        "pcdt_processado": {
            "disponivel": PCDT_CORPUS.is_file(),
            "caminho": str(PCDT_CORPUS),
        },
        "ses_processado": {
            "disponivel": SES_CORPUS.is_file(),
            "caminho": str(SES_CORPUS),
        },
        "pmc_local": {"disponivel": False, "motivo": "indisponivel_localmente"},
        "frente_br_eduardo": {"disponivel": False, "motivo": "indisponivel_localmente"},
        "epfl_meditron": {"disponivel": False, "motivo": "indisponivel_localmente"},
    }
    # Procura manifestos eventuais em data/ sem explorar fora do esperado
    for candidate in (ROOT / "data" / "pmc", ROOT / "data" / "frente_br", ROOT / "data" / "epfl"):
        if candidate.exists():
            status[candidate.name] = {"disponivel": True, "caminho": str(candidate)}
    return status


def _build_or_reuse_external_index(dconn: sqlite3.Connection) -> dict[str, int]:
    """Indexa PCDT e SES por seção e por parágrafo em dedup_index.sqlite."""
    fp_parts = []
    sources: list[tuple[str, Path]] = []
    if PCDT_CORPUS.is_file():
        sources.append(("pcdt_processado", PCDT_CORPUS))
        fp_parts.append(_file_fingerprint(PCDT_CORPUS))
    if SES_CORPUS.is_file():
        sources.append(("ses_processado", SES_CORPUS))
        fp_parts.append(_file_fingerprint(SES_CORPUS))

    sig_now = "|".join(fp_parts)
    row = dconn.execute("SELECT valor FROM meta WHERE chave = 'ext_sig'").fetchone()
    if row and row[0] == sig_now:
        cnt_row = dconn.execute("SELECT valor FROM meta WHERE chave = 'ext_counts'").fetchone()
        if cnt_row:
            return json.loads(cnt_row[0])

    dconn.execute("DELETE FROM hashes_externos")
    counts: dict[str, int] = {}
    batch: list[tuple[bytes, str, str]] = []

    for label, path in sources:
        n_rows = 0
        with path.open("rb") as f:
            for line in f:
                if not line.strip():
                    continue
                obj = json.loads(line)
                txt = obj.get("text") or ""
                if not txt:
                    continue
                n_rows += 1
                ref = f"{obj.get('source', label)}:{obj.get('page', n_rows)}"
                norm_sec = normalize_for_hash(txt)
                if len(norm_sec) >= 30:
                    batch.append((sha256_digest(norm_sec), label, ref))
                for p in txt.split("\n\n"):
                    np = normalize_for_hash(p)
                    if len(np) >= 60:
                        batch.append((sha256_digest(np), label, ref))
                if len(batch) >= 25000:
                    dconn.executemany("INSERT OR IGNORE INTO hashes_externos (h, origem, ref) VALUES (?, ?, ?)", batch)
                    dconn.commit()
                    batch.clear()
        counts[label] = n_rows

    if batch:
        dconn.executemany("INSERT OR IGNORE INTO hashes_externos (h, origem, ref) VALUES (?, ?, ?)", batch)
    counts["total_hashes_unicos"] = int(dconn.execute("SELECT COUNT(*) FROM hashes_externos").fetchone()[0])
    dconn.execute("INSERT OR REPLACE INTO meta (chave, valor) VALUES ('ext_sig', ?)", (sig_now,))
    dconn.execute("INSERT OR REPLACE INTO meta (chave, valor) VALUES ('ext_counts', ?)", (json.dumps(counts),))
    dconn.commit()
    return counts


class TokenCounter:
    """Conta tokens exatos em lote com SES BPE 32k e cl100k_base."""

    def __init__(self) -> None:
        if not SES_TOKENIZER.is_file():
            raise FileNotFoundError(f"Tokenizador não encontrado: {SES_TOKENIZER}")
        self.bpe_sha256 = hashlib.sha256(SES_TOKENIZER.read_bytes()).hexdigest()
        self.bpe = Tokenizer.from_file(str(SES_TOKENIZER))
        self.cl100k = tiktoken.get_encoding("cl100k_base")
        eos_id = self.bpe.token_to_id("<eos>")
        self.eos_id = EOS_ID if eos_id is None else int(eos_id)

    def count_batch(self, texts: list[str]) -> list[tuple[int, int]]:
        if not texts:
            return []
        encs = self.bpe.encode_batch(texts, add_special_tokens=False)
        out: list[tuple[int, int]] = []
        for enc, txt in zip(encs, texts):
            n_bpe = len(enc.ids)
            n_cl = len(self.cl100k.encode_ordinary(txt))
            out.append((n_bpe, n_cl))
        return out


def _year_num(ano: str) -> int:
    try:
        return int(str(ano)[:4])
    except Exception:
        return 0


def export_manifest(conn: sqlite3.Connection) -> int:
    """Grava manifesto.csv atomicamente com todas as publicações correntes."""
    ensure_dirs()
    tmp_csv = MANIFEST_CSV.with_suffix(".csv.part")
    cols = [
        "nbk",
        "last_updated",
        "lote",
        "is_piloto",
        "titulo",
        "editora",
        "ano",
        "idioma",
        "idioma_origem",
        "tipo_publicacao",
        "especialidade",
        "temas_json",
        "estado_transferencia",
        "estado_extracao",
        "estado_licenca",
        "estado_selecao",
        "estado_dedup",
        "motivo_selecao",
        "licenca_categoria",
        "elegivel_traducao",
        "licenca_conflito",
        "licenca_url",
        "licenca_evidencia",
        "n_xml",
        "n_capitulos",
        "n_secoes",
        "n_secoes_validas",
        "n_secoes_revisao",
        "n_secoes_descartadas",
        "n_palavras",
        "tokens_brutos",
        "tokens_limpos",
        "tokens_liquidos",
        "tokens_cl100k_brutos",
        "tokens_cl100k_liquidos",
        "bytes_tar",
        "sha256_tar",
        "duracao_s",
        "doi",
        "pmid",
        "pmcid",
        "isbn",
        "url_publicacao",
        "url_pacote",
        "fragmento_path",
        "erro",
    ]
    rows = conn.execute("SELECT * FROM publicacoes WHERE versao_corrente = 1 ORDER BY lote, nbk").fetchall()
    with tmp_csv.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            d = dict(r)
            d["url_publicacao"] = f"{BOOKSHELF_BASE_URL}{r['nbk']}/"
            d["url_pacote"] = r["url"]
            w.writerow({k: d.get(k, "") for k in cols})
    tmp_csv.replace(MANIFEST_CSV)
    return len(rows)


def count_fragment_tokens_and_update_db(pubs_chunk: list[dict[str, Any]], tc: TokenCounter | None = None) -> None:
    """Conta tokens brutos/limpos exatos dos fragmentos recém-extraídos e grava no SQLite."""
    tc = tc or TokenCounter()
    with get_conn() as conn:
        for p in pubs_chunk:
            nbk = p["nbk"]
            lu = p["last_updated"]
            row = conn.execute(
                "SELECT estado_extracao, estado_selecao, fragmento_path, tokens_brutos FROM publicacoes WHERE nbk=? AND last_updated=?",
                (nbk, lu),
            ).fetchone()
            if not row or row["estado_extracao"] not in ("concluido", "concluido_com_avisos"):
                continue
            if int(row["tokens_brutos"] or 0) > 0:
                continue
            frag_p = Path(row["fragmento_path"] or "")
            if not frag_p.is_file():
                continue
            texts_all: list[str] = []
            qualities: list[str] = []
            with gzip.open(frag_p, "rt", encoding="utf-8") as fg:
                for ln in fg:
                    if ln.strip():
                        o = json.loads(ln)
                        texts_all.append(o["text"])
                        qualities.append(o.get("qualidade", "ok"))
            raw_bpe = 0
            clean_bpe = 0
            raw_cl = 0
            pub_sel = row["estado_selecao"] == "selecionado"
            for i in range(0, len(texts_all), BATCH_TOK_SIZE):
                b_counts = tc.count_batch(texts_all[i : i + BATCH_TOK_SIZE])
                for q, (tb, tcl) in zip(qualities[i : i + BATCH_TOK_SIZE], b_counts):
                    raw_bpe += tb
                    raw_cl += tcl
                    if pub_sel and q == "ok":
                        clean_bpe += tb
            update_pub(conn, nbk, lu, tokens_brutos=raw_bpe, tokens_limpos=clean_bpe, tokens_cl100k_brutos=raw_cl)
        conn.commit()


def export_partial_snapshot() -> dict[str, Any]:
    """Atualiza manifesto.csv e resumo.json parcial a partir do SQLite sem refazer dedup completa."""
    ensure_dirs()
    tc = TokenCounter()
    ext_status = _detect_external_manifest_status()
    with get_conn() as conn:
        total_manifest = export_manifest(conn)
        rows = [dict(r) for r in conn.execute("SELECT * FROM publicacoes WHERE versao_corrente = 1").fetchall()]
        cat_row = conn.execute("SELECT * FROM catalogos ORDER BY id DESC LIMIT 1").fetchone()
        runs = [dict(r) for r in conn.execute("SELECT * FROM execucoes ORDER BY id ASC").fetchall()]

    tot_bruto_bpe = sum(int(r["tokens_brutos"] or 0) for r in rows)
    tot_limpo_bpe = sum(int(r["tokens_limpos"] or 0) for r in rows)
    tot_liq_bpe = sum(int(r["tokens_liquidos"] or 0) for r in rows)
    tot_bruto_cl = sum(int(r["tokens_cl100k_brutos"] or 0) for r in rows)
    tot_liq_cl = sum(int(r["tokens_cl100k_liquidos"] or 0) for r in rows)
    tot_words = sum(int(r["n_palavras"] or 0) for r in rows if int(r["tokens_brutos"] or 0) > 0)

    resumo = build_summary_dict(
        rows=rows,
        cat_row=dict(cat_row) if cat_row else {},
        runs=runs,
        tc=tc,
        ext_status=ext_status,
        ext_counts={},
        discard_reasons={},
        dup_stats={},
        totals_sec={
            "secoes_corpus_liquido": 0,
            "secoes_revisao": 0,
            "secoes_duplicadas": 0,
            "tokens_brutos_bpe": tot_bruto_bpe,
            "tokens_limpos_bpe": tot_limpo_bpe,
            "tokens_liquidos_bpe": tot_liq_bpe,
            "tokens_liquidos_bpe_com_eos": tot_liq_bpe,
            "tokens_brutos_cl100k": tot_bruto_cl,
            "tokens_liquidos_cl100k": tot_liq_cl,
            "palavras_liquidas": tot_words,
        },
        manifest_rows=total_manifest,
        consolidation_s=0.0,
    )
    tmp_res = RESUMO_JSON.with_suffix(".json.part")
    tmp_res.write_text(json.dumps(resumo, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp_res.replace(RESUMO_JSON)
    return resumo


def consolidate_and_deduplicate() -> dict[str, Any]:
    """Executa deduplicação interna/externa, contagem de tokens e grava entregas em data/nlm/."""
    t0 = time.perf_counter()
    ensure_dirs()
    tc = TokenCounter()
    ext_status = _detect_external_manifest_status()

    dconn = sqlite3.connect(str(DEDUP_DB_PATH), timeout=60.0)
    _init_dedup_db(dconn)
    ext_counts = _build_or_reuse_external_index(dconn)
    dconn.execute("DELETE FROM hashes_internos")
    dconn.commit()

    tmp_corpus = CORPUS_CANDIDATO.with_suffix(".jsonl.gz.part")
    tmp_rev = REVISAO_JSONL.with_suffix(".jsonl.gz.part")
    tmp_dup = DUPLICATAS_JSONL.with_suffix(".jsonl.gz.part")

    discard_reasons: Counter[str] = Counter()
    dup_stats: Counter[str] = Counter()
    pub_counts_update: list[tuple[dict[str, Any], str, str]] = []

    with get_conn() as conn:
        pubs = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM publicacoes WHERE versao_corrente = 1 ORDER BY CASE WHEN lote='A_infectologia' THEN 0 ELSE 1 END, CAST(ano AS INTEGER) DESC, nbk ASC"
            ).fetchall()
        ]

    with (
        gzip.open(tmp_corpus, "wt", encoding="utf-8", compresslevel=6) as f_corp,
        gzip.open(tmp_rev, "wt", encoding="utf-8", compresslevel=6) as f_rev,
        gzip.open(tmp_dup, "wt", encoding="utf-8", compresslevel=6) as f_dup,
    ):
        total_bruto_bpe = 0
        total_limpo_bpe = 0
        total_liquido_bpe = 0
        total_bruto_cl = 0
        total_liquido_cl = 0
        total_words_liq = 0
        total_secs_corp = 0
        total_secs_rev = 0
        total_dup_secs = 0

        for pub in pubs:
            nbk = pub["nbk"]
            lu = pub["last_updated"]
            frag_str = pub.get("fragmento_path") or ""
            frag_p = Path(frag_str) if frag_str else None
            if pub["estado_extracao"] not in ("concluido", "concluido_com_avisos") or not frag_p or not frag_p.is_file():
                continue

            pub_bruto_bpe = 0
            pub_limpo_bpe = 0
            pub_liq_bpe = 0
            pub_bruto_cl = 0
            pub_liq_cl = 0
            pub_words_liq = 0
            pub_dup_cnt = 0

            # Carrega seções da obra atual (uma obra por vez -> baixa memória)
            sec_records: list[dict[str, Any]] = []
            with gzip.open(frag_p, "rt", encoding="utf-8") as fg:
                for ln in fg:
                    if ln.strip():
                        sec_records.append(json.loads(ln))

            # Tokeniza bruto em lotes de 256
            bruto_texts = [r["text"] for r in sec_records]
            bruto_toks: list[tuple[int, int]] = []
            for i in range(0, len(bruto_texts), BATCH_TOK_SIZE):
                bruto_toks.extend(tc.count_batch(bruto_texts[i : i + BATCH_TOK_SIZE]))

            pub_selected = pub["estado_selecao"] == "selecionado"
            pub_lic_conflict = bool(pub.get("licenca_conflito"))
            temas = json.loads(pub.get("temas_json") or "[]")
            url_pub = f"{BOOKSHELF_BASE_URL}{nbk}/"

            pending_corp_rows: list[dict[str, Any]] = []
            pending_texts_to_recount: list[str] = []

            for rec, (tb_raw, tcl_raw) in zip(sec_records, bruto_toks):
                pub_bruto_bpe += tb_raw
                pub_bruto_cl += tcl_raw
                q = rec.get("qualidade", "ok")
                reason = rec.get("motivo_qualidade", "aprovado")

                if q == "descarte":
                    discard_reasons[reason] += 1
                    continue

                # Obras descartadas pós-extração não entram no corpus candidato
                if not pub_selected:
                    discard_reasons[f"obra_{pub['estado_selecao']}"] += 1
                    continue

                pub_limpo_bpe += tb_raw

                # Itens com flag de qualidade ou conflito de licença ficam separados em revisao.jsonl.gz
                if q == "revisao" or pub_lic_conflict:
                    rev_rec = {
                        "nbk": nbk,
                        "last_updated": lu,
                        "lote": pub["lote"],
                        "titulo": pub["titulo"],
                        "capitulo": rec.get("capitulo", ""),
                        "secao": rec.get("secao", ""),
                        "motivo_revisao": "conflito_licenca_capitulos" if (pub_lic_conflict and q == "ok") else reason,
                        "licenca_categoria": pub["licenca_categoria"],
                        "tokens_bpe_ses": tb_raw,
                        "tokens_cl100k": tcl_raw,
                        "text": rec["text"],
                    }
                    f_rev.write(json.dumps(rev_rec, ensure_ascii=False) + "\n")
                    total_secs_rev += 1
                    continue

                # Deduplicação em disco: nível de seção primeiro
                sec_norm = normalize_for_hash(rec["text"])
                sec_h = sha256_digest(sec_norm)
                ext_hit = dconn.execute("SELECT origem, ref FROM hashes_externos WHERE h = ?", (sec_h,)).fetchone()
                if ext_hit:
                    pub_dup_cnt += 1
                    total_dup_secs += 1
                    dup_stats[f"externa_{ext_hit[0]}"] += 1
                    f_dup.write(
                        json.dumps(
                            {
                                "nbk": nbk,
                                "capitulo": rec.get("capitulo", ""),
                                "secao": rec.get("secao", ""),
                                "nivel": "secao",
                                "origem_duplicata": ext_hit[0],
                                "referencia_original": ext_hit[1],
                                "tokens_economizados_bpe": tb_raw,
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
                    continue

                int_hit = dconn.execute("SELECT nbk, ref FROM hashes_internos WHERE h = ?", (sec_h,)).fetchone()
                if int_hit:
                    pub_dup_cnt += 1
                    total_dup_secs += 1
                    dup_stats["interna_nlm_secao"] += 1
                    f_dup.write(
                        json.dumps(
                            {
                                "nbk": nbk,
                                "capitulo": rec.get("capitulo", ""),
                                "secao": rec.get("secao", ""),
                                "nivel": "secao",
                                "origem_duplicata": f"nlm:{int_hit[0]}",
                                "referencia_original": int_hit[1],
                                "tokens_economizados_bpe": tb_raw,
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
                    continue

                # Deduplicação por parágrafo para detectar boilerplate/trechos repetidos entre capítulos
                paras = [p for p in rec["text"].split("\n\n") if p.strip()]
                kept_paras: list[str] = []
                removed_para_count = 0
                new_hashes: list[tuple[bytes, str, str]] = [(sec_h, nbk, f"{nbk}:{rec.get('capitulo','')[:40]}")]
                sec_ref = f"{nbk}:{rec.get('capitulo','')[:40]}:{rec.get('secao_idx', 0)}"

                for p in paras:
                    np = normalize_for_hash(p)
                    if len(np) < 60:
                        kept_paras.append(p)
                        continue
                    ph = sha256_digest(np)
                    p_ext = dconn.execute("SELECT origem, ref FROM hashes_externos WHERE h = ?", (ph,)).fetchone()
                    if p_ext:
                        removed_para_count += 1
                        dup_stats[f"paragrafo_externo_{p_ext[0]}"] += 1
                        f_dup.write(
                            json.dumps(
                                {
                                    "nbk": nbk,
                                    "capitulo": rec.get("capitulo", ""),
                                    "secao": rec.get("secao", ""),
                                    "nivel": "paragrafo",
                                    "origem_duplicata": p_ext[0],
                                    "referencia_original": p_ext[1],
                                },
                                ensure_ascii=False,
                            )
                            + "\n"
                        )
                        continue
                    p_int = dconn.execute("SELECT nbk, ref FROM hashes_internos WHERE h = ?", (ph,)).fetchone()
                    if p_int:
                        removed_para_count += 1
                        dup_stats["paragrafo_interno_nlm"] += 1
                        f_dup.write(
                            json.dumps(
                                {
                                    "nbk": nbk,
                                    "capitulo": rec.get("capitulo", ""),
                                    "secao": rec.get("secao", ""),
                                    "nivel": "paragrafo",
                                    "origem_duplicata": f"nlm:{p_int[0]}",
                                    "referencia_original": p_int[1],
                                },
                                ensure_ascii=False,
                            )
                            + "\n"
                        )
                        continue
                    kept_paras.append(p)
                    new_hashes.append((ph, nbk, sec_ref))

                dconn.executemany("INSERT OR IGNORE INTO hashes_internos (h, nbk, ref) VALUES (?, ?, ?)", new_hashes)

                if not kept_paras or sum(len(x) for x in kept_paras) < 40:
                    pub_dup_cnt += 1
                    total_dup_secs += 1
                    continue

                final_txt = "\n\n".join(kept_paras).strip()
                out_obj = {
                    "nbk": nbk,
                    "last_updated": lu,
                    "lote": pub["lote"],
                    "titulo": pub["titulo"],
                    "editora": pub["editora"],
                    "ano": pub["ano"],
                    "idioma": pub["idioma"],
                    "idioma_origem": pub["idioma_origem"],
                    "tipo_publicacao": pub["tipo_publicacao"],
                    "especialidade": pub["especialidade"],
                    "temas": temas,
                    "arquivo_interno": rec.get("arquivo_interno", ""),
                    "capitulo": rec.get("capitulo", ""),
                    "secao": rec.get("secao", ""),
                    "secao_idx": rec.get("secao_idx", 0),
                    "licenca_categoria": pub["licenca_categoria"],
                    "licenca_url": pub["licenca_url"],
                    "licenca_evidencia": pub["licenca_evidencia"],
                    "elegivel_traducao": bool(pub["elegivel_traducao"]),
                    "doi": pub["doi"],
                    "pmid": pub["pmid"],
                    "pmcid": pub["pmcid"],
                    "isbn": pub["isbn"],
                    "url_publicacao": url_pub,
                    "text": final_txt,
                }
                pending_corp_rows.append(out_obj)
                if removed_para_count == 0:
                    out_obj["tokens_bpe_ses"] = tb_raw
                    out_obj["tokens_bpe_ses_com_eos"] = tb_raw + 1
                    out_obj["tokens_cl100k"] = tcl_raw
                    pending_texts_to_recount.append("")
                else:
                    pending_texts_to_recount.append(final_txt)

            # Reconta apenas as seções que perderam parágrafos
            recount_indices = [i for i, t in enumerate(pending_texts_to_recount) if t]
            if recount_indices:
                re_texts = [pending_texts_to_recount[i] for i in recount_indices]
                re_counts: list[tuple[int, int]] = []
                for i in range(0, len(re_texts), BATCH_TOK_SIZE):
                    re_counts.extend(tc.count_batch(re_texts[i : i + BATCH_TOK_SIZE]))
                for idx, (tb_n, tcl_n) in zip(recount_indices, re_counts):
                    pending_corp_rows[idx]["tokens_bpe_ses"] = tb_n
                    pending_corp_rows[idx]["tokens_bpe_ses_com_eos"] = tb_n + 1
                    pending_corp_rows[idx]["tokens_cl100k"] = tcl_n

            for out_obj in pending_corp_rows:
                wc = len(out_obj["text"].split())
                out_obj["n_palavras"] = wc
                pub_liq_bpe += out_obj["tokens_bpe_ses"]
                pub_liq_cl += out_obj["tokens_cl100k"]
                pub_words_liq += wc
                total_secs_corp += 1
                f_corp.write(json.dumps(out_obj, ensure_ascii=False) + "\n")

            dconn.commit()

            total_bruto_bpe += pub_bruto_bpe
            total_limpo_bpe += pub_limpo_bpe
            total_liquido_bpe += pub_liq_bpe
            total_bruto_cl += pub_bruto_cl
            total_liquido_cl += pub_liq_cl
            total_words_liq += pub_words_liq

            dedup_st = (
                "duplicata_total"
                if (pub_selected and pub_liq_bpe == 0 and pub_dup_cnt > 0)
                else ("concluido" if pub_selected else "ignorado_nao_selecionado")
            )
            pub_counts_update.append(
                (
                    {
                        "estado_dedup": dedup_st,
                        "tokens_brutos": pub_bruto_bpe,
                        "tokens_limpos": pub_limpo_bpe,
                        "tokens_liquidos": pub_liq_bpe,
                        "tokens_cl100k_brutos": pub_bruto_cl,
                        "tokens_cl100k_liquidos": pub_liq_cl,
                        "n_palavras": pub_words_liq if pub_liq_bpe > 0 else pub["n_palavras"],
                    },
                    nbk,
                    lu,
                )
            )

    tmp_corpus.replace(CORPUS_CANDIDATO)
    tmp_rev.replace(REVISAO_JSONL)
    tmp_dup.replace(DUPLICATAS_JSONL)

    with get_conn() as conn:
        for fields, nbk, lu in pub_counts_update:
            update_pub(conn, nbk, lu, **fields)
        conn.commit()
        total_manifest = export_manifest(conn)
        rows = [dict(r) for r in conn.execute("SELECT * FROM publicacoes WHERE versao_corrente = 1").fetchall()]
        cat_row = conn.execute("SELECT * FROM catalogos ORDER BY id DESC LIMIT 1").fetchone()
        runs = [dict(r) for r in conn.execute("SELECT * FROM execucoes ORDER BY id ASC").fetchall()]

    dconn.close()

    # Calcula resumo completo diretamente dos dados finais em SQLite e arquivos gravados
    resumo = build_summary_dict(
        rows=rows,
        cat_row=dict(cat_row) if cat_row else {},
        runs=runs,
        tc=tc,
        ext_status=ext_status,
        ext_counts=ext_counts,
        discard_reasons=dict(discard_reasons),
        dup_stats=dict(dup_stats),
        totals_sec={
            "secoes_corpus_liquido": total_secs_corp,
            "secoes_revisao": total_secs_rev,
            "secoes_duplicadas": total_dup_secs,
            "tokens_brutos_bpe": total_bruto_bpe,
            "tokens_limpos_bpe": total_limpo_bpe,
            "tokens_liquidos_bpe": total_liquido_bpe,
            "tokens_liquidos_bpe_com_eos": total_liquido_bpe + total_secs_corp,
            "tokens_brutos_cl100k": total_bruto_cl,
            "tokens_liquidos_cl100k": total_liquido_cl,
            "palavras_liquidas": total_words_liq,
        },
        manifest_rows=total_manifest,
        consolidation_s=round(time.perf_counter() - t0, 2),
    )

    tmp_res = RESUMO_JSON.with_suffix(".json.part")
    tmp_res.write_text(json.dumps(resumo, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp_res.replace(RESUMO_JSON)
    return resumo


def _dir_size_bytes(path: Path) -> int:
    total = 0
    for p in path.rglob("*"):
        if p.is_file():
            total += p.stat().st_size
    return total


def build_summary_dict(
    *,
    rows: list[dict[str, Any]],
    cat_row: dict[str, Any],
    runs: list[dict[str, Any]],
    tc: TokenCounter,
    ext_status: dict[str, Any],
    ext_counts: dict[str, int],
    discard_reasons: dict[str, int],
    dup_stats: dict[str, int],
    totals_sec: dict[str, int],
    manifest_rows: int,
    consolidation_s: float,
) -> dict[str, Any]:
    """Constrói resumo.json com contagens 100% consistentes."""
    by_lote: dict[str, Counter[str]] = defaultdict(Counter)
    by_esp: dict[str, dict[str, int]] = defaultdict(lambda: {"obras": 0, "tokens_liquidos": 0, "tokens_cl100k": 0})
    by_lang: dict[str, dict[str, int]] = defaultdict(lambda: {"obras": 0, "tokens_liquidos": 0, "tokens_cl100k": 0, "declarado": 0, "inferido": 0})
    by_pub: dict[str, dict[str, int]] = defaultdict(lambda: {"obras": 0, "tokens_liquidos": 0})
    by_year: dict[str, dict[str, int]] = defaultdict(lambda: {"obras": 0, "tokens_liquidos": 0})
    by_lic: dict[str, dict[str, int]] = defaultdict(lambda: {"obras": 0, "tokens_liquidos": 0, "tokens_cl100k": 0})
    by_tipo: dict[str, dict[str, int]] = defaultdict(lambda: {"obras": 0, "tokens_liquidos": 0})
    by_sel: Counter[str] = Counter()
    by_ext: Counter[str] = Counter()

    infecto_obras = 0
    infecto_tokens_bpe = 0
    infecto_tokens_cl = 0
    en_total_bpe = 0
    en_total_cl = 0
    en_infecto_bpe = 0
    en_geral_bpe = 0
    en_elig_bpe = 0
    en_elig_obras = 0
    en_prio_bpe: Counter[str] = Counter()
    en_prio_obras: Counter[str] = Counter()

    gov = {
        "comercial_bpe": 0,  # Domínio público, CC0, CC BY, CC BY-SA
        "nao_comercial_bpe": 0,  # CC BY-NC, CC BY-NC-SA
        "sem_derivacao_ou_outras_bpe": 0,  # CC BY-ND, Outras licenças
        "desconhecida_ou_conflito_bpe": 0,
        "elegivel_traducao_bpe": 0,
        "elegivel_traducao_cl100k": 0,
    }

    total_baixadas = 0
    total_aproveitadas = 0
    total_capitulos = 0
    total_secoes_extraidas = 0
    total_bytes_tar = 0
    total_tempo_dl_s = 0.0

    for r in rows:
        lote = r["lote"]
        st_ext = r["estado_extracao"]
        st_sel = r["estado_selecao"]
        by_lote[lote]["total_catalogo"] += 1
        by_lote[lote][f"sel_{st_sel}"] += 1
        by_lote[lote][f"ext_{st_ext}"] += 1
        by_sel[st_sel] += 1
        by_ext[st_ext] += 1

        if r["estado_transferencia"] == "concluido":
            total_baixadas += 1
            total_bytes_tar += int(r["bytes_tar"] or 0)
            total_tempo_dl_s += float(r["duracao_s"] or 0.0)

        tok_liq = int(r["tokens_liquidos"] or 0)
        tok_cl = int(r["tokens_cl100k_liquidos"] or 0)

        if st_ext in ("concluido", "concluido_com_avisos"):
            total_capitulos += int(r["n_capitulos"] or 0)
            total_secoes_extraidas += int(r["n_secoes"] or 0)

        if tok_liq > 0:
            total_aproveitadas += 1
            by_lote[lote]["obras_aproveitadas"] += 1
            by_lote[lote]["tokens_liquidos"] += tok_liq

            esp = r["especialidade"] or "indefinido"
            by_esp[esp]["obras"] += 1
            by_esp[esp]["tokens_liquidos"] += tok_liq
            by_esp[esp]["tokens_cl100k"] += tok_cl

            lang = r["idioma"] or "desconhecido"
            by_lang[lang]["obras"] += 1
            by_lang[lang]["tokens_liquidos"] += tok_liq
            by_lang[lang]["tokens_cl100k"] += tok_cl
            if r["idioma_origem"] in ("declarado", "inferido"):
                by_lang[lang][r["idioma_origem"]] += 1

            ed = r["editora"] or "Desconhecida"
            by_pub[ed]["obras"] += 1
            by_pub[ed]["tokens_liquidos"] += tok_liq

            yr = r["ano"] if str(r["ano"]).isdigit() else "Sem ano"
            by_year[yr]["obras"] += 1
            by_year[yr]["tokens_liquidos"] += tok_liq

            lic = r["licenca_categoria"] or "Licença desconhecida"
            by_lic[lic]["obras"] += 1
            by_lic[lic]["tokens_liquidos"] += tok_liq
            by_lic[lic]["tokens_cl100k"] += tok_cl

            tp = r["tipo_publicacao"] or "outro"
            by_tipo[tp]["obras"] += 1
            by_tipo[tp]["tokens_liquidos"] += tok_liq

            temas = json.loads(r.get("temas_json") or "[]")
            is_inf = (lote == "A_infectologia") or (esp == "Infectologia") or ("Infectologia" in temas)
            if is_inf:
                infecto_obras += 1
                infecto_tokens_bpe += tok_liq
                infecto_tokens_cl += tok_cl

            if lic in ("Domínio público", "CC0", "CC BY", "CC BY-SA"):
                gov["comercial_bpe"] += tok_liq
            elif lic in ("CC BY-NC", "CC BY-NC-SA"):
                gov["nao_comercial_bpe"] += tok_liq
            elif lic in ("CC BY-ND", "Outras licenças"):
                gov["sem_derivacao_ou_outras_bpe"] += tok_liq
            else:
                gov["desconhecida_ou_conflito_bpe"] += tok_liq

            if int(r["elegivel_traducao"] or 0) == 1:
                gov["elegivel_traducao_bpe"] += tok_liq
                gov["elegivel_traducao_cl100k"] += tok_cl

            if lang == "en":
                en_total_bpe += tok_liq
                en_total_cl += tok_cl
                if is_inf:
                    en_infecto_bpe += tok_liq
                else:
                    en_geral_bpe += tok_liq
                if int(r["elegivel_traducao"] or 0) == 1:
                    en_elig_bpe += tok_liq
                    en_elig_obras += 1
                    prio = "P1_infectologia" if is_inf else ("P2_diretriz_ou_livro" if tp in ("diretriz_clinica", "livro") else "P3_revisao_ou_outro")
                    en_prio_bpe[prio] += tok_liq
                    en_prio_obras[prio] += 1

    cruz_cat = json.loads(cat_row.get("cruzamento_json") or "{}")
    return {
        "gerado_utc": utc_now_iso(),
        "catalogo": {
            "arquivo": cat_row.get("arquivo_local", ""),
            "url": cat_row.get("url", ""),
            "sha256": cat_row.get("sha256", ""),
            "baixado_utc": cat_row.get("baixado_utc", ""),
            "total_publicacoes": len(rows),
            "linhas_encoding_fallback": cat_row.get("linhas_encoding_fallback", 0),
            "lote_a_inicial": cruz_cat.get("lote_a_disponiveis", 0),
            "lote_b_restante": cruz_cat.get("lote_b_restantes", 0),
            "ausentes_csv_infectologia": len(cruz_cat.get("ausentes_do_catalogo", [])),
        },
        "tokenizador": {
            "arquivo": str(SES_TOKENIZER),
            "sha256": tc.bpe_sha256,
            "vocab_size": 32000,
            "eos_token": "<eos>",
            "eos_id": tc.eos_id,
            "politica": "Contagem principal sem_eos por seção; com_eos adiciona +1 token (<eos>) por seção gravada em corpus_candidato.jsonl.gz; referência adicional em cl100k_base.",
        },
        "totais_gerais": {
            "publicacoes_catalogadas": len(rows),
            "publicacoes_manifesto": manifest_rows,
            "publicacoes_baixadas": total_baixadas,
            "publicacoes_aproveitadas": total_aproveitadas,
            "capitulos_extraidos": total_capitulos,
            "secoes_extraidas_total": total_secoes_extraidas,
            **totals_sec,
            "infectologia_obras": infecto_obras,
            "infectologia_tokens_bpe": infecto_tokens_bpe,
            "infectologia_tokens_cl100k": infecto_tokens_cl,
            "taxa_aproveitamento_obras_pct": round((total_aproveitadas / max(1, total_baixadas)) * 100.0, 2),
            "taxa_aproveitamento_tokens_pct": round((totals_sec["tokens_liquidos_bpe"] / max(1, totals_sec["tokens_brutos_bpe"])) * 100.0, 2),
            "bytes_transferidos_tar": total_bytes_tar,
            "tempo_download_extracao_s": round(total_tempo_dl_s, 1),
            "tempo_consolidacao_s": consolidation_s,
            "tamanho_disco_data_nlm_bytes": _dir_size_bytes(DATA_DIR),
        },
        "por_lote": {k: dict(v) for k, v in by_lote.items()},
        "por_selecao": dict(by_sel),
        "por_extracao": dict(by_ext),
        "por_especialidade": dict(by_esp),
        "por_idioma": dict(by_lang),
        "por_editora": dict(by_pub),
        "por_ano": dict(by_year),
        "por_licenca": dict(by_lic),
        "por_tipo": dict(by_tipo),
        "governanca": gov,
        "planejamento_traducao": {
            "ingles_total_bpe": en_total_bpe,
            "ingles_total_cl100k": en_total_cl,
            "ingles_infectologia_bpe": en_infecto_bpe,
            "ingles_medicina_geral_bpe": en_geral_bpe,
            "ingles_elegivel_licenca_bpe": en_elig_bpe,
            "ingles_elegivel_obras": en_elig_obras,
            "ingles_por_prioridade_bpe": dict(en_prio_bpe),
            "ingles_por_prioridade_obras": dict(en_prio_obras),
            "nota_estimativa": "Traducao adiada conforme PLANO_NLM.md; sem benchmark de inferencia executado nesta etapa, portanto sem extrapolacao de tokens traduzidos ou tempo de GPU.",
        },
        "descartes_e_duplicatas": {
            "motivos_descarte_secoes": discard_reasons,
            "duplicatas": dup_stats,
            "comparacoes_externas": {
                **ext_status,
                "hashes_externos_indexados": ext_counts,
            },
        },
        "arquivos_saida": {
            "estado_sqlite": str(DATA_DIR / "estado.sqlite"),
            "manifesto_csv": str(MANIFEST_CSV),
            "corpus_candidato": str(CORPUS_CANDIDATO),
            "revisao_jsonl": str(REVISAO_JSONL),
            "duplicatas_jsonl": str(DUPLICATAS_JSONL),
            "resumo_json": str(RESUMO_JSON),
        },
        "execucoes_recentes": runs[-10:],
    }
