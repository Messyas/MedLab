"""Configuração das 27 Secretarias Estaduais de Saúde e regras de escopo."""

from pathlib import Path

DATA_ROOT = Path("data/ses_estaduais")
RAW_DIR = DATA_ROOT / "brutos"
DB_PATH = DATA_ROOT / "estado.sqlite"

FEDERAL_RAW_DIR = Path("data/pcdt_geral")
FEDERAL_INV_PATH = FEDERAL_RAW_DIR / "inventario.csv"
FEDERAL_CORPUS_PATH = Path("data/pcdt_processado/corpus.jsonl")
LOCAL_RUN_UNITS_DIR = Path("data/runs_v3/medlab_g3_full_local_v3/units")
MESSYAS_HF_DATASET = "medlab-i2a2/infectolm-grupo3-corpus-messyas"

PILOT_UFS = ["SP", "RS", "MG", "PR", "DF"]

# Domínios iniciais exatos solicitados, com variantes oficiais conhecidas (www/subcaminhos).
UF_PORTALS = {
    "AC": {
        "nome": "Acre",
        "orgao": "SESACRE - Secretaria de Estado de Saúde do Acre",
        "urls": ["https://saude.ac.gov.br"],
        "allowed_hosts": ["saude.ac.gov.br", "ac.gov.br"],
    },
    "AL": {
        "nome": "Alagoas",
        "orgao": "SESAU/AL - Secretaria de Estado da Saúde de Alagoas",
        "urls": ["https://saude.al.gov.br", "https://www.saude.al.gov.br", "http://cidadao.saude.al.gov.br"],
        "allowed_hosts": ["saude.al.gov.br", "alagoas.al.gov.br", "al.gov.br"],
    },
    "AP": {
        "nome": "Amapá",
        "orgao": "SESA/AP - Secretaria de Estado da Saúde do Amapá",
        "urls": ["https://saude.portal.ap.gov.br", "https://saude.ap.gov.br", "https://portal.ap.gov.br"],
        "allowed_hosts": ["saude.portal.ap.gov.br", "saude.ap.gov.br", "ap.gov.br", "amapa.gov.br"],
    },
    "AM": {
        "nome": "Amazonas",
        "orgao": "SES-AM - Secretaria de Estado de Saúde do Amazonas",
        "urls": ["https://saude.am.gov.br", "https://www.saude.am.gov.br"],
        "allowed_hosts": ["saude.am.gov.br", "am.gov.br"],
    },
    "BA": {
        "nome": "Bahia",
        "orgao": "SESAB - Secretaria da Saúde do Estado da Bahia",
        "urls": ["https://saude.ba.gov.br", "https://www.ba.gov.br/saude/"],
        "allowed_hosts": ["saude.ba.gov.br", "ba.gov.br"],
    },
    "CE": {
        "nome": "Ceará",
        "orgao": "SESA/CE - Secretaria da Saúde do Estado do Ceará",
        "urls": ["https://www.saude.ce.gov.br", "https://saude.ce.gov.br", "https://www.ce.gov.br/saude/"],
        "allowed_hosts": ["saude.ce.gov.br", "ce.gov.br"],
    },
    "DF": {
        "nome": "Distrito Federal",
        "orgao": "SES-DF - Secretaria de Estado de Saúde do Distrito Federal",
        "urls": ["https://www.saude.df.gov.br", "https://saude.df.gov.br"],
        "allowed_hosts": ["saude.df.gov.br", "df.gov.br"],
    },
    "ES": {
        "nome": "Espírito Santo",
        "orgao": "SESA/ES - Secretaria de Estado da Saúde do Espírito Santo",
        "urls": ["https://saude.es.gov.br"],
        "allowed_hosts": ["saude.es.gov.br", "es.gov.br"],
    },
    "GO": {
        "nome": "Goiás",
        "orgao": "SES-GO - Secretaria de Estado da Saúde de Goiás",
        "urls": ["https://saude.go.gov.br", "https://goias.gov.br/saude/"],
        "allowed_hosts": ["saude.go.gov.br", "goias.gov.br", "go.gov.br"],
    },
    "MA": {
        "nome": "Maranhão",
        "orgao": "SES-MA - Secretaria de Estado da Saúde do Maranhão",
        "urls": ["https://www.saude.ma.gov.br", "https://saude.ma.gov.br"],
        "allowed_hosts": ["saude.ma.gov.br", "ma.gov.br"],
    },
    "MT": {
        "nome": "Mato Grosso",
        "orgao": "SES-MT - Secretaria de Estado de Saúde de Mato Grosso",
        "urls": ["https://www.saude.mt.gov.br", "https://saude.mt.gov.br"],
        "allowed_hosts": ["saude.mt.gov.br", "mt.gov.br"],
    },
    "MS": {
        "nome": "Mato Grosso do Sul",
        "orgao": "SES-MS - Secretaria de Estado de Saúde de Mato Grosso do Sul",
        "urls": ["https://www.saude.ms.gov.br", "https://saude.ms.gov.br"],
        "allowed_hosts": ["saude.ms.gov.br", "ms.gov.br"],
    },
    "MG": {
        "nome": "Minas Gerais",
        "orgao": "SES-MG - Secretaria de Estado de Saúde de Minas Gerais",
        "urls": ["https://www.saude.mg.gov.br", "https://saude.mg.gov.br"],
        "allowed_hosts": ["saude.mg.gov.br", "mg.gov.br"],
    },
    "PA": {
        "nome": "Pará",
        "orgao": "SESPA - Secretaria de Estado de Saúde Pública do Pará",
        "urls": ["https://www.saude.pa.gov.br", "https://saude.pa.gov.br"],
        "allowed_hosts": ["saude.pa.gov.br", "pa.gov.br"],
    },
    "PB": {
        "nome": "Paraíba",
        "orgao": "SES-PB - Secretaria de Estado da Saúde da Paraíba",
        "urls": [
            "https://paraiba.pb.gov.br/diretas/saude",
            "https://saude.pb.gov.br",
            "https://lacen.pb.gov.br",
            "https://agevisa.pb.gov.br",
            "https://esp.pb.gov.br",
        ],
        "allowed_hosts": ["paraiba.pb.gov.br", "saude.pb.gov.br", "lacen.pb.gov.br", "agevisa.pb.gov.br", "esp.pb.gov.br", "pb.gov.br"],
    },
    "PR": {
        "nome": "Paraná",
        "orgao": "SESA/PR - Secretaria de Estado da Saúde do Paraná",
        "urls": ["https://www.saude.pr.gov.br", "https://saude.pr.gov.br"],
        "allowed_hosts": ["saude.pr.gov.br", "documentador.pr.gov.br", "pr.gov.br"],
    },
    "PE": {
        "nome": "Pernambuco",
        "orgao": "SES-PE - Secretaria Estadual de Saúde de Pernambuco",
        "urls": ["https://portal.saude.pe.gov.br", "https://www.saude.pe.gov.br"],
        "allowed_hosts": ["saude.pe.gov.br", "pe.gov.br"],
    },
    "PI": {
        "nome": "Piauí",
        "orgao": "SESAPI - Secretaria de Estado da Saúde do Piauí",
        "urls": [
            "https://portal.pi.gov.br/sesapi/",
            "https://saude.pi.gov.br",
            "https://sites.google.com/view/farmaciaespecializada/inicio",
        ],
        "allowed_hosts": ["saude.pi.gov.br", "portal.pi.gov.br", "pi.gov.br"],
    },
    "RJ": {
        "nome": "Rio de Janeiro",
        "orgao": "SES-RJ - Secretaria de Estado de Saúde do Rio de Janeiro",
        "urls": ["https://www.rj.gov.br/saude/", "https://www.saude.rj.gov.br", "https://saude.rj.gov.br"],
        "allowed_hosts": ["rj.gov.br", "saude.rj.gov.br"],
    },
    "RN": {
        "nome": "Rio Grande do Norte",
        "orgao": "SESAP/RN - Secretaria de Estado da Saúde Pública do Rio Grande do Norte",
        "urls": ["https://www.saude.rn.gov.br", "https://saude.rn.gov.br"],
        "allowed_hosts": ["saude.rn.gov.br", "rn.gov.br"],
    },
    "RS": {
        "nome": "Rio Grande do Sul",
        "orgao": "SES-RS - Secretaria da Saúde do Rio Grande do Sul",
        "urls": ["https://saude.rs.gov.br"],
        "allowed_hosts": ["saude.rs.gov.br", "rs.gov.br"],
    },
    "RO": {
        "nome": "Rondônia",
        "orgao": "SESAU/RO - Secretaria de Estado da Saúde de Rondônia",
        "urls": ["https://rondonia.ro.gov.br/sesau"],
        "allowed_hosts": ["rondonia.ro.gov.br", "saude.ro.gov.br", "ro.gov.br"],
    },
    "RR": {
        "nome": "Roraima",
        "orgao": "SESAU/RR - Secretaria de Estado da Saúde de Roraima",
        "urls": ["https://saude.rr.gov.br"],
        "allowed_hosts": ["saude.rr.gov.br", "rr.gov.br"],
    },
    "SC": {
        "nome": "Santa Catarina",
        "orgao": "SES-SC - Secretaria de Estado da Saúde de Santa Catarina",
        "urls": ["https://www.saude.sc.gov.br", "https://saude.sc.gov.br"],
        "allowed_hosts": ["saude.sc.gov.br", "sc.gov.br"],
    },
    "SP": {
        "nome": "São Paulo",
        "orgao": "SES-SP - Secretaria de Estado da Saúde de São Paulo",
        "urls": ["https://www.saude.sp.gov.br", "https://saude.sp.gov.br"],
        "allowed_hosts": ["saude.sp.gov.br", "sp.gov.br"],
    },
    "SE": {
        "nome": "Sergipe",
        "orgao": "SES-SE - Secretaria de Estado da Saúde de Sergipe",
        "urls": ["https://www.saude.se.gov.br", "https://saude.se.gov.br"],
        "allowed_hosts": ["saude.se.gov.br", "se.gov.br"],
    },
    "TO": {
        "nome": "Tocantins",
        "orgao": "SES-TO - Secretaria de Estado da Saúde do Tocantins",
        "urls": ["https://www.to.gov.br/saude", "https://to.gov.br/saude", "https://saude.to.gov.br"],
        "allowed_hosts": ["to.gov.br", "saude.to.gov.br"],
    },
}

