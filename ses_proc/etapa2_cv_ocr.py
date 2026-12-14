"""Etapa 2: Visão Computacional / OCR em português na GPU (RTX 3070) + re-anonimização."""

import json
import os
import statistics
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

from ses_proc.config import (
    CPU_PYTHON,
    GPU_PYTHON,
    OCR_TOOLS,
    OUT_ROOT,
    PCDT_TOOLS,
    ROOT,
)
from ses_proc.utils import normalize_nfc_lines, write_json_atomic


def _group_boxes_to_text(detections: list, page_width: int) -> tuple[str, float]:
    """Ordena caixas de texto do EasyOCR em ordem de leitura (1 ou 2 colunas) e calcula confiança."""
    if not detections:
        return "", 0.0

    boxes = []
    confs = []
    for bbox, txt, conf in detections:
        t = " ".join(str(txt or "").split())
        if not t:
            continue
        xs = [float(pt[0]) for pt in bbox]
        ys = [float(pt[1]) for pt in bbox]
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        boxes.append((x0, y0, x1, y1, y1 - y0, t))
        confs.append(float(conf))

    if not boxes:
        return "", 0.0

    avg_conf = sum(confs) / len(confs)
    heights = [b[4] for b in boxes if b[4] > 0]
    line_tol = max(10.0, (statistics.median(heights) if heights else 18.0) * 0.6)

    def _boxes_to_lines(sub_boxes: list[tuple]) -> list[str]:
        if not sub_boxes:
            return []
        ordered = sorted(sub_boxes, key=lambda b: ((b[1] + b[3]) * 0.5, b[0]))
        lines_out = []
        cur_line = [ordered[0]]
        cur_y = (ordered[0][1] + ordered[0][3]) * 0.5
        for b in ordered[1:]:
            yc = (b[1] + b[3]) * 0.5
            if abs(yc - cur_y) <= line_tol:
                cur_line.append(b)
                cur_y = sum((x[1] + x[3]) * 0.5 for x in cur_line) / len(cur_line)
            else:
                cur_line.sort(key=lambda x: x[0])
                lines_out.append(" ".join(x[5] for x in cur_line))
                cur_line = [b]
                cur_y = yc
        cur_line.sort(key=lambda x: x[0])
        lines_out.append(" ".join(x[5] for x in cur_line))
        return lines_out

    mid = page_width * 0.5
    left = [b for b in boxes if b[2] <= mid + 15.0 and (b[2] - b[0]) <= page_width * 0.55]
    right = [b for b in boxes if b[0] >= mid - 15.0 and (b[2] - b[0]) <= page_width * 0.55]
    wide = [b for b in boxes if b not in left and b not in right]

    if len(left) >= 4 and len(right) >= 4:
        col_top = min(min(b[1] for b in left), min(b[1] for b in right))
        col_bot = max(max(b[3] for b in left), max(b[3] for b in right))
        top_w = [b for b in wide if b[1] < col_top - 5.0]
        bot_w = [b for b in wide if b[1] > col_bot - 5.0]
        mid_w = [b for b in wide if b not in top_w and b not in bot_w]
        lines = (
            _boxes_to_lines(top_w)
            + _boxes_to_lines(mid_w)
            + _boxes_to_lines(left)
            + _boxes_to_lines(right)
            + _boxes_to_lines(bot_w)
        )
    else:
        lines = _boxes_to_lines(boxes)

    return normalize_nfc_lines("\n".join(lines)), avg_conf


