"""Download, decodificação, auditoria de encoding e cruzamento do catálogo NLM."""

import csv
import hashlib
import html
import io
import json
import random
from pathlib import Path
from typing import Any

import requests

from nlm.classificacao import (
    RECONSTRUCT_INFECTO_RE,
    classificar_preliminar_lote_b,
    classificar_tipo_publicacao,
    detectar_temas,
)
from nlm.config import (
    CATALOG_DIR,
    CATALOG_URL,
    INFECTO_CSV,
    LITARCH_BASE_URL,
    PILOT_MANDATORY_IDS,
    PILOT_SEED,
    PILOT_SIZE,
    REQUEST_TIMEOUT,
    ensure_dirs,
    utc_now_iso,
)
from nlm.estado import register_catalog, upsert_catalog_rows


def _latest_catalog_csv() -> tuple[Path, dict[str, Any]] | None:
    files = sorted(CATALOG_DIR.glob("file_list_*.csv"))
    if not files:
        return None
    latest = files[-1]
    meta_path = latest.with_suffix(".meta.json")
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
    return latest, meta


def _download_catalog_snapshot() -> tuple[Path, dict[str, Any]]:
    ensure_dirs()
    ts = utc_now_iso().replace(":", "").replace("-", "")
    out_csv = CATALOG_DIR / f"file_list_{ts}.csv"
    part = out_csv.with_suffix(".csv.part")
    h = hashlib.sha256()
    with requests.get(CATALOG_URL, stream=True, timeout=REQUEST_TIMEOUT) as r:
        r.raise_for_status()
        with part.open("wb") as f:
            for chunk in r.iter_content(chunk_size=131072):
                if chunk:
                    f.write(chunk)
                    h.update(chunk)
    part.replace(out_csv)
    meta = {
        "baixado_utc": utc_now_iso(),
        "url": CATALOG_URL,
        "arquivo_local": str(out_csv),
        "sha256": h.hexdigest(),
        "bytes": out_csv.stat().st_size,
    }
    meta_part = out_csv.with_suffix(".meta.json.part")
    meta_part.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    meta_part.replace(out_csv.with_suffix(".meta.json"))
    return out_csv, meta


def _decode_catalog_lines(raw_bytes: bytes) -> tuple[str, list[dict[str, Any]]]:
    """Decodifica linha a linha registrando problemas de codificação UTF-8 -> cp1252."""
    decoded_lines: list[str] = []
    fallbacks: list[dict[str, Any]] = []
    for idx, line_bytes in enumerate(raw_bytes.splitlines(), start=1):
        try:
            decoded_lines.append(line_bytes.decode("utf-8"))
        except UnicodeDecodeError as exc:
            txt = line_bytes.decode("cp1252", errors="replace")
            decoded_lines.append(txt)
            # Tenta extrair NBK para auditoria
            nbk = ""
            parts = txt.split(",")
            if len(parts) >= 2:
                nbk = parts[-2].strip()
            fallbacks.append({"linha": idx, "nbk": nbk, "erro": str(exc)})
    return "\n".join(decoded_lines), fallbacks


def _load_infecto_csv() -> tuple[set[str], dict[str, Any]]:
    if not INFECTO_CSV.is_file():
        return set(), {
            "modo": "reconstruida_por_titulo",
            "csv_local": str(INFECTO_CSV),
            "presente": False,
        }
    seen_counts: dict[str, int] = {}
    rows_meta: dict[str, dict[str, str]] = {}
    with INFECTO_CSV.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            nbk = (row.get("id") or "").strip()
            if not nbk:
                continue
            seen_counts[nbk] = seen_counts.get(nbk, 0) + 1
            rows_meta[nbk] = {
                "titulo": (row.get("titulo") or "").strip(),
                "ano": (row.get("ano") or "").strip(),
                "pacote": (row.get("pacote") or "").strip(),
            }
    repetidos_csv = sorted(k for k, v in seen_counts.items() if v > 1)
    return set(rows_meta), {
        "modo": "csv_local",
        "csv_local": str(INFECTO_CSV),
        "presente": True,
        "total_linhas_csv": sum(seen_counts.values()),
        "ids_unicos_csv": len(rows_meta),
        "repetidos_no_csv": repetidos_csv,
        "rows_meta": rows_meta,
    }