SEARCH_TERMS = [
    "protocolo",
    "diretriz",
    "manual",
    "livro",
    "coletânea",
    "volume",
    "capítulo",
    "infectologia",
    "CEAF",
    "assistência farmacêutica",
    "nota técnica",
    "elenco complementar",
    "medicamentos especiais",
]

NAV_KEYWORDS = (
    "protocolo",
    "diretriz",
    "manual",
    "manuais",
    "livro",
    "coletanea",
    "volume",
    "capitulo",
    "suplemento",
    "errata",
    "nota-tecnica",
    "notas-tecnicas",
    "nota_tecnica",
    "notas_tecnicas",
    "informe-tecnico",
    "boletim",
    "assistencia-farmaceutica",
    "assistenciafarmaceutica",
    "farmacia",
    "medicamento",
    "ceaf",
    "cbaf",
    "cesaf",
    "alto-custo",
    "especiais",
    "elenco",
    "resme",
    "reme",
    "remume",
    "rename",
    "relacao-de-medicamentos",
    "vigilancia",
    "epidemiolog",
    "infectolog",
    "doenca",
    "agravo",
    "hiv",
    "aids",
    "hepatite",
    "tuberculose",
    "hanseniase",
    "dengue",
    "arbovirose",
    "sifilis",
    "covid",
    "influenza",
    "leishmaniose",
    "malaria",
    "chagas",
    "meningite",
    "sepse",
    "antimicrobiano",
    "imuniz",
    "vacina",
    "publicac",
    "biblioteca",
    "acervo",
    "repositorio",
    "pcdt",
    "cft",
    "comissao-de-farmacologia",
    "guia",
    "fluxo",
    "cuidado-farmaceutico",
    "linha-de-cuidado",
    "atencao-especializada",
    "atencao-primaria",
    "saude-mental",
    "oncolog",
    "materno",
    "gestante",
    "crianca",
    "diabetes",
    "hipertensao",
    "asma",
    "dpoc",
    "renal",
    "raras",
)

