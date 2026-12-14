"""Etapa 4: deduplicação cruzada contra bases existentes do MedLab e deduplicação interna MinHashLSH."""

import hashlib
import json
import os
import re
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from datasketch import LeanMinHash, MinHash, MinHashLSH
from xxhash import xxh32_intdigest

from ses_proc.config import (
    CLINICAL_TYPES,
    EXISTING_FINETRANSLATIONS,
    EXISTING_PROSE_FILES,
    OUT_ROOT,
    PCDT_PROCESSED_CORPUS,
)
from ses_proc.utils import write_json_atomic

WORDS_RE = re.compile(r"\w+")
NUMS_RE = re.compile(r"\d+(?:[.,]\d+)?")
_PERM = MinHash(num_perm=64, seed=42, scheme="affine32").permutations


def _page_signature(text: str) -> tuple[str, LeanMinHash | None, set[bytes], tuple[str, ...]]:
    folded = " ".join(text.casefold().split())
    sha_hex = hashlib.sha256(folded.encode("utf-8")).hexdigest()
    words = WORDS_RE.findall(folded)
    nums = tuple(NUMS_RE.findall(folded))
    if len(words) < 5:
        return sha_hex, None, set(), nums
    shingles = {" ".join(words[i : i + 5]).encode("utf-8") for i in range(len(words) - 4)}
    mh = MinHash(num_perm=64, seed=42, hashfunc=xxh32_intdigest, permutations=_PERM, scheme="affine32")
    sh_list = list(shingles)
    for off in range(0, len(sh_list), 4096):
        mh.update_batch(sh_list[off : off + 4096])
    return sha_hex, LeanMinHash(mh), shingles, nums


def _sig_batch_worker(batch: list[tuple[int, str]]) -> list[tuple[int, str, bytes | None]]:
    out = []
    for idx, text in batch:
        sha_hex, lmh, _, _ = _page_signature(text)
        hv = lmh.hashvalues.astype("<u4").tobytes() if lmh is not None else None
        out.append((idx, sha_hex, hv))
    return out


def _year_rank(pub_date: str) -> int:
    m = re.search(r"\b(20\d{2}|19\d{2})\b", pub_date or "")
    return int(m.group(1)) if m else 0


def _load_existing_index() -> tuple[dict[str, tuple[str, str]], MinHashLSH, dict[str, tuple[LeanMinHash, tuple[str, int | str]]], dict]:
    """Indexa bases existentes do projeto para evitar duplicação com conteúdo já presente no corpus."""
    exact_seen: dict[str, tuple[str, str]] = {}
    lsh = MinHashLSH(threshold=0.80, num_perm=64)
    sigs: dict[str, tuple[LeanMinHash, tuple[str, int | str]]] = {}
    base_counts = {}

    def _add_prose_jsonl(path: Path, label: str) -> int:
        if not path.is_file():
            return 0
        cnt = 0
        with path.open("rb") as f:
            for line in f:
                if not line.strip():
                    continue
                obj = json.loads(line)
                txt = obj.get("text") or ""
                if not txt:
                    continue
                cnt += 1
                ref_id = obj.get("source") or obj.get("record_id") or label
                ref_pg = obj.get("page") or obj.get("record_id") or cnt
                sha_hex, lmh, _, _ = _page_signature(txt)
                if sha_hex not in exact_seen:
                    exact_seen[sha_hex] = (label, f"{ref_id}:{ref_pg}")
                key = f"ext_{sha_hex}"
                if lmh is not None and key not in sigs:
                    lsh.insert(key, lmh)
                    sigs[key] = (lmh, (label, f"{ref_id}:{ref_pg}"))
        return cnt

    base_counts["pcdt_processado_messyas"] = _add_prose_jsonl(PCDT_PROCESSED_CORPUS, "pcdt_processado")
    for fp in EXISTING_PROSE_FILES:
        base_counts[fp.stem] = _add_prose_jsonl(fp, fp.stem)

    # FineTranslations (aprox. 547 MB): indexa apenas hashes exatos em streaming rápido
    ft_cnt = 0
    if EXISTING_FINETRANSLATIONS.is_file():
        with EXISTING_FINETRANSLATIONS.open("rb") as f:
            for line in f:
                if not line.strip():
                    continue
                obj = json.loads(line)
                txt = obj.get("text") or ""
                if not txt:
                    continue
                ft_cnt += 1
                folded = " ".join(txt.casefold().split())
                sha_hex = hashlib.sha256(folded.encode("utf-8")).hexdigest()
                if sha_hex not in exact_seen:
                    exact_seen[sha_hex] = ("medlab_g3_finetranslations", str(obj.get("record_id") or ft_cnt))
    base_counts["medlab_g3_finetranslations_exact"] = ft_cnt
    return exact_seen, lsh, sigs, base_counts


