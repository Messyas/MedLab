"""Classificação de escopo, tipo, origem estadual/federal e metadados."""

import re
import unicodedata
from urllib.parse import urlparse

from ses.config import UF_PORTALS

CLINICAL_TITLE_RE = re.compile(
    r"(?i)\b(?:protocolo|pcdt|diretriz(?:es)?|manual|manuais|livro|colet[aâ]nea|"
    r"volume|cap[ií]tulo|suplemento|errata|nota\s+t[eé]cnica|nota\s+informativa|"
    r"informe\s+t[eé]cnico|boletim\s+epidemiol[oó]gico|guia|fluxograma|"
    r"assist[eê]ncia\s+farmac[eê]utica|ceaf|cbaf|cesaf|elenco\s+complementar|"
    r"medicamentos?\s+especiais|alto\s+custo|resme|reme|remume|rename|"
    r"rela[çc][aã]o\s+(?:estadual|nacional|de\s+medicamentos)|"
    r"delibera[çc][aã]o\s+cib|resolu[çc][aã]o\s+(?:ss|ses|cib)|"
    r"linha\s+de\s+cuidado|manejo\s+cl[ií]nico|infectologia|"
    r"hiv|aids|prep|pep|hepatite|tuberculose|hansen[ií]ase|dengue|chikungunya|zika|"
    r"s[ií]filis|ist\b|arbovirose|leishmaniose|mal[aá]ria|chagas|meningite|sepse|"
    r"covid|influenza|mpox|raiva|escorpion|of[ií]dic|imuniza[çc][aã]o|vacina[çc][aã]o|"
    r"antimicrobiano|cuidado\s+farmac[eê]utico|dispensa[çc][aã]o|prescri[çc][aã]o|"
    r"formul[aá]rio\s+terap[eê]utico|lme\b|termo\s+de\s+esclarecimento|"
    r"oncolog|diabetes|asma|dpoc|epilepsia|esclerose|artrite|alzheimer|doen[çc]as?\s+raras?)\b"
)

NOISE_TITLE_RE = re.compile(
    r"(?i)(?:preg[aã]o\s+eletr[oô]nico|licita[çc][aã]o|tomada\s+de\s+pre[çc]os|"
    r"concorr[eê]ncia\s+p[uú]blica|ata\s+de\s+registro\s+de\s+pre[çc]os|"
    r"extrato\s+de\s+contrato|termo\s+aditivo|chamamento\s+p[uú]blico|"
    r"processo\s+seletivo|concurso\s+p[uú]blico|gabarito|homologa[çc][aã]o\s+de\s+resultado|"
    r"lista\s+de\s+classifica[çc][aã]o|nomea[çc][aã]o|exonera[çc][aã]o|f[eé]rias|"
    r"di[aá]ria\s+de\s+viagem|presta[çc][aã]o\s+de\s+contas|balan[çc]o\s+patrimonial|"
    r"relat[oó]rio\s+de\s+gest[aã]o\s+fiscal|demonstrativo\s+cont[aá]bil|"
    r"plano\s+de\s+contrata[çc][oõ]es|a[çc][oõ]es\s+de\s+limpeza|aquisi[çc][aã]o\s+de\s+ve[ií]culos|"
    r"reforma\s+predial|carta\s+de\s+servi[çc]os|manual\s+de\s+visitantes|"
    r"transpar[eê]ncia[\s_-]+passiva|como[\s_-]+pedir[\s_-]+uma[\s_-]+informa[çc][aã]o|"
    r"sele[çc][aã]o\s+de\s+propostas|modelo\s+de\s+plano\s+de\s+trabalho|carta\s+de\s+ci[eê]ncia|"
    r"certid[aã]o\s+de\s+n[aã]o\s+atendimento|"
    r"controle\s+social|ata\s+da\s+reuni[aã]o\s+ordin[aá]ria|convoca[çc][aã]o\s+para\s+posse|"
    r"card[aá]pio|escala\s+de\s+plant[aã]o|protocolo\s+de\s+inten[çc][oõ]es|"
    r"remessa\s+de\s+distribui[çc][aã]o|distribuicao_da_\d+|"
    r"s[ií]ntese\s+(?:di[aá]ria\s+de\s+[oó]bitos|dos\s+[oó]bitos\s+ocorridos)|"
    r"casos\s+por\s+munic[ií]pio|casos\s+e\s+[oó]bitos|sem\s+[oó]bitos|"
    r"acompanhamento\s+(?:dos\s+termos|de\s+contratos)|"
    r"boletim\s+de\s+vacina[çc][aã]o\s+contra|ubs\s+modelo)"
)