# Padrões de exclusão clara de navegação não relevante (licitação, RH, diário oficial genérico, login).
EXCLUDE_URL_PATTERNS = (
    "/wp-login",
    "/wp-admin",
    "/login",
    "/entrar",
    "forgot_password",
    "mailto:",
    "javascript:",
    "tel:",
    "whatsapp.com",
    "facebook.com/sharer",
    "twitter.com/intent",
    "instagram.com",
    "youtube.com",
    "youtu.be",
    "linkedin.com",
    "/licitacao",
    "/licitacoes",
    "/pregao",
    "/concurso",
    "/selecao-publica",
    "/processo-seletivo",
    "/edital-de-convocacao",
    "/contracheque",
    "/transparencia/despesas",
    "/transparencia/folha",
    "/diario-oficial",
    "/ouvidoria",
    "/fale-conosco",
    "/agenda-",
    "/galeria-de-fotos",
    "/videos",
    "/banco-de-imagens",
    "p_p_id=com_liferay_login",
    "sei.mg.gov.br/sei/modulos/pesquisa",
)

# Extensões aceitas como documentos diretos
DOC_EXTENSIONS = (".pdf", ".docx", ".doc", ".odt", ".epub", ".rtf", ".txt", ".zip", ".xlsx", ".xls")

# Domínios externos públicos aceitos SOMENTE quando ligados a partir de página oficial da UF
ALLOWED_EXTERNAL_DOC_HOSTS = (
    "drive.google.com",
    "docs.google.com",
    "onedrive.live.com",
    "1drv.ms",
    "bvsms.saude.gov.br",
    "bvs.saude.gov.br",
    "www.gov.br",
    "gov.br",
    "antigo.saude.gov.br",
    "portalarquivos2.saude.gov.br",
    "portalarquivos.saude.gov.br",
    "saude.gov.br",
    "conitec.gov.br",
    "fiocruz.br",
    "telessaude",
    "arca.fiocruz.br",
    "unasus.gov.br",
    "repositorio.",
)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36 MedLab-SES-Collector/1.0"
)