def run(workers: int = 6) -> dict:
    """Executa Etapa 4 e grava corpus.jsonl + duplicatas.jsonl + dedup_resumo.json."""
    print("[Etapa 4] Indexando bases existentes (PCDT/Messyas/Conitec/FineTranslations)...", flush=True)
    exact_ext, ext_lsh, ext_sigs, base_counts = _load_existing_index()
    print(f"[Etapa 4] Bases existentes indexadas: {base_counts}", flush=True)

    limpo_path = OUT_ROOT / "limpo.local.jsonl"
    rows: list[dict] = []
    with limpo_path.open("rb") as f:
        for line in f:
            rows.append(json.loads(line))

    # Prioriza documentos clínicos, mais recentes e com texto nativo
    rows.sort(
        key=lambda r: (
            -_year_rank(r.get("data_publicacao", "")),
            0 if r.get("tipo") in CLINICAL_TYPES else 1,
            0 if r.get("origem") == "estadual" else 1,
            0 if r.get("origem_texto") == "nativo" else 1,
            -len(r.get("text", "")),
            r["doc_id"],
            int(r["page"]),
        )
    )

    # Pré-computa SHA e MinHash em paralelo para velocidade
    print(f"[Etapa 4] Calculando assinaturas de {len(rows):,} páginas limpas...", flush=True)
    batches = []
    cur = []
    for idx, r in enumerate(rows):
        cur.append((idx, r["text"]))
        if len(cur) == 256:
            batches.append(cur)
            cur = []
    if cur:
        batches.append(cur)

    precomp: list[tuple[str, bytes | None]] = [("", None)] * len(rows)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for out_b in pool.map(_sig_batch_worker, batches, chunksize=4):
            for idx, sha_hex, hv in out_b:
                precomp[idx] = (sha_hex, hv)

    import numpy as np

    int_seen: dict[str, tuple[str, int]] = {}
    int_lsh = MinHashLSH(threshold=0.85, num_perm=64)
    int_sigs: dict[str, tuple[LeanMinHash, set[bytes] | None, tuple[str, ...], tuple[str, int]]] = {}
    stats = Counter()

    corpus_path = OUT_ROOT / "corpus.jsonl"
    corpus_part = corpus_path.with_name(corpus_path.name + ".part")
    dup_path = OUT_ROOT / "duplicatas.jsonl"
    dup_part = dup_path.with_name(dup_path.name + ".part")

    with (
        corpus_part.open("w", encoding="utf-8", newline="\n") as out,
        dup_part.open("w", encoding="utf-8", newline="\n") as dlog,
    ):
        for idx, r in enumerate(rows):
            stats["paginas_lidas"] += 1
            sha_hex, hv = precomp[idx]
            lmh = LeanMinHash(seed=42, hashvalues=np.frombuffer(hv, dtype="<u4"), scheme="affine32") if hv is not None else None

            dup_reason = ""
            dup_ref = None

            # 1) Exata contra base existente
            if sha_hex in exact_ext:
                dup_reason = f"exata_{exact_ext[sha_hex][0]}"
                dup_ref = exact_ext[sha_hex]
            # 2) Exata interna SES
            elif sha_hex in int_seen:
                dup_reason = "exata_interna"
                dup_ref = int_seen[sha_hex]
            elif lmh is not None:
                # 3) Similar contra bases existentes (pcdt_processado / pcdt / conitec)
                for cand_key in ext_lsh.query(lmh):
                    ext_lmh, ext_ref = ext_sigs[cand_key]
                    if lmh.jaccard(ext_lmh) >= 0.85:
                        dup_reason = f"similar_{ext_ref[0]}"
                        dup_ref = ext_ref
                        break

                # 4) Similar interna SES (Jaccard exato de 5-gramas >= 0.85 ou >=0.90 compatível pcdt)
                if not dup_reason:
                    cands = int_lsh.query(lmh)
                    if cands:
                        _, _, my_shingles, my_nums = _page_signature(r["text"])
                        for cand_key in cands:
                            other_lmh, other_sh, other_nums, other_ref = int_sigs[cand_key]
                            if lmh.jaccard(other_lmh) < 0.78:
                                continue
                            if other_sh is None:
                                # Materializa shingles sob demanda apenas para o candidato vencedor mantido
                                other_idx = int(cand_key.split("_", 1)[1])
                                _, _, other_sh, _ = _page_signature(rows[other_idx]["text"])
                                int_sigs[cand_key] = (other_lmh, other_sh, other_nums, other_ref)
                            union_sz = len(my_shingles | other_sh)
                            jac = len(my_shingles & other_sh) / max(1, union_sz)
                            if jac >= 0.85 or (my_nums == other_nums and jac >= 0.82):
                                dup_reason = "similar_interna"
                                dup_ref = other_ref
                                break

            if dup_reason:
                stats[dup_reason] += 1
                stats["paginas_removidas_duplicata"] += 1
                dlog.write(json.dumps({
                    "source": r["source"],
                    "uf": r["uf"],
                    "doc_id": r["doc_id"],
                    "page": r["page"],
                    "kept": dup_ref,
                    "reason": dup_reason,
                }, ensure_ascii=False) + "\n")
                continue

            int_seen[sha_hex] = (r["source"], int(r["page"]))
            if lmh is not None:
                key = f"i_{idx}"
                nums = tuple(NUMS_RE.findall(" ".join(r["text"].casefold().split())))
                int_lsh.insert(key, lmh)
                int_sigs[key] = (lmh, None, nums, (r["source"], int(r["page"])))

            stats["paginas_mantidas"] += 1
            out_row = {
                "source": r["source"],
                "uf": r["uf"],
                "doc_id": r["doc_id"],
                "titulo": r["titulo"],
                "tipo": r["tipo"],
                "origem": r["origem"],
                "page": int(r["page"]),
                "origem_texto": r["origem_texto"],
                "text": r["text"],
            }
            out.write(json.dumps(out_row, ensure_ascii=False) + "\n")

            if (idx + 1) % 25000 == 0:
                print(
                    f"[Etapa 4] {idx+1:,}/{len(rows):,} | mantidas={stats['paginas_mantidas']:,} | dup={stats['paginas_removidas_duplicata']:,}",
                    flush=True,
                )

    os.replace(corpus_part, corpus_path)
    os.replace(dup_part, dup_path)

    res = {"bases_comparadas": base_counts, "stats": dict(stats)}
    write_json_atomic(OUT_ROOT / "dedup_resumo.json", res)
    print(
        f"[Etapa 4] concluida: lidas={stats['paginas_lidas']:,} -> mantidas={stats['paginas_mantidas']:,} | "
        f"duplicatas={stats['paginas_removidas_duplicata']:,}",
        flush=True,
    )
    return res

