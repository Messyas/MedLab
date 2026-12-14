"""Extração de texto por página/seção, OCR de PDFs digitalizados e guarda de privacidade."""

import json
import re
import shutil
import subprocess
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pymupdf
from bs4 import BeautifulSoup

from ses.classify import (
    NOISE_TITLE_RE,
    PATIENT_PRIVATE_RE,
    classify_origin,
    classify_type,
    extract_edition,
    extract_parent_relation,
    extract_publication_date,
    extract_usage_evidence,
)
from ses.config import DATA_ROOT, UF_PORTALS
from ses.state import StateStore

EXTRACTED_DIR = DATA_ROOT / "extraidos"

FILLED_PATIENT_PATTERNS = [
    re.compile(r"(?i)prontu[aá]rio\s*(?:n[ºo°.:]*|eletr[oô]nico)\s*\d{4,}"),
    re.compile(r"(?i)paciente\s*:\s*[A-ZÀ-Þ][a-zà-ÿ]+(?:\s+[A-ZÀ-Þ][a-zà-ÿ]+){1,4}\s+(?:cpf|cns|dn|nasc)"),
    re.compile(r"(?i)(?:cpf|cart[aã]o\s+nacional\s+de\s+sa[uú]de)\s*:\s*\d{3}\.?\d{3}\.?\d{3}-?\d{2}"),
]


def _normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFC", text or "").replace("\xad", "")
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    return "\n".join(lines).strip()


def _run_windows_ocr_batch(image_paths: list[Path]) -> tuple[dict[str, str], str]:
    """Executa OCR em lote usando Windows.Media.Ocr (WinRT) via PowerShell."""
    if not image_paths:
        return {}, ""
    mapping_file = image_paths[0].parent / "_ocr_inputs.json"
    out_file = image_paths[0].parent / "_ocr_outputs.json"
    mapping_file.write_text(json.dumps([str(p) for p in image_paths]), encoding="utf-8")

    ps = rf"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{ $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' }})[0]
Function Await($WinRtTask, $ResultType) {{
    $netTask = $asTaskGeneric.MakeGenericMethod($ResultType).Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}}
[Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime] | Out-Null
[Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType=WindowsRuntime] | Out-Null

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new("pt-BR"))
if (-not $engine) {{ $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }}
if (-not $engine) {{ $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new("en-US")) }}
if (-not $engine) {{ throw "Nenhum motor Windows OCR disponível" }}

