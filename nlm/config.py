"""Constantes e caminhos do pipeline NLM Bookshelf."""

from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DATA_DIR = ROOT / "data" / "nlm"
CATALOG_DIR = DATA_DIR / "catalogos"
FRAGMENTS_DIR = DATA_DIR / "fragmentos"
TMP_DIR = DATA_DIR / "tmp"

DB_PATH = DATA_DIR / "estado.sqlite"
DEDUP_DB_PATH = DATA_DIR / "dedup_index.sqlite"

INFECTO_CSV = ROOT / "data" / "fontes_infectologia_nlm.csv"
SES_TOKENIZER = ROOT / "data" / "ses_processado" / "bpe_local" / "tokenizer.json"
PCDT_CORPUS = ROOT / "data" / "pcdt_processado" / "corpus.jsonl"
SES_CORPUS = ROOT / "data" / "ses_processado" / "corpus.jsonl"

MANIFEST_CSV = DATA_DIR / "manifesto.csv"
CORPUS_CANDIDATO = DATA_DIR / "corpus_candidato.jsonl.gz"
REVISAO_JSONL = DATA_DIR / "revisao.jsonl.gz"
DUPLICATAS_JSONL = DATA_DIR / "duplicatas.jsonl.gz"
RESUMO_JSON = DATA_DIR / "resumo.json"
RELATORIO_HTML = DATA_DIR / "relatorio_nlm.html"
AMOSTRA_INCONC_JSON = DATA_DIR / "amostra_inconclusivos_30.json"

LITARCH_BASE_URL = "https://ftp.ncbi.nlm.nih.gov/pub/litarch/"
CATALOG_URL = "https://ftp.ncbi.nlm.nih.gov/pub/litarch/file_list.csv"
BOOKSHELF_BASE_URL = "https://www.ncbi.nlm.nih.gov/books/"

DEFAULT_WORKERS = 2
DEFAULT_RESERVE_GIB = 5.0
MAX_RETRIES = 3
REQUEST_TIMEOUT = 60
PILOT_SEED = 42
PILOT_SIZE = 20
PILOT_MANDATORY_IDS = ("NBK625862", "NBK626005", "NBK626168")

EOS_TOKEN = "<eos>"
EOS_ID = 2


def ensure_dirs() -> None:
    """Garante a existência dos diretórios locais em data/nlm/."""
    for d in (DATA_DIR, CATALOG_DIR, FRAGMENTS_DIR, TMP_DIR):
        d.mkdir(parents=True, exist_ok=True)


def utc_now_iso() -> str:
    """Retorna timestamp UTC ISO-8601."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

