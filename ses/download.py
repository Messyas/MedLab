"""Download atômico, validação de formato sem depender de extensão e retomada."""

import hashlib
import re
import zipfile
from pathlib import Path
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from ses.classify import CLINICAL_TITLE_RE, NOISE_TITLE_RE, classify_type
from ses.config import RAW_DIR
from ses.discover import extract_clean_body_text
from ses.http_client import PoliteHttpClient
from ses.state import StateStore, utc_now

SOFT_ERROR_RE = re.compile(
    r"(?i)(?:p[aá]gina\s+n[aã]o\s+encontrada|erro\s+404|error\s+404|404\s+not\s+found|"
    r"arquivo\s+n[aã]o\s+encontrado|documento\s+n[aã]o\s+encontrado|"
    r"bad\s+gateway|502\s+bad|service\s+unavailable|internal\s+server\s+error|"
    r"acesso\s+negado|forbidden|the\s+requested\s+url\s+was\s+not\s+found)"
)


def detect_magic_format(path: Path, content_type: str = "", url_final: str = "") -> str:
    """Identifica o formato real pelos bytes iniciais do arquivo."""
    with path.open("rb") as fh:
        head = fh.read(2048)
    stripped = head.lstrip()
    if head.startswith(b"%PDF-") or b"%PDF-" in head[:1024]:
        return "pdf"
    if head.startswith(b"{\\rtf"):
        return "rtf"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "doc"
    if head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06"):
        try:
            with zipfile.ZipFile(path) as zf:
                names = set(zf.namelist())
                if "word/document.xml" in names:
                    return "docx"
                if "xl/workbook.xml" in names:
                    return "xlsx"
                if "META-INF/container.xml" in names:
                    return "epub"
                if "mimetype" in names:
                    mt = zf.read("mimetype").decode("utf-8", errors="ignore")
                    if "opendocument" in mt:
                        return "odt"
                return "zip"
        except Exception:
            return "zip"
    if (
        stripped.startswith(b"<!DOCTYPE")
        or stripped.startswith(b"<html")
        or stripped.startswith(b"<HTML")
        or b"<html" in head.lower()
        or "html" in content_type
    ):
        return "html"
    if "text/plain" in content_type or url_final.lower().endswith(".txt"):
        return "txt"
    return "desconhecido"


