"""Etapa 0: pré-filtro documental auditado (lixo administrativo/listas/idioma) e reparo de colunas nativas."""

import json
import os
import re
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pymupdf

from ses_proc.config import (
    EXCLUDE_DOC_HEADER_RE,
    EXCLUDE_DOC_TITLE_RE,
    OUT_ROOT,
    ROOT,
    SES_RAW_ROOT,
)
from ses_proc.utils import count_glued_columns, is_non_portuguese, normalize_nfc_lines, write_json_atomic


def _extract_reordered_page(page: pymupdf.Page) -> str:
    """Extrai texto ordenando duas colunas quando detectadas, ou texto sequencial natural."""
    width = float(page.rect.width or 595.0)
    mid = width * 0.5
    blocks = [b for b in page.get_text("blocks") if len(b) >= 7 and b[6] == 0 and (b[4] or "").strip()]
    if not blocks:
        return ""

    left = []
    right = []
    wide = []
    for b in blocks:
        x0, y0, x1, y1, txt = float(b[0]), float(b[1]), float(b[2]), float(b[3]), normalize_nfc_lines(str(b[4]))
        if not txt:
            continue
        bw = x1 - x0
        if bw <= width * 0.56 and x1 <= mid + 24.0:
            left.append((y0, x0, x1, y1, txt))
        elif bw <= width * 0.56 and x0 >= mid - 24.0:
            right.append((y0, x0, x1, y1, txt))
        else:
            wide.append((y0, x0, x1, y1, txt))

    if len(left) >= 3 and len(right) >= 3:
        col_top = min(min(b[0] for b in left), min(b[0] for b in right))
        col_bot = max(max(b[3] for b in left), max(b[3] for b in right))
        headers = sorted((b for b in wide if b[0] < col_top - 4.0), key=lambda x: (round(x[0], 1), x[1]))
        footers = sorted((b for b in wide if b[0] > col_bot - 4.0), key=lambda x: (round(x[0], 1), x[1]))
        middle_wide = sorted(
            (b for b in wide if not (b[0] < col_top - 4.0) and not (b[0] > col_bot - 4.0)),
            key=lambda x: (round(x[0], 1), x[1]),
        )
        left.sort(key=lambda x: (round(x[0], 1), x[1]))
        right.sort(key=lambda x: (round(x[0], 1), x[1]))
        parts = [b[4] for b in headers] + [b[4] for b in middle_wide] + [b[4] for b in left] + [b[4] for b in right] + [b[4] for b in footers]
        return "\n".join(parts).strip()

    return normalize_nfc_lines(page.get_text("text", sort=False))


def _repair_doc_worker(task: tuple[str, str, list[tuple[int, str]]]) -> tuple[str, dict[int, str]]:
    """Reabre um PDF local e tenta desintercalar páginas nativas com palavras coladas."""
    did, rel_path, page_items = task
    pdf_path = ROOT / rel_path
    if not pdf_path.is_file():
        return did, {}
    repaired: dict[int, str] = {}
    try:
        with pymupdf.open(pdf_path) as pdf:
            total = len(pdf)
            for pno, old_txt in page_items:
                if not (1 <= pno <= total):
                    continue
                page = pdf[pno - 1]
                old_glued = count_glued_columns(old_txt)
                old_alpha = sum(1 for c in old_txt if c.isalpha())

                cand1 = _extract_reordered_page(page)
                cand2 = normalize_nfc_lines(page.get_text("text", sort=False))
                best_txt = old_txt
                best_glued = old_glued
                for cand in (cand1, cand2):
                    if not cand:
                        continue
                    c_alpha = sum(1 for c in cand if c.isalpha())
                    c_glued = count_glued_columns(cand)
                    if c_alpha >= old_alpha * 0.88 and c_glued < best_glued:
                        best_txt = cand
                        best_glued = c_glued
                if best_txt != old_txt:
                    repaired[pno] = best_txt
    except Exception:
        return did, {}
    return did, repaired