$paths = Get-Content -Raw -Encoding UTF8 "{mapping_file}" | ConvertFrom-Json
$results = @{{}}
foreach ($p in $paths) {{
    try {{
        $file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($p)) ([Windows.Storage.StorageFile])
        $stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $res = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $results[$p] = $res.Text
        $stream.Dispose()
    }} catch {{
        $results[$p] = ""
    }}
}}
$results | ConvertTo-Json -Compress | Set-Content -Encoding UTF8 "{out_file}"
"""
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=150,
        )
        data = json.loads(out_file.read_text(encoding="utf-8-sig"))
        return {k: str(v or "") for k, v in data.items()}, ""
    except Exception as exc:
        return {}, f"WindowsOCR falhou: {type(exc).__name__}: {exc}"[:300]


def _run_tesseract_batch(image_paths: list[Path], tesseract_bin: str) -> tuple[dict[str, str], str]:
    results: dict[str, str] = {}
    errors = []
    for p in image_paths:
        try:
            proc = subprocess.run(
                [tesseract_bin, str(p), "stdout", "-l", "por+eng"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if proc.returncode != 0:
                proc = subprocess.run(
                    [tesseract_bin, str(p), "stdout"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                )
            results[str(p)] = proc.stdout or ""
        except Exception as exc:
            errors.append(str(exc))
            results[str(p)] = ""
    return results, "; ".join(errors[:3])


def _extract_pdf(path: Path, enable_ocr: bool = True, max_ocr_pages: int = 80) -> dict:
    pages_out = []
    ocr_candidates: list[tuple[int, pymupdf.Page]] = []
    pdf_meta = {}
    ocr_errors = []

    with pymupdf.open(path) as doc:
        pdf_meta = dict(doc.metadata or {})
        total_pages = len(doc)
        for idx, page in enumerate(doc, start=1):
            raw_txt = _normalize_text(page.get_text("text", sort=True))
            non_ws = len(re.sub(r"\s+", "", raw_txt))
            if non_ws >= 45:
                pages_out.append({"pagina": idx, "secao": f"Página {idx}", "origem_texto": "nativo", "text": raw_txt})
            else:
                has_visual = bool(page.get_images(full=False))
                if enable_ocr and has_visual and len(ocr_candidates) < max_ocr_pages:
                    ocr_candidates.append((idx, page))
                    pages_out.append({"pagina": idx, "secao": f"Página {idx}", "origem_texto": "pendente_ocr", "text": raw_txt})
                else:
                    pages_out.append({"pagina": idx, "secao": f"Página {idx}", "origem_texto": "sem_texto", "text": raw_txt})

        if ocr_candidates:
            with tempfile.TemporaryDirectory(prefix="ses_ocr_") as tmpdir:
                tmp_dir = Path(tmpdir)
                img_map: dict[str, int] = {}
                img_paths: list[Path] = []
                for idx, page in ocr_candidates:
                    pix = page.get_pixmap(dpi=150)
                    img_p = tmp_dir / f"p_{idx:04d}.png"
                    pix.save(str(img_p))
                    img_map[str(img_p)] = idx
                    img_paths.append(img_p)

                tess = shutil.which("tesseract")
                if tess:
                    ocr_texts, err = _run_tesseract_batch(img_paths, tess)
                else:
                    ocr_texts, err = _run_windows_ocr_batch(img_paths)
                if err:
                    ocr_errors.append(err)

                by_page = {img_map[k]: _normalize_text(v) for k, v in ocr_texts.items() if k in img_map}
                for row in pages_out:
                    if row["origem_texto"] == "pendente_ocr":
                        ocr_t = by_page.get(row["pagina"], "")
                        if len(re.sub(r"\s+", "", ocr_t)) >= 30:
                            row["text"] = ocr_t
                            row["origem_texto"] = "ocr"
                        else:
                            row["origem_texto"] = "sem_texto_pos_ocr"

    native_cnt = sum(1 for p in pages_out if p["origem_texto"] == "nativo")
    ocr_cnt = sum(1 for p in pages_out if p["origem_texto"] == "ocr")
    non_empty_cnt = sum(1 for p in pages_out if len(re.sub(r"\s+", "", p["text"])) >= 45)

    if ocr_errors and ocr_cnt == 0 and native_cnt == 0:
        state = "falha_extracao"
    elif native_cnt > 0 and ocr_cnt > 0:
        state = "extraido_misto"
    elif ocr_cnt > 0 and native_cnt == 0:
        state = "extraido_ocr"
    elif non_empty_cnt > 0:
        state = "extraido"
    else:
        state = "sem_texto"

    return {
        "estado_extracao": state,
        "paginas_total": total_pages,
        "native_pages": native_cnt,
        "ocr_pages": ocr_cnt,
        "ocr_errors": ocr_errors,
        "pdf_title": (pdf_meta.get("title") or "").strip(),
        "pdf_creation_date": (pdf_meta.get("creationDate") or "").strip(),
        "sections": [p for p in pages_out if p["text"].strip()],
    }


def _extract_html(path: Path) -> dict:
    raw = path.read_bytes()
    soup = BeautifulSoup(raw, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "nav", "header", "footer", "aside"]):
        tag.decompose()
    for sel in (".menu", ".navbar", ".breadcrumb", ".breadcrumbs", ".rodape", ".footer", ".sidebar", "#menu", "#footer", "#header"):
        for el in soup.select(sel):
            el.decompose()
    main = (
        soup.select_one("article")
        or soup.select_one("main")
        or soup.select_one(".entry-content, .post-content, .field-name-body, .portlet-body, #content-core, #content")
        or soup.body
        or soup
    )
    sections = []
    cur_heading = "Conteúdo principal"
    cur_buf: list[str] = []
    for el in main.find_all(["h1", "h2", "h3", "p", "li", "tr"], recursive=True):
        txt = " ".join(el.get_text(" ", strip=True).split())
        if not txt:
            continue
        if el.name in ("h1", "h2", "h3"):
            if cur_buf:
                sections.append({"pagina": len(sections) + 1, "secao": cur_heading, "origem_texto": "nativo", "text": "\n".join(cur_buf)})
                cur_buf = []
            cur_heading = txt[:160]
        else:
            if not cur_buf or cur_buf[-1] != txt:
                cur_buf.append(txt)
    if cur_buf:
        sections.append({"pagina": len(sections) + 1, "secao": cur_heading, "origem_texto": "nativo", "text": "\n".join(cur_buf)})
    if not sections:
        full_txt = _normalize_text(main.get_text("\n", strip=True))
        if full_txt:
            sections.append({"pagina": 1, "secao": "Conteúdo principal", "origem_texto": "nativo", "text": full_txt})
    return {
        "estado_extracao": "extraido" if sections else "sem_texto",
        "paginas_total": len(sections),
        "sections": sections,
    }


def _extract_docx(path: Path) -> dict:
    with zipfile.ZipFile(path) as zf:
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    paras = []
    for p in root.findall(".//w:p", ns):
        texts = [t.text or "" for t in p.findall(".//w:t", ns)]
        line = " ".join("".join(texts).split())
        if line:
            paras.append(line)
    # Agrupa em seções de ~3500 caracteres
    sections = []
    buf: list[str] = []
    cur_len = 0
    for line in paras:
        buf.append(line)
        cur_len += len(line)
        if cur_len >= 3500:
            sections.append({"pagina": len(sections) + 1, "secao": f"Seção {len(sections) + 1}", "origem_texto": "nativo", "text": "\n".join(buf)})
            buf, cur_len = [], 0
    if buf:
        sections.append({"pagina": len(sections) + 1, "secao": f"Seção {len(sections) + 1}", "origem_texto": "nativo", "text": "\n".join(buf)})
    return {"estado_extracao": "extraido" if sections else "sem_texto", "paginas_total": len(sections), "sections": sections}


def _extract_odt(path: Path) -> dict:
    with zipfile.ZipFile(path) as zf:
        xml_bytes = zf.read("content.xml")
    root = ET.fromstring(xml_bytes)
    paras = []
    for elem in root.iter():
        if elem.tag.endswith("}p") or elem.tag.endswith("}h"):
            txt = " ".join("".join(elem.itertext()).split())
            if txt:
                paras.append(txt)
    full = "\n".join(paras)
    sections = [{"pagina": 1, "secao": "Documento ODT", "origem_texto": "nativo", "text": full}] if full else []
    return {"estado_extracao": "extraido" if sections else "sem_texto", "paginas_total": len(sections), "sections": sections}


def _extract_epub(path: Path) -> dict:
    sections = []
    with zipfile.ZipFile(path) as zf:
        html_files = sorted(n for n in zf.namelist() if n.lower().endswith((".xhtml", ".html", ".htm")))
        for name in html_files:
            soup = BeautifulSoup(zf.read(name), "html.parser")
            txt = _normalize_text(soup.get_text("\n", strip=True))
            if len(txt) >= 120:
                heading = soup.find(["h1", "h2", "title"])
                sec_name = " ".join(heading.get_text(" ", strip=True).split())[:150] if heading else Path(name).stem
                sections.append({"pagina": len(sections) + 1, "secao": sec_name, "origem_texto": "nativo", "text": txt})
    return {"estado_extracao": "extraido" if sections else "sem_texto", "paginas_total": len(sections), "sections": sections}


def _extract_xlsx(path: Path) -> dict:
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    sections = []
    try:
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            rows_txt = []
            for row in ws.iter_rows(values_only=True):
                vals = [" ".join(str(v).split()) for v in row if v is not None and str(v).strip()]
                if vals:
                    rows_txt.append(" | ".join(vals))
            if rows_txt:
                sections.append(
                    {
                        "pagina": len(sections) + 1,
                        "secao": str(sheet_name)[:140],
                        "origem_texto": "nativo",
                        "text": "\n".join(rows_txt),
                    }
                )
    finally:
        wb.close()
    return {"estado_extracao": "extraido" if sections else "sem_texto", "paginas_total": len(sections), "sections": sections}


def _extract_txt(path: Path) -> dict:
    raw = path.read_bytes()
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            text = ""
    text = _normalize_text(text)
    if not text:
        return {"estado_extracao": "sem_texto", "paginas_total": 0, "sections": []}
    sections = []
    for i in range(0, len(text), 4000):
        sections.append({"pagina": len(sections) + 1, "secao": f"Bloco {len(sections) + 1}", "origem_texto": "nativo", "text": text[i : i + 4000]})
    return {"estado_extracao": "extraido", "paginas_total": len(sections), "sections": sections}


def _looks_like_patient_record(text: str, titulo: str) -> bool:
    if PATIENT_PRIVATE_RE.search(titulo + "\n" + text[:3000]):
        return True
    # Documento curto com múltiplos campos preenchidos de paciente
    if len(text) < 15000:
        hits = sum(bool(p.search(text)) for p in FILLED_PATIENT_PATTERNS)
        if hits >= 2:
            return True
    return False


def extract_document_worker(doc: dict, enable_ocr: bool = True, force: bool = False) -> tuple[str, dict | None, dict]:
    """Extrai texto do documento em função isolada (compatível com ProcessPoolExecutor)."""
    doc_id = doc["doc_id"]
    if doc["estado_download"] not in ("baixado", "existente"):
        return doc_id, None, {"estado_extracao": "nao_aplicavel"}

    EXTRACTED_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = EXTRACTED_DIR / f"{doc_id}.json"

    if not force and cache_path.is_file() and doc["estado_extracao"] in ("extraido", "extraido_ocr", "extraido_misto", "sem_texto"):
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if cached.get("sha256") == doc.get("sha256"):
                return doc_id, cached, {}
        except Exception:
            pass

    file_path = Path(doc["caminho_local"])
    if not file_path.is_file():
        return doc_id, None, {"estado_extracao": "falha_extracao", "observacoes": "arquivo_local_ausente"}

    fmt = doc.get("formato") or "desconhecido"
    try:
        if fmt == "pdf":
            res = _extract_pdf(file_path, enable_ocr=enable_ocr)
        elif fmt == "html":
            res = _extract_html(file_path)
        elif fmt == "docx":
            res = _extract_docx(file_path)
        elif fmt == "xlsx":
            res = _extract_xlsx(file_path)
        elif fmt == "odt":
            res = _extract_odt(file_path)
        elif fmt == "epub":
            res = _extract_epub(file_path)
        elif fmt == "txt":
            res = _extract_txt(file_path)
        elif fmt == "zip":
            return doc_id, None, {"estado_extracao": "nao_aplicavel", "observacoes": "arquivo_zip_descompactado"}
        else:
            return doc_id, None, {"estado_extracao": "falha_extracao", "observacoes": f"formato_nao_suportado={fmt}"}
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"[:300]
        return doc_id, {"doc_id": doc_id, "sha256": doc["sha256"], "estado_extracao": "falha_extracao", "error": err, "sections": []}, {
            "estado_extracao": "falha_extracao",
            "observacoes": err,
        }

    sections = res.get("sections", [])
    full_text = "\n\n".join(s["text"] for s in sections)
    head_text = "\n".join(s["text"] for s in sections[:3])

    if full_text and _looks_like_patient_record(full_text, doc["titulo"]):
        return doc_id, None, {
            "estado_download": "excluido_escopo",
            "estado_extracao": res["estado_extracao"],
            "status_dedup": "excluido_escopo",
            "dedup_motivo": "privacidade_documento_paciente",
            "paginas": res.get("paginas_total", len(sections)),
        }

    if full_text and NOISE_TITLE_RE.search(doc["titulo"]) and not re.search(r"(?i)protocolo|pcdt|ceaf|medicamento", head_text[:1500]):
        return doc_id, None, {
            "estado_download": "excluido_escopo",
            "estado_extracao": res["estado_extracao"],
            "status_dedup": "excluido_escopo",
            "dedup_motivo": "ruido_administrativo_pos_extracao",
            "paginas": res.get("paginas_total", len(sections)),
        }

    GENERIC_TITLES = {"visualizar", "baixar", "baixar documento", "download", "acesse", "acesse aqui", "veja aqui", "veja aqui!", "clique aqui", "saiba mais", "leia mais", "anexo", "pdf", "desconhecido", ""}
    titulo = doc["titulo"]
    if titulo.strip().lower() in GENERIC_TITLES or len(titulo.strip()) < 6:
        if res.get("pdf_title") and res["pdf_title"].strip().lower() not in GENERIC_TITLES and len(res["pdf_title"].strip()) >= 6:
            titulo = res["pdf_title"].strip()[:300]
        elif head_text:
            first_lines = [ln.strip() for ln in head_text.splitlines() if len(ln.strip()) >= 8]
            if first_lines:
                titulo = " — ".join(first_lines[:2])[:260]

    new_tipo = classify_type(titulo, doc["url_final"], head_text, formato=fmt)
    if doc["tipo"] not in ("desconhecido", "outro_clinico", "pagina_clinica") and new_tipo == "outro_clinico":
        new_tipo = doc["tipo"]

    new_origem = classify_origin(doc["uf"], doc["url_original"], doc["url_final"], titulo, head_text)
    if new_origem == "desconhecido" and doc["origem"] != "desconhecido":
        new_origem = doc["origem"]

    new_orgao = doc["orgao_emissor"]
    if new_origem == "federal":
        new_orgao = "Ministério da Saúde / CONITEC (republicação estadual)"
    elif new_origem == "estadual" and ("desconhecido" in new_orgao or "Ministério" in new_orgao):
        new_orgao = UF_PORTALS[doc["uf"]]["orgao"]

    pub_date = doc["data_publicacao"]
    if pub_date == "desconhecido":
        pub_date = extract_publication_date(doc["url_final"], titulo, head_text)
    edicao = doc["edicao"]
    if edicao == "desconhecido":
        edicao = extract_edition(titulo, head_text)
    obra_pai, relacao = doc["obra_pai"], doc["relacao_obra"]
    if relacao in ("desconhecido", "documento_isolado"):
        p_obra, p_rel = extract_parent_relation(titulo, doc["url_final"], head_text)
        if p_rel != "documento_isolado":
            obra_pai, relacao = p_obra, p_rel

    evidencia = extract_usage_evidence(full_text, doc["evidencia_uso"])

    payload = {
        "doc_id": doc_id,
        "uf": doc["uf"],
        "sha256": doc["sha256"],
        "estado_extracao": res["estado_extracao"],
        "paginas_total": res.get("paginas_total", len(sections)),
        "ocr_errors": res.get("ocr_errors", []),
        "sections": sections,
    }
    cache_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    obs = doc.get("observacoes") or ""
    if res.get("ocr_errors"):
        obs = (obs + " | ocr_err=" + "; ".join(res["ocr_errors"])).strip(" |")

    updates = {
        "titulo": titulo,
        "tipo": new_tipo,
        "origem": new_origem,
        "orgao_emissor": new_orgao,
        "data_publicacao": pub_date,
        "edicao": edicao,
        "obra_pai": obra_pai,
        "relacao_obra": relacao,
        "estado_extracao": res["estado_extracao"],
        "paginas": res.get("paginas_total", len(sections)),
        "evidencia_uso": evidencia,
        "observacoes": obs[:500],
    }
    return doc_id, payload, updates


def extract_document(store: StateStore, doc: dict, enable_ocr: bool = True, force: bool = False) -> dict | None:
    """Extrai texto do documento, atualiza metadados e cacheia resultado em JSON."""
    doc_id, payload, updates = extract_document_worker(doc, enable_ocr=enable_ocr, force=force)
    if updates:
        store.update_document(doc_id, **updates)
    return payload