REPETITIVE_SITREP_URL_RE = re.compile(
    r"(?i)(?:coronavirus[^/]*situacao[_-]*epidemiologica|"
    r"/(?:covid|dengue|srag|boletim[-_]?diario|boletimdengue|informedengue|anexo_informedengue|"
    r"informeinflu|corona|informe_epidemiologico|informe_virus_respiratorios|informe[-_]epidemiol[oó]gico[-_]covid|"
    r"informe[-_]covid|boletim[-_]covid)[_-]*\d|"
    r"distribuicao[_-]da[_-]\d|anexo_informe_zika|dengue[_-]?informe[_-]?t|"
    r"regi[aã]o[_-](?:metropolitana|norte|sul|central)[_-]-[_-]se(?:mana)?|"
    r"acompanhamento[_-](?:dos[_-]termos|de[_-]contratos))"
)

REPETITIVE_SITREP_TITLE_RE = re.compile(
    r"(?i)^(?:informe\s+completo|geral|anexo|boletim\s*(?:n[ºo°.]*\s*)?\d+(?:\s*[-–]?\s*anexo)?|"
    r"informe\s*(?:n[ºo°.]*\s*)?\d+|informativo\s*(?:n[ºo°.]*\s*)?\d+|"
    r"clique\s+aqui\s*\.?|acesse\s*\.?)$"
)

FORM_RE = re.compile(
    r"(?i)\b(?:lme\b|laudo\s+(?:para\s+|de\s+)?solicita[çc][aã]o|termo\s+de\s+esclarecimento|"
    r"termo\s+de\s+consentimento|termo\s+de\s+responsabilidade|formul[aá]rio\s+de\s+(?:solicita[çc][aã]o|cadastro|renova[çc][aã]o|notifica[çc][aã]o|encaminhamento)|"
    r"ficha\s+de\s+(?:solicita[çc][aã]o|avalia[çc][aã]o|notifica[çc][aã]o|cadastro|acompanhamento)|"
    r"checklist\s+de\s+documentos|rela[çc][aã]o\s+de\s+documentos\s+para\s+abertura|"
    r"documentos\s+necess[aá]rios\s+para|recibo\s+de\s+dispensa[çc][aã]o|procura[çc][aã]o|declara[çc][aã]o\s+de\s+resid[eê]ncia)\b"
)

PATIENT_PRIVATE_RE = re.compile(
    r"(?i)(?:prontu[aá]rio\s+(?:m[eé]dico|eletr[oô]nico|do\s+paciente)\s*(?:n[ºo°.:]+\s*\d|:)|"
    r"laudo\s+individual\s+de\s+exame|"
    r"resultado\s+de\s+exame\s+do\s+paciente|"
    r"atestado\s+m[eé]dico\s+emitido\s+para|"
    r"cpf\s*:\s*\d{3}\.\d{3}\.\d{3}-\d{2})"
)


def strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(c))


def is_candidate_relevant(titulo: str, url: str, context_text: str = "") -> tuple[bool, str]:
    """Avalia se um link/documento descoberto merece download para o escopo."""
    combo = f"{titulo} {url} {context_text}".strip()
    if NOISE_TITLE_RE.search(combo) and not CLINICAL_TITLE_RE.search(titulo + " " + url):
        return False, "ruido_administrativo"
    if PATIENT_PRIVATE_RE.search(combo):
        return False, "possivel_dado_paciente"
    if CLINICAL_TITLE_RE.search(combo):
        return True, "palavra_chave_clinica"
    # Aceita PDF/DOCX encontrados dentro de páginas já filtradas por tema clínico/AF,
    # exceto se parecer claramente administrativo/licitação/evento.
    low_u = url.lower()
    if any(k in low_u for k in ("/protocolo", "/assistencia", "/medicamento", "/ceaf", "/vigilancia", "/publicac", "/manual", "/nota", "/diretriz")):
        if not NOISE_TITLE_RE.search(combo):
            return True, "caminho_clinico"
    return False, "fora_de_escopo"