def _select_pilot_ids(infecto_rows: list[dict[str, Any]]) -> set[str]:
    """Seleciona até 20 títulos de infectologia com semente fixa, incluindo obrigatórios e variando ano/editora."""
    by_id = {r["nbk"]: r for r in infecto_rows}
    selected: list[str] = []
    seen_pub_year: set[tuple[str, str]] = set()
    seen_pub: set[str] = set()

    for mid in PILOT_MANDATORY_IDS:
        if mid in by_id:
            selected.append(mid)
            seen_pub.add(by_id[mid]["editora"])
            seen_pub_year.add((by_id[mid]["editora"], by_id[mid]["ano"]))

    rng = random.Random(PILOT_SEED)
    pool = [r for r in infecto_rows if r["nbk"] not in selected]
    rng.shuffle(pool)

    # Primeiro prioriza diversidade de editora
    for r in pool:
        if len(selected) >= PILOT_SIZE:
            break
        if r["editora"] not in seen_pub:
            selected.append(r["nbk"])
            seen_pub.add(r["editora"])
            seen_pub_year.add((r["editora"], r["ano"]))

    # Depois diversidade (editora, ano)
    for r in pool:
        if len(selected) >= PILOT_SIZE:
            break
        if r["nbk"] in selected:
            continue
        if (r["editora"], r["ano"]) not in seen_pub_year:
            selected.append(r["nbk"])
            seen_pub_year.add((r["editora"], r["ano"]))

    # Completa se ainda faltar
    for r in pool:
        if len(selected) >= PILOT_SIZE:
            break
        if r["nbk"] not in selected:
            selected.append(r["nbk"])

    return set(selected)


