"""Persistência em SQLite e normalização canônica para coleta retomável."""

import hashlib
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from ses.config import DB_PATH

TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
}


def utc_now() -> str:
    """Retorna carimbo UTC ISO-8601."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def canonicalize_url(url: str) -> str:
    """Normaliza URL removendo fragmentos, parâmetros de rastreio e barras redundantes."""
    raw = (url or "").strip()
    if not raw:
        return ""
    import re
    raw = re.sub(r"^https?://[^/]+(https?://)", r"\1", raw, flags=re.IGNORECASE)
    p = urlparse(raw)
    scheme = (p.scheme or "https").lower()
    netloc = p.netloc.lower()
    if netloc.endswith(":80") and scheme == "http":
        netloc = netloc[:-3]
    elif netloc.endswith(":443") and scheme == "https":
        netloc = netloc[:-4]
    path = p.path or "/"
    while "//" in path:
        path = path.replace("//", "/")
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    qs = [
        (k, v)
        for k, v in parse_qsl(p.query, keep_blank_values=True)
        if k.lower() not in TRACKING_PARAMS
        and not (k == "t" and "/documents/" in path and v.isdigit())
        and k.lower() != "attach"
    ]
    # Liferay usa ?t=<timestamp> como cache-buster em /documents/...; preservamos query de download
    # exceto parâmetros puramente de tracking.
    query = urlencode(sorted(qs))
    return urlunparse((scheme, netloc, path, p.params, query, ""))


def make_doc_id(uf: str, canonical_url: str) -> str:
    """Gera identificador estável do documento por UF e URL canônica."""
    digest = hashlib.sha256(f"{uf}|{canonical_url}".encode("utf-8")).hexdigest()
    return f"{uf}_{digest[:14]}"


class StateStore:
    """Armazenamento persistente de páginas, rotas de descoberta e documentos."""

    def __init__(self, db_path: Path = DB_PATH):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=60.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS uf_routes (
                uf TEXT NOT NULL,
                route TEXT NOT NULL,
                status TEXT NOT NULL,
                items_found INTEGER NOT NULL DEFAULT 0,
                detail TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (uf, route)
            );

            CREATE TABLE IF NOT EXISTS pages (
                uf TEXT NOT NULL,
                url_canonica TEXT NOT NULL,
                url_original TEXT NOT NULL,
                url_final TEXT NOT NULL DEFAULT '',
                route TEXT NOT NULL DEFAULT '',
                depth INTEGER NOT NULL DEFAULT 0,
                status_code INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                titulo TEXT NOT NULL DEFAULT '',
                links_found INTEGER NOT NULL DEFAULT 0,
                error_detail TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (uf, url_canonica)
            );

            CREATE TABLE IF NOT EXISTS documents (
                doc_id TEXT PRIMARY KEY,
                uf TEXT NOT NULL,
                orgao_emissor TEXT NOT NULL DEFAULT 'desconhecido',
                titulo TEXT NOT NULL DEFAULT 'desconhecido',
                tipo TEXT NOT NULL DEFAULT 'desconhecido',
                origem TEXT NOT NULL DEFAULT 'desconhecido',
                pagina_descoberta TEXT NOT NULL DEFAULT 'desconhecido',
                url_original TEXT NOT NULL,
                url_canonica TEXT NOT NULL,
                url_final TEXT NOT NULL DEFAULT 'desconhecido',
                data_publicacao TEXT NOT NULL DEFAULT 'desconhecido',
                edicao TEXT NOT NULL DEFAULT 'desconhecido',
                obra_pai TEXT NOT NULL DEFAULT 'desconhecido',
                relacao_obra TEXT NOT NULL DEFAULT 'desconhecido',
                data_coleta TEXT NOT NULL DEFAULT 'desconhecido',
                caminho_local TEXT NOT NULL DEFAULT 'desconhecido',
                formato TEXT NOT NULL DEFAULT 'desconhecido',
                tamanho INTEGER DEFAULT NULL,
                sha256 TEXT NOT NULL DEFAULT 'desconhecido',
                estado_download TEXT NOT NULL DEFAULT 'pendente',
                tentativas INTEGER NOT NULL DEFAULT 0,
                ultimo_erro TEXT NOT NULL DEFAULT '',
                estado_extracao TEXT NOT NULL DEFAULT 'pendente',
                paginas INTEGER DEFAULT NULL,
                evidencia_uso TEXT NOT NULL DEFAULT 'desconhecido',
                status_dedup TEXT NOT NULL DEFAULT 'pendente',
                dedup_motivo TEXT NOT NULL DEFAULT '',
                dedup_referencia TEXT NOT NULL DEFAULT '',
                sobreposicao_base TEXT NOT NULL DEFAULT 'nao_comparado',
                adiciona_texto_novo TEXT NOT NULL DEFAULT 'desconhecido',
                observacoes TEXT NOT NULL DEFAULT '',
                UNIQUE (uf, url_canonica)
            );

            CREATE TABLE IF NOT EXISTS uf_usage (
                uf TEXT NOT NULL,
                url TEXT NOT NULL,
                snippet TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (uf, url)
            );

            CREATE INDEX IF NOT EXISTS idx_docs_uf_dl ON documents(uf, estado_download);
            CREATE INDEX IF NOT EXISTS idx_docs_sha ON documents(sha256);
            """
        )
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def set_route(self, uf: str, route: str, status: str, items_found: int = 0, detail: str = "") -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO uf_routes (uf, route, status, items_found, detail, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(uf, route) DO UPDATE SET
                    status=excluded.status,
                    items_found=excluded.items_found,
                    detail=excluded.detail,
                    updated_at=excluded.updated_at
                """,
                (uf, route, status, items_found, detail[:500], utc_now()),
            )
            self._conn.commit()

    def get_routes(self, uf: str) -> dict[str, dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM uf_routes WHERE uf = ? ORDER BY route", (uf,)
            ).fetchall()
        return {r["route"]: dict(r) for r in rows}

    def record_page(
        self,
        uf: str,
        url_original: str,
        url_final: str,
        route: str,
        depth: int,
        status_code: int,
        status: str,
        titulo: str = "",
        links_found: int = 0,
        error_detail: str = "",
    ) -> None:
        canon = canonicalize_url(url_original)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO pages (
                    uf, url_canonica, url_original, url_final, route, depth,
                    status_code, status, titulo, links_found, error_detail, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(uf, url_canonica) DO UPDATE SET
                    url_final=excluded.url_final,
                    status_code=excluded.status_code,
                    status=excluded.status,
                    titulo=CASE WHEN excluded.titulo != '' THEN excluded.titulo ELSE pages.titulo END,
                    links_found=excluded.links_found,
                    error_detail=excluded.error_detail,
                    updated_at=excluded.updated_at
                """,
                (
                    uf,
                    canon,
                    url_original,
                    url_final,
                    route,
                    depth,
                    status_code,
                    status,
                    titulo[:250],
                    links_found,
                    error_detail[:500],
                    utc_now(),
                ),
            )
            self._conn.commit()

    def is_page_done(self, uf: str, url: str) -> bool:
        canon = canonicalize_url(url)
        with self._lock:
            row = self._conn.execute(
                "SELECT status FROM pages WHERE uf = ? AND url_canonica = ?",
                (uf, canon),
            ).fetchone()
        return bool(row and row["status"] in ("ok", "blocked", "not_found"))

    def get_pages_for_uf(self, uf: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM pages WHERE uf = ? ORDER BY depth, url_canonica", (uf,)
            ).fetchall()
        return [dict(r) for r in rows]

    def enqueue_page(self, uf: str, url: str, route: str, depth: int) -> None:
        canon = canonicalize_url(url)
        with self._lock:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO pages (
                    uf, url_canonica, url_original, route, depth, status, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'queued', ?)
                """,
                (uf, canon, url, route, depth, utc_now()),
            )
            self._conn.commit()

    def get_queued_pages(self, uf: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM pages WHERE uf = ? AND status = 'queued' ORDER BY depth, url_canonica",
                (uf,),
            ).fetchall()
        return [dict(r) for r in rows]

    def upsert_usage(self, uf: str, url: str, snippet: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO uf_usage (uf, url, snippet, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(uf, url) DO UPDATE SET
                    snippet=excluded.snippet,
                    updated_at=excluded.updated_at
                """,
                (uf, url, snippet[:500], utc_now()),
            )
            self._conn.commit()

    def get_usage_for_uf(self, uf: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM uf_usage WHERE uf = ?", (uf,)).fetchall()
        return [dict(r) for r in rows]

    def upsert_candidate(
        self,
        uf: str,
        url_original: str,
        pagina_descoberta: str,
        titulo: str = "desconhecido",
        orgao_emissor: str = "desconhecido",
        tipo: str = "desconhecido",
        origem: str = "desconhecido",
        data_publicacao: str = "desconhecido",
        edicao: str = "desconhecido",
        obra_pai: str = "desconhecido",
        relacao_obra: str = "desconhecido",
        formato: str = "desconhecido",
        evidencia_uso: str = "desconhecido",
        observacoes: str = "",
    ) -> str:
        canon = canonicalize_url(url_original)
        doc_id = make_doc_id(uf, canon)
        with self._lock:
            existing = self._conn.execute(
                "SELECT titulo, tipo, origem, orgao_emissor, data_publicacao, edicao, obra_pai, relacao_obra, evidencia_uso FROM documents WHERE doc_id = ?",
                (doc_id,),
            ).fetchone()
            if existing:
                # Atualiza somente campos que ainda estavam 'desconhecido'
                updates = {}
                for col, val in [
                    ("titulo", titulo),
                    ("tipo", tipo),
                    ("origem", origem),
                    ("orgao_emissor", orgao_emissor),
                    ("data_publicacao", data_publicacao),
                    ("edicao", edicao),
                    ("obra_pai", obra_pai),
                    ("relacao_obra", relacao_obra),
                    ("evidencia_uso", evidencia_uso),
                ]:
                    if (existing[col] in ("desconhecido", "", None)) and val not in ("desconhecido", "", None):
                        updates[col] = val
                if updates:
                    assignments = ", ".join(f"{k} = ?" for k in updates)
                    self._conn.execute(
                        f"UPDATE documents SET {assignments} WHERE doc_id = ?",
                        (*updates.values(), doc_id),
                    )
                    self._conn.commit()
                return doc_id

            self._conn.execute(
                """
                INSERT INTO documents (
                    doc_id, uf, orgao_emissor, titulo, tipo, origem,
                    pagina_descoberta, url_original, url_canonica,
                    data_publicacao, edicao, obra_pai, relacao_obra,
                    formato, evidencia_uso, observacoes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    doc_id,
                    uf,
                    orgao_emissor or "desconhecido",
                    (titulo or "desconhecido")[:400],
                    tipo or "desconhecido",
                    origem or "desconhecido",
                    pagina_descoberta or "desconhecido",
                    url_original,
                    canon,
                    data_publicacao or "desconhecido",
                    edicao or "desconhecido",
                    obra_pai or "desconhecido",
                    relacao_obra or "desconhecido",
                    formato or "desconhecido",
                    evidencia_uso or "desconhecido",
                    observacoes[:500],
                ),
            )
            self._conn.commit()
        return doc_id

    def update_document(self, doc_id: str, **fields) -> None:
        if not fields:
            return
        with self._lock:
            assignments = ", ".join(f"{k} = ?" for k in fields)
            self._conn.execute(
                f"UPDATE documents SET {assignments} WHERE doc_id = ?",
                (*fields.values(), doc_id),
            )
            self._conn.commit()

    def get_documents(self, ufs: list[str] | None = None, download_states: list[str] | None = None) -> list[dict]:
        query = "SELECT * FROM documents WHERE 1=1"
        params: list = []
        if ufs:
            placeholders = ",".join("?" for _ in ufs)
            query += f" AND uf IN ({placeholders})"
            params.extend(ufs)
        if download_states:
            placeholders = ",".join("?" for _ in download_states)
            query += f" AND estado_download IN ({placeholders})"
            params.extend(download_states)
        query += " ORDER BY uf, doc_id"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]

    def get_document_by_sha(self, sha256: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM documents WHERE sha256 = ? AND estado_download IN ('baixado', 'existente') LIMIT 1",
                (sha256,),
            ).fetchone()
        return dict(row) if row else None