def classify_type(titulo: str, url: str, text_head: str = "", formato: str = "") -> str:
    """Classifica o tipo do documento conforme o escopo MedLab."""
    combo = f"{titulo} {url}".strip()
    sample = f"{combo}\n{text_head[:3000]}".strip()

    if FORM_RE.search(combo) or (FORM_RE.search(text_head[:1200]) and len(text_head) < 12000):
        return "formulario_administrativo"
    if re.search(r"(?i)\berrata\b", combo):
        return "errata"
    if re.search(r"(?i)\bsuplemento\b", combo):
        return "suplemento"
    if re.search(r"(?i)\b(?:cap[ií]tulo|cap\.|m[oó]dulo)\s*(?:\d+|[ivxlcdm]+)\b", combo):
        return "capitulo"
    if re.search(r"(?i)\b(?:volume|vol\.|tomo)\s*(?:\d+|[ivxlcdm]+)\b", combo):
        return "volume"
    if re.search(r"(?i)\bcolet[aâ]nea\b", combo):
        return "coletanea"
    if re.search(r"(?i)\blivro\b", combo):
        return "livro"
    if re.search(r"(?i)\b(?:elenco\s+complementar|resme|rememg|reme\b|rememe|remume|rela[çc][aã]o\s+estadual\s+de\s+medicamentos|lista\s+de\s+medicamentos\s+do\s+componente)\b", sample):
        return "elenco_complementar"
    if re.search(r"(?i)\b(?:nota\s+t[eé]cnica|nota\s+informativa|informe\s+t[eé]cnico|boletim\s+epidemiol[oó]gico|alerta\s+epidemiol[oó]gico)\b", combo):
        return "nota_tecnica"
    if re.search(r"(?i)\b(?:ceaf|componente\s+especializado|medicamentos?\s+especiais|alto\s+custo)\b", combo):
        return "ceaf"
    if re.search(r"(?i)\b(?:guia\s+de\s+assist[eê]ncia|guia\s+farmac|orienta[çc][oõ]es\s+sobre\s+medicamentos|assist[eê]ncia\s+farmac[eê]utica)\b", combo):
        return "guia_af"
    if re.search(r"(?i)\bmanual\b", combo):
        return "manual"
    if re.search(r"(?i)\bdiretriz(?:es)?\b", combo):
        return "diretriz"
    if re.search(r"(?i)\b(?:protocolo|pcdt)\b", sample):
        return "protocolo_clinico"
    if formato == "html":
        return "pagina_clinica"
    if re.search(r"(?i)\b(?:nota\s+t[eé]cnica|nota\s+informativa)\b", text_head[:1500]):
        return "nota_tecnica"
    if re.search(r"(?i)\b(?:manual|guia)\b", text_head[:1500]):
        return "manual"
    return "outro_clinico"


