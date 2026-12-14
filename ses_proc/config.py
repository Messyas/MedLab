"""Configurações, caminhos, padrões de filtragem e vocabulários clínicos do pipeline SES."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SES_RAW_ROOT = ROOT / "data" / "ses_estaduais"
SES_BRUTOS_DIR = SES_RAW_ROOT / "brutos"
OUT_ROOT = ROOT / "data" / "ses_processado"
PCDT_TOOLS = ROOT / "data" / "pcdt_tools"
OCR_TOOLS = ROOT / "data" / "ses_ocr_tools"
GPU_PYTHON = ROOT / ".venv-gpu" / "Scripts" / "python.exe"
CPU_PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"

# Bases existentes para medição de ganho líquido exclusivo desta base
PCDT_PROCESSED_CORPUS = ROOT / "data" / "pcdt_processado" / "corpus.jsonl"
PCDT_BPE_TOKENIZER = ROOT / "data" / "pcdt_processado" / "bpe_local" / "tokenizer.json"
RUNS_V3_PREVIA = ROOT / "data" / "runs_v3" / "medlab_g3_full_local_v3" / "resultado_local" / "previa" / "minhas_fontes"
EXISTING_PROSE_FILES = [
    RUNS_V3_PREVIA / "medlab_g3_pcdt.jsonl",
    RUNS_V3_PREVIA / "medlab_g3_conitec_bulas.jsonl",
]
EXISTING_FINETRANSLATIONS = RUNS_V3_PREVIA / "medlab_g3_finetranslations.jsonl"

MARKERS = [
    "<pad>",
    "<unk>",
    "<eos>",
    "[PESSOA]",
    "[CPF]",
    "[EMAIL]",
    "[TELEFONE]",
    "[REGISTRO]",
]

# Exclusão documental na Etapa 0 (ruído administrativo, filas nominais, diários oficiais, RAG/RDQA, não-saúde)
EXCLUDE_DOC_TITLE_RE = re.compile(
    r"(?i)(?:fila\s+de\s+espera|di[aá]rio\s+oficial|\bdoe[-/\s]pi\b|\bdoe\.to\.gov|\bdio[ef]\b|"
    r"contrato\s+(?:de\s+)?concess[aã]o|concess[aã]o\s+administrativa|habilita[cç][aã]o_consolidada|habilita[cç][aã]o\s+consolidada|"
    r"lista\s+de\s+(?:habilitados|inabilitados|aprovados|classificados|convocados)|"
    r"edital[-_\s]+(?:de[-_\s]+)?(?:venda|preg[aã]o|chamamento|concurso|processo[-_\s]+seletivo|\d+)|"
    r"\bpreg[aã]o\s+eletr[oô]nico\b|\blicita[cç][aã]o\b|ata\s+de\s+registro\s+de\s+pre[çc]os|"
    r"termo\s+aditivo|extrato\s+de\s+contrato|nota\s+de\s+empenho|ordens?\s+banc[aá]rias?|"
    r"repasse\s+programas|acompanhamento\s+dos\s+termos|presta[cç][aã]o\s+de\s+contas|balan[cç]o\s+patrimonial|"
    r"execu[cç][aã]o\s+f[ií]sica\s+e\s+finan|"
    r"\brag\b|\brdqa\b|relat[oó]rio\s+(?:anual|quadrimestral)\s+de\s+gest[aã]o|"
    r"relat[oó]rio\s+detalhado\s+do\s+(?:primeiro|segundo|terceiro|\d+[ºo°]?)\s+quadrimestre|"
    r"relat[oó]rio\s+de\s+gest[aã]o|plano\s+estadual\s+de\s+sa[uú]de|programa[cç][aã]o\s+anual\s+de\s+sa[uú]de|"
    r"plano\s+diretor\s+de\s+regionaliza[cç][aã]o|plano\s+regional\s+macro|"
    r"manual\s+administrativo|fiscaliza[cç][aã]o\s+de\s+contratos|concurso\s+p[uú]blico|"
    r"processo\s+seletivo|escala\s+de\s+plant[aã]o|montagem\s+capas\.cdr|"
    r"portaria\s+de\s+consolida[cç][aã]o\s+(?:gm/ms\s+)?n[ºo°.]*\s*[256]\b)"
)

EXCLUDE_DOC_HEADER_RE = re.compile(
    r"(?i)(?:ceasa\.goias\.gov\.br|centrais\s+de\s+abastecimento\s+de\s+goi[aá]s|\bagehab\b|"
    r"sisreg\s+iii\s*-\s*servidor\s+de\s+producao|ger[eê]ncia\s+de\s+regula[cç][aã]o\s+ambulatorial|"
    r"superintend[eê]ncia\s+de\s+planejamento,\s+or[cç]amento,\s+finan[cç]as\s+e\s+contabilidade|"
    r"contrato\s+de\s+verificacao\s+independente\s+ppp|"
    r"di[aá]rio\s+oficial\s+n[ºo°.]*\s*\d{3,})"
)

# Stopwords para filtro rápido de idioma PT vs EN
PT_STOPWORDS = frozenset({
    "de", "da", "do", "das", "dos", "e", "em", "na", "no", "nas", "nos", "para", "com",
    "por", "que", "como", "uma", "um", "os", "as", "ao", "aos", "pelo", "pela", "pelos",
    "pelas", "sobre", "entre", "após", "quando", "onde", "saúde", "paciente", "tratamento",
    "medicamento", "diagnóstico", "não", "ser", "são", "está", "deve", "devem", "caso",
    "casos", "doença", "protocolo", "clínico", "atenção", "unidade", "serviço", "estado",
})
EN_STOPWORDS = frozenset({
    "the", "and", "of", "to", "in", "for", "with", "that", "this", "from", "are", "was",
    "were", "which", "have", "has", "been", "not", "but", "their", "they", "more", "than",
    "between", "health", "patients", "treatment", "clinical", "disease", "public", "study",
    "world", "organization", "chapter", "table", "figure", "such", "other", "also", "into",
})

# Regex lineares (evitar backtracks O(N^2))
URL_INLINE_RE = re.compile(
    r"(?:https?\s*:\s*/\s*/|www\.|doi\s*:\s*10\.|10\.\d{4,9}/|"
    r"(?:[A-Za-z0-9-]+\.)+(?:gov\.br|org\.br|edu\.br|jus\.br|leg\.br|mp\.br|def\.br|saude\.gov\.br|org|com|edu|net)\b)"
    r"[^\s<>\"'\)\]]*",
    re.IGNORECASE,
)
MEDIA_LINK_RE = re.compile(
    r"\S*(?:@@display-file|http//|/midias/|\.pdf\b|/article/)\S*",
    re.IGNORECASE,
)
EMAIL_LINEAR_RE = re.compile(
    r"[A-Za-z0-9_%+-]+(?:\.[A-Za-z0-9_%+-]+)*@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+"
)
CPF_RE = re.compile(r"(?<!\d)\d{3}\.?\d{3}\.?\d{3}-\d{2}(?!\d)")
PHONE_RE = re.compile(
    r"(?:\(\d{2}\)\s*\d{4,5}[- ]\d{4}\b|\b0800[-.\s]?\d{3}[-.\s]?\d{4}\b)"
)
REGISTRO_RE = re.compile(
    r"\b(?:CRM|CNS|COREN|CRF|CRN|CRO|CREFITO|CRP|CRBM|CRESS|OAB|SIAPE|MATR[IÍ]CULA)[- /:]*(?:[A-Z]{2}[- /:]*)?\d{4,15}\b",
    re.IGNORECASE,
)
SEI_BLOCK_RE = re.compile(
    r"(?i)documento\s+assinado\s+eletronicamente(?:\s+por)?[^.\n]{0,260}"
    r"(?:c[oó]digo\s+(?:verificador|crc)[^.\n]{0,160})?"
)
SEI_RESIDUAL_RE = re.compile(
    r"(?i)(?:autenticidade\s+deste\s+documento\s+pode\s+ser\s+conferida[^.\n]{0,220}|"
    r"c[oó]digo\s+verificador\s*[:#]?\s*[A-Za-z0-9-]{4,}|"
    r"c[oó]digo\s+crc\s*[:#]?\s*[A-Za-z0-9-]{4,})"
)

# Epônimos e termos clínicos/farmacológicos que NÃO podem ser mascarados como [PESSOA]
MEDICAL_EPONYMS = frozenset({
    "chagas", "hansen", "parkinson", "alzheimer", "guillain", "barré", "barre",
    "crohn", "hodgkin", "kawasaki", "addison", "cushing", "graves", "sjogren", "sjögren",
    "stevens", "johnson", "weil", "zika", "chikungunya", "koch", "gram", "apgar",
    "glasgow", "borg", "child", "pugh", "meld", "wells", "curb", "killip", "nyha",
    "ranson", "balthazar", "lutz", "sabin", "salk", "bcg", "pasteur", "oswaldo", "cruz",
    "fleming", "hipócrates", "galeno", "rocha", "lima", "carlos", "chagas", "vital", "brazil",
    "barthel", "katz", "braden", "morse", "capurro", "ballard", "silverman", "turner",
    "down", "marfan", "wilson", "meniere", "ménière", "raynaud", "behcet", "behçet",
    "wernicke", "korsakoff", "huntington", "lou", "gehrig", "tourette", "rett", "asperger",
    "burkitt", "ewing", "wilms", "kaposi", "paget", "dupuytren", "bell", "brown", "sequard",
    "horner", "pancoast", "budd", "chiari", "barrett", "zollinger", "ellison", "mallory",
    "weiss", "peutz", "jeghers", "lynch", "gardner", "fournier", "hashimoto", "hashitoxicose",
    "fanconi", "alport", "goodpasture", "wegener", "churg", "strauss", "takayasu",
    "klinefelter", "edwards", "patau", "noonan", "prader", "willi", "angelman", "gaucher",
    "fabry", "pompe", "niemann", "pick", "tay", "sachs", "hunter", "hurler", "sanfilippo",
    "ebola", "marburg", "lassa", "henderson", "tanner", "kubler", "ross", "feingold",
})

CLINICAL_POSITIVE_RE = re.compile(
    r"(?i)\b(?:protocolo|pcdt|diretriz(?:es)?|manejo\s+cl[ií]nico|linha\s+de\s+cuidado|"
    r"assist[eê]ncia\s+farmac[eê]utica|ceaf|cbaf|cesaf|elenco\s+complementar|"
    r"nota\s+t[eé]cnica|nota\s+informativa|nota\s+orientativa|fluxograma|"
    r"diagn[oó]stico|tratamento|terap[eê]utic[ao]|posologia|contraindica[cç][aã]o|"
    r"rea[cç][aã]o\s+adversa|farmacovigil[aâ]ncia|antimicrobiano|antibi[oó]tico|antiviral|"
    r"dispensa[cç][aã]o|prescri[cç][aã]o|paciente|sintomas?|exames?|crit[eé]rios?\s+de\s+inclus[aã]o|"
    r"hiv|aids|prep|pep|hepatite|tuberculose|hansen[ií]ase|dengue|chikungunya|zika|"
    r"s[ií]filis|arbovirose|leishmaniose|mal[aá]ria|chagas|meningite|sepse|influenza|covid|"
    r"imuniza[cç][aã]o|vacina[cç][aã]o|raiva|diabetes|hipertens[aã]o|asma|dpoc|epilepsia|"
    r"esclerose|artrite|oncolog|neoplasia|insufici[eê]ncia|doen[cç]a\s+renal)\b"
)

CLINICAL_TYPES = frozenset({
    "protocolo_clinico",
    "diretriz",
    "nota_tecnica",
    "manual",
    "guia_af",
    "ceaf",
    "elenco_complementar",
    "livro",
    "coletanea",
    "volume",
    "capitulo",
    "suplemento",
    "errata",
})

NEWS_OR_PROMO_RE = re.compile(
    r"(?i)\b(?:confira\s+as?\s+fotos?|clique\s+no\s+link\s+abaixo|saiba\s+mais\s+em|"
    r"inscri[cç][oõ]es\s+abertas|webin[aá]rio|live\s+transmitida|cerim[oô]nia\s+de\s+abertura|"
    r"acompanhe\s+a\s+transmiss[aã]o|galerias?\s+de\s+fotos?)\b"
)

CHART_OR_MAP_KEYWORD_RE = re.compile(
    r"(?i)\b(?:gr[aá]fico|mapa\s+de|escala\s+1:\d|legenda\b|eixo\s+[xy]|s[eé]rie\s+hist[oó]rica|fonte:\s*sinan|sinan\s*/\s*ses)\b"
)

MUN_VALUE_LINE_RE = re.compile(
    r"(?i)^[A-ZÀ-Þ][A-ZÀ-Þ\s'-]{2,32}\s+(?:r\$\s*)?\d[\d.,]*\s*(?:%|\d)?$"
)