def _gpu_worker_main(tasks_path: Path, cache_path: Path, limit: int = 0) -> None:
    """Executa no interpretador GPU (.venv-gpu) usando EasyOCR CUDA com retomada."""
    for extra in (OCR_TOOLS, PCDT_TOOLS):
        if extra.exists() and str(extra) not in sys.path:
            sys.path.insert(0, str(extra))

    import cv2
    import easyocr
    import numpy as np
    import pymupdf
    import torch

    if not torch.cuda.is_available():
        raise RuntimeError("CUDA indisponível em .venv-gpu para Etapa 2.")

    # Carrega cache existente para retomada
    done_keys: set[tuple[str, int]] = set()
    if cache_path.is_file():
        with cache_path.open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                obj = json.loads(line)
                done_keys.add((obj["doc_id"], int(obj["pagina"])))

    tasks_by_doc: dict[str, tuple[str, list[int]]] = {}
    all_tasks = []
    with tasks_path.open("r", encoding="utf-8") as f:
        for line in f:
            t = json.loads(line)
            key = (t["doc_id"], int(t["pagina"]))
            if key in done_keys:
                continue
            all_tasks.append(t)
            if limit and len(all_tasks) >= limit:
                break

    for t in all_tasks:
        did = t["doc_id"]
        if did not in tasks_by_doc:
            tasks_by_doc[did] = (t["caminho_local"], [])
        tasks_by_doc[did][1].append(int(t["pagina"]))

    print(
        f"[CV-OCR GPU] device={torch.cuda.get_device_name(0)} | cache={len(done_keys):,} | "
        f"pendentes={len(all_tasks):,} em {len(tasks_by_doc):,} docs",
        flush=True,
    )
    if not all_tasks:
        return

    model_dir = OUT_ROOT / "easyocr_models"
    model_dir.mkdir(parents=True, exist_ok=True)
    reader = easyocr.Reader(
        ["pt"],
        gpu=True,
        model_storage_directory=str(model_dir),
        verbose=False,
    )

    t0 = time.monotonic()
    processed = 0
    ok_cnt = 0
    low_cnt = 0
    err_cnt = 0

    with cache_path.open("a", encoding="utf-8", newline="\n") as out:
        for did, (rel_path, page_nums) in tasks_by_doc.items():
            pdf_path = ROOT / rel_path
            if not pdf_path.is_file():
                for pno in page_nums:
                    out.write(json.dumps({
                        "doc_id": did, "pagina": pno, "status": "missing_pdf", "conf": 0.0, "text": "",
                    }, ensure_ascii=False) + "\n")
                    err_cnt += 1
                    processed += 1
                continue

            try:
                with pymupdf.open(pdf_path) as pdf:
                    n_total = len(pdf)
                    for pno in page_nums:
                        if not (1 <= pno <= n_total):
                            err_cnt += 1
                            processed += 1
                            continue
                        page = pdf[pno - 1]
                        rect = page.rect
                        max_dim = max(float(rect.width or 1.0), float(rect.height or 1.0))
                        # 170 DPI com teto de 1850px no maior lado para equilibrar nitidez PT-BR e vazão GPU
                        dpi = min(170.0, 1850.0 * 72.0 / max_dim)
                        zoom = max(1.0, dpi / 72.0)
                        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
                        arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                        gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY) if pix.n >= 3 else arr

                        # Verifica se página quase em branco
                        if float(gray.std()) < 5.0:
                            rec = {"doc_id": did, "pagina": pno, "status": "blank_page", "conf": 0.0, "text": ""}
                            low_cnt += 1
                        else:
                            # Aumenta contraste suavemente se página lavada
                            if float(gray.std()) < 32.0:
                                clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
                                gray = clahe.apply(gray)
                            dets = reader.readtext(gray, detail=1, paragraph=False, batch_size=8)
                            txt, conf = _group_boxes_to_text(dets, pix.width)
                            n_alpha = sum(1 for c in txt if c.isalpha())
                            if conf >= 0.40 and n_alpha >= 100:
                                rec = {"doc_id": did, "pagina": pno, "status": "ok", "conf": round(conf, 4), "text": txt}
                                ok_cnt += 1
                            else:
                                rec = {"doc_id": did, "pagina": pno, "status": "low_quality", "conf": round(conf, 4), "text": txt}
                                low_cnt += 1

                        out.write(json.dumps(rec, ensure_ascii=False) + "\n")
                        processed += 1
                        if processed % 100 == 0 or processed == len(all_tasks):
                            out.flush()
                            dt = max(0.1, time.monotonic() - t0)
                            print(
                                f"[CV-OCR GPU] {processed:,}/{len(all_tasks):,} "
                                f"({processed/dt:.2f} pag/s) | ok={ok_cnt:,} low={low_cnt:,} err={err_cnt:,}",
                                flush=True,
                            )
            except Exception as exc:
                for pno in page_nums:
                    out.write(json.dumps({
                        "doc_id": did, "pagina": pno, "status": f"pdf_error:{type(exc).__name__}", "conf": 0.0, "text": "",
                    }, ensure_ascii=False) + "\n")
                    err_cnt += 1
                    processed += 1
            out.flush()


def _re_anonymize_worker(doc_pages_payload: tuple[str, list[dict]]) -> tuple[str, list[dict], list[dict], dict]:
    """Re-anonimiza páginas re-OCRadadas usando exatamente a Etapa 1."""
    from ses_proc.etapa1_anonimizacao import evaluate_and_anonymize_pages

    did, pages = doc_pages_payload
    global _REANON_NLP
    kept, dropped, counts = evaluate_and_anonymize_pages(pages, _REANON_NLP)
    return did, kept, dropped, dict(counts)


_REANON_NLP = None


def _init_reanon():
    global _REANON_NLP
    if str(PCDT_TOOLS) not in sys.path:
        sys.path.insert(0, str(PCDT_TOOLS))
    import pt_core_news_sm

    _REANON_NLP = pt_core_news_sm.load(enable=["ner"])