def classify_origin(uf: str, url_original: str, url_final: str, titulo: str, text_head: str = "") -> str:
    """Identifica se o documento tem origem federal, estadual ou desconhecido."""
    urls = f"{url_original} {url_final}".lower()
    if any(h in urls for h in ("conitec.gov.br", "gov.br/conitec", "bvsms.saude.gov.br", "gov.br/saude", "portalarquivos.saude.gov.br", "portalarquivos2.saude.gov.br", "antigo.saude.gov.br")):
        return "federal"

    head = text_head[:4000]
    head_low = head.lower()
    tit_low = (titulo or "").lower()

    # Sinais fortes de ato ou publicação federal republicada no portal estadual
    fed_score = 0
    est_score = 0

    if re.search(r"(?i)minist[eé]rio\s+da\s+sa[uú]de", head[:1800]):
        fed_score += 3
    if re.search(r"(?i)\b(?:conitec|sectics|sctie|saes/ms|sas/ms|svsa/ms|svs/ms|cgceaf|daf/sctie|portaria\s+conjunta\s+(?:saes|sas)/sctie)\b", head[:2500]):
        fed_score += 3
    if re.search(r"(?i)\b(?:pcdt\s+nacional|rename\s+\d{4}|portaria\s+gm/ms)\b", tit_low + " " + head_low[:1500]):
        fed_score += 2
    if re.search(r"(?i)esplanada\s+dos\s+minist[eé]rios|bras[ií]lia\s*-\s*df.*minist[eé]rio\s+da\s+sa[uú]de", head_low):
        fed_score += 3

    uf_info = UF_PORTALS.get(uf, {})
    uf_name = uf_info.get("nome", "").lower()
    if re.search(r"(?i)secretaria\s+(?:de\s+estado\s+d[aeo]|estadual\s+de)\s+sa[uú]de", head[:2500]):
        est_score += 4
    if re.search(rf"(?i)\b(?:ses[-/]?{uf}|sesa[-/]?{uf}|sesau|sesab|sespa|sesap|sesapi|cib/{uf}|governo\s+do\s+estado)\b", tit_low + " " + head[:2500]):
        est_score += 4
    if uf_name and uf_name in head_low[:2000]:
        est_score += 2
    if re.search(r"(?i)\b(?:delibera[çc][aã]o\s+cib|resolu[çc][aã]o\s+ss|resolu[çc][aã]o\s+ses)\b", tit_low + " " + head[:2000]):
        est_score += 3

    # Para DF, "Brasília - DF" aparece tanto em MS quanto em SES-DF; só conta estadual com SES-DF/GDF
    if uf == "DF":
        if re.search(r"(?i)\b(?:ses[-/]?df|gdf|distrito\s+federal|sais/|subsaude)\b", tit_low + " " + head[:2500]):
            est_score += 4

    if est_score >= fed_score and est_score >= 2:
        return "estadual"
    if fed_score > est_score and fed_score >= 2:
        return "federal"
    # Se veio do domínio oficial do estado e não há assinatura do MS no cabeçalho, tende a estadual quando o título cita órgão/protocolo estadual
    host = urlparse(url_final or url_original).netloc.lower()
    if est_score > 0:
        return "estadual"
    if fed_score > 0:
        return "federal"
    if any(h in host for h in uf_info.get("allowed_hosts", [])):
        if re.search(r"(?i)\b(?:estadual|distrital|ses|cib|estado)\b", tit_low):
            return "estadual"
    return "desconhecido"


def extract_publication_date(url: str, titulo: str, text_head: str = "", last_modified: str = "") -> str:
    """Extrai data de publicação quando presente na fonte, ou 'desconhecido'."""
    months = {
        "janeiro": "01", "fevereiro": "02", "marco": "03", "março": "03", "abril": "04",
        "maio": "05", "junho": "06", "julho": "07", "agosto": "08",
        "setembro": "09", "outubro": "10", "novembro": "11", "dezembro": "12",
    }
    for src in (titulo, text_head[:2500]):
        m = re.search(
            r"(?i)\b(\d{1,2})\s+de\s+(janeiro|fevereiro|mar[çc]o|abril|maio|junho|julho|agosto|setembro|outubro|novembro|dezembro)\s+de\s+(20\d{2}|19\d{2})\b",
            src,
        )
        if m:
            day = int(m.group(1))
            mon = months[m.group(2).lower()]
            yr = m.group(3)
            if 1 <= day <= 31:
                return f"{yr}-{mon}-{day:02d}"
        m2 = re.search(r"\b(\d{2})/(\d{2})/(20\d{2}|19\d{2})\b", src)
        if m2:
            d, mo, yr = int(m2.group(1)), int(m2.group(2)), m2.group(3)
            if 1 <= d <= 31 and 1 <= mo <= 12:
                return f"{yr}-{mo:02d}-{d:02d}"
    for src in (url, titulo):
        m3 = re.search(r"(?<!\d)(20(?:0\d|1\d|2\d))[-_/](\d{2})(?!\d)", src)
        if m3 and 1 <= int(m3.group(2)) <= 12:
            return f"{m3.group(1)}-{m3.group(2)}"
    m4 = re.search(r"\b(20(?:0\d|1\d|2\d))\b", f"{titulo} {url} {text_head[:1000]}")
    if m4:
        return m4.group(1)
    if last_modified:
        m5 = re.search(r"\b(20\d{2})\b", last_modified)
        if m5:
            return m5.group(1)
    return "desconhecido"