def sync_catalog(conn, *, retomar: bool = False) -> dict[str, Any]:
    """Baixa ou reutiliza o catálogo NLM, cruza com fontes_infectologia_nlm.csv e popula SQLite."""
    cached = _latest_catalog_csv() if retomar else None
    if cached is not None:
        csv_path, meta = cached
        if not meta.get("sha256"):
            meta["sha256"] = hashlib.sha256(csv_path.read_bytes()).hexdigest()
        meta.setdefault("baixado_utc", utc_now_iso())
        meta.setdefault("url", CATALOG_URL)
        meta.setdefault("arquivo_local", str(csv_path))
        reused = True
    else:
        csv_path, meta = _download_catalog_snapshot()
        reused = False

    raw_bytes = csv_path.read_bytes()
    text, fallbacks = _decode_catalog_lines(raw_bytes)
    reader = csv.DictReader(io.StringIO(text))

    cat_seen_counts: dict[str, int] = {}
    parsed_rows: list[dict[str, Any]] = []
    for row in reader:
        nbk = (row.get("Accession ID") or "").strip()
        if not nbk:
            continue
        cat_seen_counts[nbk] = cat_seen_counts.get(nbk, 0) + 1
        file_rel = (row.get("File") or "").strip().lstrip("/")
        titulo = html.unescape((row.get("Title") or "").strip())
        editora = html.unescape((row.get("Publisher") or "").strip())
        ano = (row.get("Publication Year") or "").strip()
        last_updated = (row.get("Last Updated (YYYY-MM-DD HH:MM:SS)") or "").strip()
        url = f"{LITARCH_BASE_URL}{file_rel}"
        parsed_rows.append(
            {
                "nbk": nbk,
                "last_updated": last_updated,
                "file_rel": file_rel,
                "url": url,
                "titulo": titulo,
                "editora": editora,
                "ano": ano,
            }
        )

    repetidos_cat = sorted(k for k, v in cat_seen_counts.items() if v > 1)
    cat_ids = {r["nbk"] for r in parsed_rows}

    infecto_ids, infecto_info = _load_infecto_csv()
    if infecto_info["modo"] == "reconstruida_por_titulo":
        infecto_ids = {r["nbk"] for r in parsed_rows if RECONSTRUCT_INFECTO_RE.search(r["titulo"])}
        infecto_info["ids_reconstruidos"] = len(infecto_ids)
        ausentes = []
        atualizados = []
    else:
        rows_meta = infecto_info.pop("rows_meta")
        ausentes = sorted(infecto_ids - cat_ids)
        by_nbk = {r["nbk"]: r for r in parsed_rows}
        atualizados = []
        for nbk in sorted(infecto_ids & cat_ids):
            old = rows_meta[nbk]
            cur = by_nbk[nbk]
            if old["pacote"] and old["pacote"] != cur["url"]:
                atualizados.append({"nbk": nbk, "campo": "pacote", "antes": old["pacote"], "depois": cur["url"]})
            elif old["ano"] and old["ano"] != cur["ano"]:
                atualizados.append({"nbk": nbk, "campo": "ano", "antes": old["ano"], "depois": cur["ano"]})

    infecto_list = []
    for r in parsed_rows:
        if r["nbk"] in infecto_ids:
            r["lote"] = "A_infectologia"
            esp, temas, termos = detectar_temas(r["titulo"])
            if esp == "indefinido":
                esp, temas = "Infectologia", ["Infectologia"]
            elif "Infectologia" not in temas:
                temas = ["Infectologia"] + temas
            r["estado_selecao"] = "selecionado"
            r["especialidade"] = esp
            r["temas"] = temas
            r["tipo_publicacao"] = classificar_tipo_publicacao(r["titulo"], r["editora"])
            r["motivo_selecao"] = (
                "csv_infectologia_inicial"
                if infecto_info["modo"] == "csv_local"
                else f"reconstruida_titulo:{','.join(termos[:4])}"
            )
            infecto_list.append(r)
        else:
            r["lote"] = "B_restante"
            est_sel, esp, temas, tipo, motivo = classificar_preliminar_lote_b(r["titulo"], r["editora"])
            r["estado_selecao"] = est_sel
            r["especialidade"] = esp
            r["temas"] = temas
            r["tipo_publicacao"] = tipo
            r["motivo_selecao"] = motivo

    pilot_ids = _select_pilot_ids(infecto_list)
    for r in parsed_rows:
        r["is_piloto"] = 1 if r["nbk"] in pilot_ids else 0

    db_stats = upsert_catalog_rows(conn, parsed_rows)

    # Atualiza is_piloto caso já estivesse preservado
    conn.execute("UPDATE publicacoes SET is_piloto = 0 WHERE versao_corrente = 1")
    if pilot_ids:
        placeholders = ",".join("?" for _ in pilot_ids)
        conn.execute(f"UPDATE publicacoes SET is_piloto = 1 WHERE versao_corrente = 1 AND nbk IN ({placeholders})", list(pilot_ids))
    conn.commit()

    cruzamento = {
        **infecto_info,
        "total_catalogo": len(parsed_rows),
        "unicos_catalogo": len(cat_ids),
        "repetidos_no_catalogo": repetidos_cat,
        "lote_a_disponiveis": len(infecto_list),
        "lote_b_restantes": len(parsed_rows) - len(infecto_list),
        "ausentes_do_catalogo": ausentes,
        "atualizados_vs_csv": atualizados,
        "piloto_ids": sorted(pilot_ids),
        "reutilizou_copia_local": reused,
    }
    register_catalog(
        conn,
        baixado_utc=meta["baixado_utc"],
        url=meta["url"],
        arquivo_local=meta["arquivo_local"],
        sha256=meta["sha256"],
        total_linhas=len(parsed_rows),
        linhas_fallback=len(fallbacks),
        encoding_detalhes={"linhas": fallbacks},
        cruzamento=cruzamento,
    )
    conn.commit()
    return {
        "arquivo_catalogo": str(csv_path),
        "sha256": meta["sha256"],
        "reutilizou_copia": reused,
        "total_catalogo": len(parsed_rows),
        "linhas_encoding_fallback": len(fallbacks),
        "lote_a": len(infecto_list),
        "lote_b": len(parsed_rows) - len(infecto_list),
        "ausentes": len(ausentes),
        "atualizados": len(atualizados),
        "piloto_count": len(pilot_ids),
        **db_stats,
    }

