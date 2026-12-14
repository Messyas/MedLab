"""Persistência de estado em SQLite (WAL) para retomada determinística."""

import json
import sqlite3
from pathlib import Path
from typing import Any

from nlm.config import DB_PATH, ensure_dirs, utc_now_iso

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA busy_timeout = 30000;

CREATE TABLE IF NOT EXISTS catalogos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    baixado_utc TEXT NOT NULL,
    url TEXT NOT NULL,
    arquivo_local TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    total_linhas INTEGER NOT NULL,
    linhas_encoding_fallback INTEGER NOT NULL DEFAULT 0,
    encoding_detalhes_json TEXT NOT NULL DEFAULT '{}',
    cruzamento_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS publicacoes (
    nbk TEXT NOT NULL,
    last_updated TEXT NOT NULL,
    file_rel TEXT NOT NULL,
    url TEXT NOT NULL,
    titulo TEXT NOT NULL,
    editora TEXT NOT NULL,
    ano TEXT NOT NULL,
    lote TEXT NOT NULL,
    is_piloto INTEGER NOT NULL DEFAULT 0,
    versao_corrente INTEGER NOT NULL DEFAULT 1,

    estado_transferencia TEXT NOT NULL DEFAULT 'pendente',
    estado_extracao TEXT NOT NULL DEFAULT 'pendente',
    estado_licenca TEXT NOT NULL DEFAULT 'pendente',
    estado_selecao TEXT NOT NULL DEFAULT 'pendente',
    estado_dedup TEXT NOT NULL DEFAULT 'pendente',

    sha256_tar TEXT DEFAULT '',
    bytes_tar INTEGER DEFAULT 0,
    duracao_s REAL DEFAULT 0.0,
    n_xml INTEGER DEFAULT 0,
    n_capitulos INTEGER DEFAULT 0,
    n_secoes INTEGER DEFAULT 0,
    n_secoes_validas INTEGER DEFAULT 0,
    n_secoes_revisao INTEGER DEFAULT 0,
    n_secoes_descartadas INTEGER DEFAULT 0,
    n_palavras INTEGER DEFAULT 0,
    tokens_brutos INTEGER DEFAULT 0,
    tokens_limpos INTEGER DEFAULT 0,
    tokens_liquidos INTEGER DEFAULT 0,
    tokens_cl100k_brutos INTEGER DEFAULT 0,
    tokens_cl100k_liquidos INTEGER DEFAULT 0,

    idioma TEXT DEFAULT 'desconhecido',
    idioma_origem TEXT DEFAULT 'desconhecido',
    tipo_publicacao TEXT DEFAULT 'desconhecido',
    especialidade TEXT DEFAULT 'indefinido',
    temas_json TEXT DEFAULT '[]',
    motivo_selecao TEXT DEFAULT '',

    licenca_categoria TEXT DEFAULT 'Licença desconhecida',
    licenca_evidencia TEXT DEFAULT '',
    licenca_url TEXT DEFAULT '',
    elegivel_traducao INTEGER DEFAULT 0,
    licenca_conflito INTEGER DEFAULT 0,

    doi TEXT DEFAULT '',
    pmid TEXT DEFAULT '',
    pmcid TEXT DEFAULT '',
    isbn TEXT DEFAULT '',

    fragmento_path TEXT DEFAULT '',
    erro TEXT DEFAULT '',
    tentativas INTEGER DEFAULT 0,
    atualizado_utc TEXT NOT NULL,
    PRIMARY KEY (nbk, last_updated)
);

CREATE INDEX IF NOT EXISTS idx_pub_lote_corr ON publicacoes (lote, versao_corrente);
CREATE INDEX IF NOT EXISTS idx_pub_piloto ON publicacoes (is_piloto, versao_corrente);
CREATE INDEX IF NOT EXISTS idx_pub_estados ON publicacoes (estado_transferencia, estado_extracao, estado_selecao);

CREATE TABLE IF NOT EXISTS execucoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    versao_programa TEXT NOT NULL,
    etapa TEXT NOT NULL,
    parametros_json TEXT NOT NULL,
    inicio_utc TEXT NOT NULL,
    fim_utc TEXT DEFAULT '',
    duracao_s REAL DEFAULT 0.0,
    bytes_transferidos INTEGER DEFAULT 0,
    status TEXT NOT NULL,
    nota TEXT DEFAULT ''
);
"""


def get_conn(db_path: Path = DB_PATH) -> sqlite3.Connection:
    """Abre conexão SQLite com WAL e Row factory."""
    ensure_dirs()
    conn = sqlite3.connect(str(db_path), timeout=60.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def init_db(db_path: Path = DB_PATH) -> None:
    """Inicializa esquema do banco de estado."""
    with get_conn(db_path) as conn:
        conn.executescript(SCHEMA_SQL)


def register_catalog(
    conn: sqlite3.Connection,
    *,
    baixado_utc: str,
    url: str,
    arquivo_local: str,
    sha256: str,
    total_linhas: int,
    linhas_fallback: int,
    encoding_detalhes: dict[str, Any],
    cruzamento: dict[str, Any],
) -> int:
    """Registra execução de catálogo caso esse SHA-256 e arquivo ainda não existam."""
    cur = conn.execute(
        "SELECT id FROM catalogos WHERE sha256 = ? AND arquivo_local = ?",
        (sha256, arquivo_local),
    ).fetchone()
    if cur:
        conn.execute(
            "UPDATE catalogos SET cruzamento_json = ? WHERE id = ?",
            (json.dumps(cruzamento, ensure_ascii=False), cur["id"]),
        )
        return int(cur["id"])
    res = conn.execute(
        """
        INSERT INTO catalogos (
            baixado_utc, url, arquivo_local, sha256, total_linhas,
            linhas_encoding_fallback, encoding_detalhes_json, cruzamento_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            baixado_utc,
            url,
            arquivo_local,
            sha256,
            total_linhas,
            linhas_fallback,
            json.dumps(encoding_detalhes, ensure_ascii=False),
            json.dumps(cruzamento, ensure_ascii=False),
        ),
    )
    return int(res.lastrowid)