def extract_edition(titulo: str, text_head: str = "") -> str:
    """Extrai indicação de edição/versão/volume quando houver evidência."""
    for src in (titulo, text_head[:3000]):
        m = re.search(
            r"(?i)\b(\d+[ªa°]?\s*edi[çc][aã]o(?:\s+rev\.?(?:\s+e\s+atual\.?)?)?|"
            r"edi[çc][aã]o\s+(?:atualizada|revisada|\d{4})|"
            r"vers[aã]o\s+[\dv.]+(?:\.\d+)?|"
            r"v\.?\s*\d+(?:\.\d+)?|"
            r"atualiza[çc][aã]o\s+\d{4})\b",
            src,
        )
        if m:
            return " ".join(m.group(1).split())
    return "desconhecido"


def extract_parent_relation(titulo: str, url: str, text_head: str = "") -> tuple[str, str]:
    """Identifica se o documento é livro completo, volume, capítulo, suplemento ou errata."""
    combo = f"{titulo} {url}".strip()
    if re.search(r"(?i)\berrata\b", combo):
        base = re.sub(r"(?i)\s*[-–:]?\s*errata.*$", "", titulo or "").strip() or "desconhecido"
        return base, "errata"
    if re.search(r"(?i)\bsuplemento\b", combo):
        base = re.sub(r"(?i)\s*[-–:]?\s*suplemento.*$", "", titulo or "").strip() or "desconhecido"
        return base, "suplemento"
    m_cap = re.search(r"(?i)(.+?)\s*[-–:]\s*(?:cap[ií]tulo|cap\.|m[oó]dulo)\s*(?:\d+|[ivxlcdm]+)\b", titulo or "")
    if m_cap:
        return m_cap.group(1).strip(), "capitulo"
    if re.search(r"(?i)\b(?:cap[ií]tulo|cap\.|m[oó]dulo)\s*(?:\d+|[ivxlcdm]+)\b", combo):
        return "desconhecido", "capitulo"
    m_vol = re.search(r"(?i)(.+?)\s*[-–:,]?\s*(?:volume|vol\.|tomo)\s*(?:\d+|[ivxlcdm]+)\b", titulo or "")
    if m_vol:
        return m_vol.group(1).strip(), "volume"
    if re.search(r"(?i)\b(?:volume|vol\.|tomo)\s*(?:\d+|[ivxlcdm]+)\b", combo):
        return "desconhecido", "volume"
    if re.search(r"(?i)\b(?:livro|colet[aâ]nea|comp[eê]ndio|guia\s+completo|manual\s+completo)\b", combo):
        return "desconhecido", "obra_completa"
    if re.search(r"(?i)\b(?:ed\.?\s*anterior|vers[aã]o\s+anterior|revogad[ao]|substitu[ií]d[ao])\b", f"{combo} {text_head[:1000]}"):
        return "desconhecido", "edicao_anterior"
    return "desconhecido", "documento_isolado"


def extract_usage_evidence(text: str, portal_evidence: str = "") -> str:
    """Extrai evidência explícita de condições de uso, licença ou consulta pública."""
    sample = f"{text[:5000]}\n{text[-3000:]}" if len(text) > 5000 else text
    patterns = [
        r"(?i)(?:creative\s+commons|cc[\s-]by(?:[\s-]nc)?(?:[\s-]sa)?(?:\s*\d\.\d)?[^.\n]{0,120})",
        r"(?i)(?:[eé]\s+permitida\s+a\s+reprodu[çc][aã]o[^.\n]{0,180})",
        r"(?i)(?:autorizada\s+a\s+reprodu[çc][aã]o[^.\n]{0,180})",
        r"(?i)(?:todos\s+os\s+direitos\s+(?:reservados|cedidos)[^.\n]{0,140})",
        r"(?i)(?:lei\s+(?:de\s+acesso\s+[àa]\s+informa[çc][aã]o|n[ºo°.]*\s*12\.527)[^.\n]{0,140})",
        r"(?i)(?:dom[ií]nio\s+p[uú]blico|acesso\s+p[uú]blico\s+e\s+gratuito|distribui[çc][aã]o\s+gratuita[^.\n]{0,120})",
    ]
    found = []
    for pat in patterns:
        m = re.search(pat, sample)
        if m:
            found.append(" ".join(m.group(0).split()))
    if found:
        return " | ".join(dict.fromkeys(found))[:350]
    if portal_evidence and portal_evidence != "desconhecido":
        return portal_evidence[:350]
    return "desconhecido"