def run(test_limit: int = 0, workers: int = 6) -> dict:
    """Identifica páginas OCR sobreviventes, roda CV-OCR na GPU e re-anonimiza."""
    if not GPU_PYTHON.is_file():
        raise RuntimeError(f"Interpretador GPU não encontrado: {GPU_PYTHON}")

    inp_path = OUT_ROOT / "tmp_etapa1.jsonl"
    tasks_path = OUT_ROOT / "cv_ocr_tasks.jsonl"
    cache_path = OUT_ROOT / "cv_ocr_cache.jsonl"

    target_tasks = []
    docs_count = 0
    old_texts: dict[tuple[str, int], dict] = {}

    with inp_path.open("rb") as f:
        for line in f:
            obj = json.loads(line)
            meta = obj["meta"]
            if meta.get("formato") != "pdf" or not meta.get("caminho_local"):
                continue
            ocr_pgs = [p for p in obj["pages"] if p.get("origem_texto") == "ocr"]
            if not ocr_pgs:
                continue
            docs_count += 1
            for p in ocr_pgs:
                t = {
                    "doc_id": meta["doc_id"],
                    "uf": meta["uf"],
                    "titulo": meta["titulo"],
                    "tipo": meta["tipo"],
                    "caminho_local": meta["caminho_local"],
                    "pagina": int(p["pagina"]),
                }
                target_tasks.append(t)
                old_texts[(meta["doc_id"], int(p["pagina"]))] = {
                    "titulo": meta["titulo"],
                    "tipo": meta["tipo"],
                    "old_text": p["text"],
                }

    # Em modo teste, prioriza casos conhecidos de referência clínica escaneada + amostra variada
    if test_limit > 0:
        priority = []
        others = []
        for t in target_tasks:
            if t["doc_id"] == "BA_bf81072d742701" or "atlas de hans" in t["titulo"].lower() or t["tipo"] in ("manual", "protocolo_clinico", "nota_tecnica"):
                priority.append(t)
            else:
                others.append(t)
        # Seleciona páginas distintas para amostra
        seen_docs = set()
        selected = []
        for t in priority + others:
            if t["doc_id"] in seen_docs and len(selected) + 2 < test_limit:
                continue
            selected.append(t)
            seen_docs.add(t["doc_id"])
            if len(selected) >= test_limit:
                break
        test_tasks_path = OUT_ROOT / "cv_ocr_test_tasks.jsonl"
        test_cache_path = OUT_ROOT / "cv_ocr_test_cache.jsonl"
        test_cache_path.unlink(missing_ok=True)
        with test_tasks_path.open("w", encoding="utf-8") as tf:
            for t in selected:
                tf.write(json.dumps(t, ensure_ascii=False) + "\n")

        t0 = time.monotonic()
        subprocess.run(
            [str(GPU_PYTHON), "-X", "utf8", "-u", "-m", "ses_proc.etapa2_cv_ocr", "--gpu-worker",
             "--tasks", str(test_tasks_path), "--cache", str(test_cache_path)],
            cwd=ROOT,
            check=True,
        )
        elapsed = max(0.1, time.monotonic() - t0)
        comparisons = []
        with test_cache_path.open(encoding="utf-8") as cf:
            for line in cf:
                rec = json.loads(line)
                key = (rec["doc_id"], int(rec["pagina"]))
                meta_old = old_texts.get(key, {})
                comparisons.append({
                    "doc_id": rec["doc_id"],
                    "pagina": rec["pagina"],
                    "titulo": meta_old.get("titulo", ""),
                    "status": rec["status"],
                    "conf": rec["conf"],
                    "antes_winrt": meta_old.get("old_text", "")[:450],
                    "depois_cv_ocr": rec.get("text", "")[:450],
                })
        test_report = {
            "paginas_testadas": len(selected),
            "tempo_segundos": round(elapsed, 2),
            "paginas_por_segundo": round(len(selected) / elapsed, 3),
            "amostras": comparisons,
        }
        write_json_atomic(OUT_ROOT / "teste_cv_ocr.json", test_report)
        print(f"[Etapa 2 PILOTO] {len(selected)} pags em {elapsed:.1f}s ({len(selected)/elapsed:.2f} pag/s)", flush=True)
        return test_report

    # Modo completo
    with tasks_path.open("w", encoding="utf-8", newline="\n") as tf:
        for t in target_tasks:
            tf.write(json.dumps(t, ensure_ascii=False) + "\n")

    print(f"[Etapa 2] Alvos CV-OCR: {len(target_tasks):,} páginas em {docs_count:,} docs sobreviventes.", flush=True)
    if target_tasks:
        subprocess.run(
            [str(GPU_PYTHON), "-X", "utf8", "-u", "-m", "ses_proc.etapa2_cv_ocr", "--gpu-worker",
             "--tasks", str(tasks_path), "--cache", str(cache_path)],
            cwd=ROOT,
            check=True,
        )

    cache_map: dict[tuple[str, int], dict] = {}
    if cache_path.is_file():
        with cache_path.open(encoding="utf-8") as cf:
            for line in cf:
                if not line.strip():
                    continue
                obj = json.loads(line)
                cache_map[(obj["doc_id"], int(obj["pagina"]))] = obj

    # Prepara re-anonimização apenas para páginas que obtiveram novo texto CV-OCR válido
    to_reanon: list[tuple[str, list[dict]]] = []
    doc_records: list[dict] = []
    with inp_path.open("rb") as f:
        for line in f:
            obj = json.loads(line)
            doc_records.append(obj)
            did = obj["meta"]["doc_id"]
            new_pgs = []
            for p in obj["pages"]:
                key = (did, int(p["pagina"]))
                c = cache_map.get(key)
                if c and c.get("status") == "ok" and c.get("text"):
                    new_pgs.append({
                        "pagina": p["pagina"],
                        "secao": p["secao"],
                        "origem_texto": "cv_ocr",
                        "text": c["text"],
                    })
            if new_pgs:
                to_reanon.append((did, new_pgs))

    reanon_kept_map: dict[str, dict[int, dict]] = defaultdict(dict)
    reanon_dropped_map: dict[str, set[int]] = defaultdict(set)
    reanon_markers = Counter()

    if to_reanon:
        from concurrent.futures import ProcessPoolExecutor

        print(f"[Etapa 2] Re-anonimizando páginas CV-OCR de {len(to_reanon):,} docs...", flush=True)
        with ProcessPoolExecutor(max_workers=workers, initializer=_init_reanon) as pool:
            for did, kept, dropped, cnts in pool.map(_re_anonymize_worker, to_reanon, chunksize=8):
                for p in kept:
                    reanon_kept_map[did][int(p["pagina"])] = p
                for p in dropped:
                    reanon_dropped_map[did].add(int(p["pagina"]))
                for k, v in cnts.items():
                    reanon_markers[k] += v

    stats = Counter()
    out_path = OUT_ROOT / "tmp_etapa2.jsonl"
    out_part = out_path.with_name(out_path.name + ".part")
    drop_anon_path = OUT_ROOT / "descartes_anonimizacao.jsonl"

    with out_part.open("w", encoding="utf-8", newline="\n") as out, drop_anon_path.open("a", encoding="utf-8", newline="\n") as dlog:
        for obj in doc_records:
            meta = obj["meta"]
            did = meta["doc_id"]
            final_pages = []
            for p in obj["pages"]:
                pno = int(p["pagina"])
                key = (did, pno)
                c = cache_map.get(key)
                if pno in reanon_dropped_map.get(did, set()):
                    stats["cv_ocr_descartadas_pii"] += 1
                    dlog.write(json.dumps({
                        "nivel": "pagina_cv_ocr",
                        "doc_id": did,
                        "uf": meta["uf"],
                        "titulo": meta["titulo"],
                        "pagina": pno,
                        "motivo": "nominal_pii_pos_cv_ocr",
                    }, ensure_ascii=False) + "\n")
                    continue
                if pno in reanon_kept_map.get(did, {}):
                    updated = reanon_kept_map[did][pno]
                    stats["cv_ocr_substituidas"] += 1
                    final_pages.append(updated)
                elif c and c.get("status") != "ok":
                    stats[f"cv_ocr_{c.get('status')}"] += 1
                    # Descarta texto antigo corrompido quando a visão computacional não encontrou prosa legível
                    stats["cv_ocr_descartadas_baixa_qualidade"] += 1
                    continue
                else:
                    final_pages.append(p)

            if not final_pages:
                stats["docs_sem_paginas_apos_cv_ocr"] += 1
                continue
            stats["docs_mantidos"] += 1
            stats["paginas_mantidas"] += len(final_pages)
            out.write(json.dumps({"meta": meta, "pages": final_pages}, ensure_ascii=False) + "\n")

    os.replace(out_part, out_path)
    res = {"stats": dict(stats), "alvo_ocr_paginas": len(target_tasks), "marcadores_pos_ocr": dict(reanon_markers)}
    write_json_atomic(OUT_ROOT / "estatisticas_etapa2.json", res)
    print(
        f"[Etapa 2] concluida: docs={stats['docs_mantidos']:,} pags={stats['paginas_mantidas']:,} | "
        f"cv_ocr_ok={stats['cv_ocr_substituidas']:,} low_q_drop={stats['cv_ocr_descartadas_baixa_qualidade']:,} pii_drop={stats['cv_ocr_descartadas_pii']:,}",
        flush=True,
    )
    return res


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--gpu-worker", action="store_true")
    parser.add_argument("--tasks", type=Path)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()
    if args.gpu_worker:
        _gpu_worker_main(args.tasks, args.cache, limit=args.limit)