def compute_sha256_and_size(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


def is_valid_existing_file(doc: dict) -> bool:
    rel = doc.get("caminho_local") or ""
    if not rel or rel == "desconhecido":
        return False
    p = Path(rel)
    if not p.is_file():
        return False
    size = p.stat().st_size
    if size < 10:
        return False
    if doc.get("tamanho") and int(doc["tamanho"]) != size:
        return False
    fmt = detect_magic_format(p, url_final=doc.get("url_final") or "")
    if fmt == "desconhecido":
        return False
    if doc.get("sha256") and doc["sha256"] not in ("desconhecido", ""):
        sha, _ = compute_sha256_and_size(p)
        if sha != doc["sha256"]:
            return False
    return True


def _find_embedded_doc_url(html_bytes: bytes, base_url: str) -> str | None:
    soup = BeautifulSoup(html_bytes, "html.parser")
    # Meta refresh
    meta = soup.select_one('meta[http-equiv="refresh" i][content]')
    if meta:
        m = re.search(r"url=([^;'\"]+)", meta.get("content", ""), re.I)
        if m:
            return urljoin(base_url, m.group(1).strip())
    # Google Drive confirm download form/link
    if "drive.google.com" in base_url or "drive.usercontent.google.com" in base_url:
        form = soup.select_one("form#download-form[action]")
        if form:
            action = form["action"]
            params = []
            for inp in form.select("input[name][value]"):
                params.append(f"{inp['name']}={inp['value']}")
            if params:
                return f"{action}?{'&'.join(params)}"
    # Iframe / embed PDF
    for el in soup.select("iframe[src], embed[src], object[data]"):
        src = el.get("src") or el.get("data") or ""
        if any(k in src.lower() for k in (".pdf", "action=d", "download", "@@display-file", "/documents/")):
            return urljoin(base_url, src)
    return None


class DownloadRunner:
    """Baixa documentos candidatos com gravação atômica e reaproveitamento."""

    def __init__(self, store: StateStore, client: PoliteHttpClient, max_attempts: int = 3):
        self.store = store
        self.client = client
        self.max_attempts = max_attempts

    def download_document(self, doc: dict, retry_failures: bool = False) -> str:
        """Processa download de um documento; retorna estado final."""
        doc_id = doc["doc_id"]
        uf = doc["uf"]
        state = doc["estado_download"]

        # Reaproveita arquivo válido existente
        if state in ("baixado", "existente") and is_valid_existing_file(doc):
            if state != "existente":
                self.store.update_document(doc_id, estado_download="existente")
            return "existente"

        if state in ("bloqueio_acesso", "excluido_escopo", "invalido_ou_erro"):
            return state

        if state == "falha_transitoria" and not retry_failures:
            return state

        if state == "falha_transitoria" and int(doc.get("tentativas") or 0) >= self.max_attempts:
            return state

        uf_dir = RAW_DIR / uf
        uf_dir.mkdir(parents=True, exist_ok=True)
        temp_target = uf_dir / f"{doc_id}.tmp"
        attempts = int(doc.get("tentativas") or 0) + 1

        res = self.client.stream_to_file(doc["url_original"], temp_target)
        if not res.ok and doc["url_original"].startswith("http://") and res.error_kind == "transitoria":
            https_url = "https://" + doc["url_original"][len("http://"):]
            res_https = self.client.stream_to_file(https_url, temp_target)
            if res_https.ok:
                res = res_https
        part = temp_target.with_name(temp_target.name + ".part")

        if not res.ok:
            part.unlink(missing_ok=True)
            if res.error_kind == "bloqueio_acesso":
                dl_state = "bloqueio_acesso"
            elif res.error_kind == "not_found":
                dl_state = "invalido_ou_erro"
            else:
                dl_state = "falha_transitoria"
            self.store.update_document(
                doc_id,
                estado_download=dl_state,
                tentativas=attempts,
                ultimo_erro=res.error_detail,
                url_final=res.url_final or doc["url_original"],
                data_coleta=utc_now(),
            )
            return dl_state

        fmt = detect_magic_format(part, res.content_type, res.url_final)

        # Se veio HTML, verifica wrapper com PDF embutido ou erro disfarçado (soft 404)
        if fmt == "html":
            raw_bytes = part.read_bytes()
            head_txt = raw_bytes[:20000].decode("utf-8", errors="replace")
            if SOFT_ERROR_RE.search(head_txt) and len(raw_bytes) < 60000:
                part.unlink(missing_ok=True)
                self.store.update_document(
                    doc_id,
                    estado_download="invalido_ou_erro",
                    tentativas=attempts,
                    ultimo_erro="Página HTML de erro (soft-404/indisponível) recebida em vez do documento",
                    url_final=res.url_final,
                    data_coleta=utc_now(),
                )
                return "invalido_ou_erro"

            embedded = _find_embedded_doc_url(raw_bytes, res.url_final)
            if embedded and embedded != res.url_final:
                part.unlink(missing_ok=True)
                res2 = self.client.stream_to_file(embedded, temp_target)
                if res2.ok and part.exists():
                    fmt2 = detect_magic_format(part, res2.content_type, res2.url_final)
                    if fmt2 != "html":
                        res = res2
                        fmt = fmt2
                    else:
                        part.unlink(missing_ok=True)
                        # Volta a salvar o HTML original abaixo se tiver conteúdo clínico
                        part.write_bytes(raw_bytes)
                else:
                    part.write_bytes(raw_bytes)

            if fmt == "html":
                soup = BeautifulSoup(part.read_bytes(), "html.parser")
                title, body_text = extract_clean_body_text(soup)
                if not body_text or NOISE_TITLE_RE.search(title):
                    part.unlink(missing_ok=True)
                    self.store.update_document(
                        doc_id,
                        estado_download="invalido_ou_erro",
                        tentativas=attempts,
                        ultimo_erro="HTML recebido sem conteúdo clínico substancial (provável hub/visualizador/erro)",
                        url_final=res.url_final,
                        data_coleta=utc_now(),
                    )
                    return "invalido_ou_erro"
                if not CLINICAL_TITLE_RE.search(f"{title} {doc.get('titulo','')} {body_text[:1500]}"):
                    part.unlink(missing_ok=True)
                    self.store.update_document(
                        doc_id,
                        estado_download="excluido_escopo",
                        tentativas=attempts,
                        ultimo_erro="Página HTML fora do escopo clínico/farmacêutico",
                        url_final=res.url_final,
                        data_coleta=utc_now(),
                    )
                    return "excluido_escopo"

        if fmt == "desconhecido":
            part.unlink(missing_ok=True)
            self.store.update_document(
                doc_id,
                estado_download="invalido_ou_erro",
                tentativas=attempts,
                ultimo_erro=f"Formato inválido/não reconhecido (content-type={res.content_type})",
                url_final=res.url_final,
                data_coleta=utc_now(),
            )
            return "invalido_ou_erro"

        final_path = uf_dir / f"{doc_id}.{fmt}"
        part.replace(final_path)
        sha256, size = compute_sha256_and_size(final_path)

        # Se for ZIP, extrai documentos internos relevantes de forma segura
        if fmt == "zip":
            self._unpack_zip(doc, final_path, res.url_final)

        new_tipo = doc["tipo"]
        if new_tipo == "desconhecido" or fmt == "html":
            new_tipo = classify_type(doc["titulo"], res.url_final, "", formato=fmt)

        self.store.update_document(
            doc_id,
            estado_download="baixado",
            tentativas=attempts,
            ultimo_erro="",
            url_final=res.url_final,
            data_coleta=utc_now(),
            caminho_local=final_path.as_posix(),
            formato=fmt,
            tamanho=size,
            sha256=sha256,
            tipo=new_tipo,
        )
        return "baixado"

    def _unpack_zip(self, parent_doc: dict, zip_path: Path, url_final: str) -> None:
        uf = parent_doc["uf"]
        extract_dir = RAW_DIR / uf / f"{parent_doc['doc_id']}_zip"
        try:
            with zipfile.ZipFile(zip_path) as zf:
                for member in zf.infolist():
                    if member.is_dir():
                        continue
                    ext = Path(member.filename).suffix.lower().lstrip(".")
                    if ext not in ("pdf", "docx", "doc", "odt", "epub", "txt", "html"):
                        continue
                    if member.file_size > 150 * 1024 * 1024:
                        continue
                    safe_rel = Path(member.filename).name
                    extract_dir.mkdir(parents=True, exist_ok=True)
                    dest = extract_dir / safe_rel
                    tmp = dest.with_name(dest.name + ".part")
                    with zf.open(member) as src, tmp.open("wb") as out:
                        out.write(src.read())
                    fmt = detect_magic_format(tmp)
                    if fmt == "desconhecido":
                        tmp.unlink(missing_ok=True)
                        continue
                    final_dest = extract_dir / f"{Path(safe_rel).stem}.{fmt}"
                    tmp.replace(final_dest)
                    sha, size = compute_sha256_and_size(final_dest)
                    child_url = f"{url_final}#zip={member.filename}"
                    did = self.store.upsert_candidate(
                        uf=uf,
                        url_original=child_url,
                        pagina_descoberta=parent_doc["pagina_descoberta"],
                        titulo=f"{parent_doc['titulo']} - {Path(member.filename).stem}",
                        orgao_emissor=parent_doc["orgao_emissor"],
                        tipo=classify_type(member.filename, child_url, formato=fmt),
                        origem=parent_doc["origem"],
                        obra_pai=parent_doc["titulo"],
                        relacao_obra="capitulo" if "cap" in member.filename.lower() else "volume",
                        formato=fmt,
                        evidencia_uso=parent_doc["evidencia_uso"],
                    )
                    self.store.update_document(
                        did,
                        estado_download="baixado",
                        url_final=child_url,
                        data_coleta=utc_now(),
                        caminho_local=final_dest.as_posix(),
                        formato=fmt,
                        tamanho=size,
                        sha256=sha,
                    )
        except Exception:
            pass