def upsert_catalog_rows(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> dict[str, int]:
    """Insere ou atualiza publicações mantendo progresso anterior quando a versão (nbk, last_updated) não mudou."""
    now = utc_now_iso()
    corr_keys = {(r["nbk"], r["last_updated"]) for r in rows}
    inserted = 0
    preserved = 0

    existing = {
        (row["nbk"], row["last_updated"]): row
        for row in conn.execute("SELECT nbk, last_updated, versao_corrente FROM publicacoes")
    }

    # Marca versões antigas do mesmo NBK como não correntes quando houver nova data last_updated
    for (nbk, lu), _ in existing.items():
        if (nbk, lu) not in corr_keys:
            conn.execute(
                "UPDATE publicacoes SET versao_corrente = 0 WHERE nbk = ? AND last_updated = ?",
                (nbk, lu),
            )

    for r in rows:
        key = (r["nbk"], r["last_updated"])
        if key in existing:
            conn.execute(
                """
                UPDATE publicacoes
                SET file_rel = ?, url = ?, titulo = ?, editora = ?, ano = ?, lote = ?, versao_corrente = 1
                WHERE nbk = ? AND last_updated = ?
                """,
                (r["file_rel"], r["url"], r["titulo"], r["editora"], r["ano"], r["lote"], r["nbk"], r["last_updated"]),
            )
            preserved += 1
        else:
            conn.execute(
                """
                INSERT INTO publicacoes (
                    nbk, last_updated, file_rel, url, titulo, editora, ano, lote,
                    is_piloto, versao_corrente, estado_selecao, especialidade, temas_json,
                    tipo_publicacao, motivo_selecao, atualizado_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?)
                """,
                (
                    r["nbk"],
                    r["last_updated"],
                    r["file_rel"],
                    r["url"],
                    r["titulo"],
                    r["editora"],
                    r["ano"],
                    r["lote"],
                    int(r.get("is_piloto", 0)),
                    r.get("estado_selecao", "pendente"),
                    r.get("especialidade", "indefinido"),
                    json.dumps(r.get("temas", []), ensure_ascii=False),
                    r.get("tipo_publicacao", "desconhecido"),
                    r.get("motivo_selecao", ""),
                    now,
                ),
            )
            inserted += 1

    conn.commit()
    return {"inseridas": inserted, "preservadas": preserved}


def update_pub(conn: sqlite3.Connection, nbk: str, last_updated: str, **fields: Any) -> None:
    """Atualiza campos específicos de uma publicação."""
    if not fields:
        return
    fields["atualizado_utc"] = utc_now_iso()
    cols = ", ".join(f"{k} = ?" for k in fields)
    vals = list(fields.values()) + [nbk, last_updated]
    conn.execute(f"UPDATE publicacoes SET {cols} WHERE nbk = ? AND last_updated = ?", vals)


def start_run(conn: sqlite3.Connection, versao: str, etapa: str, params: dict[str, Any]) -> int:
    """Registra início de execução."""
    cur = conn.execute(
        """
        INSERT INTO execucoes (versao_programa, etapa, parametros_json, inicio_utc, status)
        VALUES (?, ?, ?, ?, 'em_execucao')
        """,
        (versao, etapa, json.dumps(params, ensure_ascii=False), utc_now_iso()),
    )
    conn.commit()
    return int(cur.lastrowid)


def finish_run(
    conn: sqlite3.Connection,
    run_id: int,
    *,
    status: str,
    duracao_s: float,
    bytes_transferidos: int = 0,
    nota: str = "",
) -> None:
    """Finaliza registro de execução."""
    conn.execute(
        """
        UPDATE execucoes
        SET fim_utc = ?, duracao_s = ?, bytes_transferidos = ?, status = ?, nota = ?
        WHERE id = ?
        """,
        (utc_now_iso(), duracao_s, bytes_transferidos, status, nota, run_id),
    )
    conn.commit()