def run(workers: int = 6) -> dict:
    """Executa Etapa 0 e grava checkpoint tmp_etapa0.jsonl + estatísticas."""
    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    manifest_meta: dict[str, dict] = {}
    with (SES_RAW_ROOT / "manifesto.jsonl").open(encoding="utf-8") as f:
        for line in f:
            d = json.loads(line)
            manifest_meta[d["doc_id"]] = d

    docs_pages: dict[str, list[dict]] = defaultdict(list)
    docs_tokens: Counter[str] = Counter()
    docs_hdr: dict[str, dict] = {}
    total_pages_in = 0
    total_tokens_in = 0

    with (SES_RAW_ROOT / "corpus_candidato.jsonl").open("rb") as f:
        for line in f:
            r = json.loads(line)
            did = r["doc_id"]
            total_pages_in += 1
            tok = int(r.get("reference_tokens") or 0)
            total_tokens_in += tok
            docs_tokens[did] += tok
            if did not in docs_hdr:
                m = manifest_meta.get(did, {})
                docs_hdr[did] = {
                    "doc_id": did,
                    "uf": r.get("uf") or m.get("uf", ""),
                    "source": f"{r.get('uf') or m.get('uf', '')}/{did}",
                    "orgao_emissor": r.get("orgao_emissor") or m.get("orgao_emissor", ""),
                    "titulo": r.get("titulo") or m.get("titulo", ""),
                    "tipo": r.get("tipo") or m.get("tipo", ""),
                    "origem": r.get("origem") or m.get("origem", ""),
                    "formato": m.get("formato", "pdf"),
                    "caminho_local": r.get("caminho_local") or m.get("caminho_local", ""),
                    "url_original": r.get("url_original") or m.get("url_original", ""),
                    "data_publicacao": r.get("data_publicacao") or m.get("data_publicacao", "desconhecido"),
                    "edicao": r.get("edicao") or m.get("edicao", "desconhecido"),
                    "sha256": r.get("sha256") or m.get("sha256", ""),
                }
            docs_pages[did].append({
                "pagina": int(r["pagina"]),
                "secao": r.get("secao") or f"Página {r['pagina']}",
                "origem_texto": r.get("origem_texto", "nativo"),
                "text": r["text"],
                "reparada_coluna": False,
            })

    stats = Counter()
    stats["docs_entrada"] = len(docs_hdr)
    stats["paginas_entrada"] = total_pages_in
    stats["tokens_brutos_entrada"] = total_tokens_in

    kept_docs: list[tuple[dict, list[dict]]] = []
    discard_log_path = OUT_ROOT / "descartes_documentos.jsonl"
    discard_tmp = discard_log_path.with_name(discard_log_path.name + ".part")
    discard_reasons: Counter[str] = Counter()

    with discard_tmp.open("w", encoding="utf-8", newline="\n") as dlog:
        for did, hdr in docs_hdr.items():
            pages = sorted(docs_pages[did], key=lambda p: p["pagina"])
            titulo_url = f"{hdr['titulo']} {hdr['url_original']}"
            first_texts = " ".join(p["text"][:500] for p in pages[:3])
            motivo = ""

            if hdr["formato"] in ("xlsx", "xls"):
                motivo = "planilha_tabular_nao_prosa"
            elif EXCLUDE_DOC_TITLE_RE.search(titulo_url):
                motivo = "documento_administrativo_gestao_ou_diario"
            elif EXCLUDE_DOC_HEADER_RE.search(first_texts):
                motivo = "documento_fila_ou_orgao_nao_clinico"
            else:
                non_empty_pgs = [p for p in pages if len(p["text"]) >= 120]
                if non_empty_pgs:
                    non_pt = sum(1 for p in non_empty_pgs if is_non_portuguese(p["text"]))
                    if non_pt / len(non_empty_pgs) >= 0.65 and non_pt >= 2:
                        motivo = "documento_nao_portugues"
                    elif len(non_empty_pgs) == 1 and is_non_portuguese(non_empty_pgs[0]["text"]):
                        motivo = "documento_nao_portugues"

            if motivo:
                stats["docs_descartados"] += 1
                stats["paginas_descartadas"] += len(pages)
                stats["tokens_brutos_descartados"] += docs_tokens[did]
                discard_reasons[motivo] += 1
                dlog.write(json.dumps({
                    "doc_id": did,
                    "uf": hdr["uf"],
                    "titulo": hdr["titulo"],
                    "tipo": hdr["tipo"],
                    "formato": hdr["formato"],
                    "paginas": len(pages),
                    "tokens_brutos": docs_tokens[did],
                    "motivo": motivo,
                }, ensure_ascii=False) + "\n")
                continue

            kept_docs.append((hdr, pages))
            stats["docs_mantidos"] += 1
            stats["paginas_mantidas"] += len(pages)

    os.replace(discard_tmp, discard_log_path)

    # Identifica páginas nativas com artefato de 2 colunas para reparo
    repair_tasks = []
    for hdr, pages in kept_docs:
        if hdr["formato"] != "pdf" or not hdr["caminho_local"]:
            continue
        flagged = [
            (p["pagina"], p["text"])
            for p in pages
            if p["origem_texto"] == "nativo" and count_glued_columns(p["text"]) >= 3
        ]
        if flagged:
            repair_tasks.append((hdr["doc_id"], hdr["caminho_local"], flagged))

    stats["docs_candidatos_reparo_coluna"] = len(repair_tasks)
    stats["paginas_candidatas_reparo_coluna"] = sum(len(t[2]) for t in repair_tasks)

    repaired_map: dict[str, dict[int, str]] = {}
    if repair_tasks:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            for did, rep_pages in pool.map(_repair_doc_worker, repair_tasks, chunksize=8):
                if rep_pages:
                    repaired_map[did] = rep_pages

    repaired_pages_count = 0
    tmp_out = OUT_ROOT / "tmp_etapa0.jsonl"
    tmp_part = tmp_out.with_name(tmp_out.name + ".part")
    with tmp_part.open("w", encoding="utf-8", newline="\n") as out:
        for hdr, pages in kept_docs:
            rep = repaired_map.get(hdr["doc_id"], {})
            for p in pages:
                if p["pagina"] in rep:
                    p["text"] = rep[p["pagina"]]
                    p["reparada_coluna"] = True
                    repaired_pages_count += 1
            out.write(json.dumps({"meta": hdr, "pages": pages}, ensure_ascii=False) + "\n")
    os.replace(tmp_part, tmp_out)

    stats["paginas_reparadas_coluna"] = repaired_pages_count
    result = {"stats": dict(stats), "motivos_descarte": dict(discard_reasons)}
    write_json_atomic(OUT_ROOT / "estatisticas_etapa0.json", result)
    print(f"[Etapa 0] docs: {stats['docs_entrada']:,} -> {stats['docs_mantidos']:,} | pags: {stats['paginas_entrada']:,} -> {stats['paginas_mantidas']:,} | reparadas_col={repaired_pages_count:,}", flush=True)
    return result

