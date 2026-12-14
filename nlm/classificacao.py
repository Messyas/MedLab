"""Classificação temática, de tipo de publicação, seleção Lote A/B e detecção de idioma."""

import re
from collections import Counter

# Prioridade de especialidades / temas clínicos (16 prioritários do plano + especialidades médicas gerais)
PRIORITY_RULES: list[tuple[str, tuple[str, ...]]] = [
    (
        "Infectologia",
        (
            "infectious", "infection", "infections", "infective", "hiv", "aids", "tuberculosis",
            "hepatitis", "sepsis", "septic", "meningitis", "encephalitis", "pneumonia",
            "syphilis", "gonorrhea", "chlamydia", "herpes", "cytomegalovirus", "ebv",
            "mpox", "monkeypox", "smallpox", "covid-19", "sars-cov-2", "coronavirus",
            "influenza", "measles", "rubella", "tetanus", "diphtheria", "pertussis",
            "poliomyelitis", "cholera", "typhoid", "salmonella", "shigella", "clostridioides",
            "clostridium difficile", "staphylococcus", "mrsa", "streptococcus", "endocarditis",
            "osteomyelitis", "sexually transmitted", "sti", "std", "opportunistic",
            "immunization", "vaccine", "vaccination", "outbreak", "pandemic",
        ),
    ),
    (
        "Medicina tropical",
        (
            "malaria", "dengue", "yellow fever", "zika", "chikungunya", "tropical",
            "arbovirus", "vector-borne", "anopheles", "aedes", "ebola", "marburg",
            "lassa", "filariasis", "onchocerciasis", "schistosomiasis", "trypanosomiasis",
        ),
    ),
    (
        "Doenças negligenciadas",
        (
            "neglected tropical", "chagas", "leishmaniasis", "leprosy", "hansen",
            "schistosomiasis", "cysticercosis", "taeniasis", "echinococcosis",
            "rabies", "buruli", "trachoma", "dracunculiasis", "soil-transmitted",
            "helminth", "yaws", "mycetoma", "chromoblastomycosis", "sporotrichosis",
        ),
    ),
    (
        "Antimicrobianos",
        (
            "antimicrobial", "antibiotic", "antibiotics", "antiviral", "antiretrovir",
            "antifungal", "antiparasitic", "antimalarial", "penicillin", "cephalosporin",
            "carbapenem", "vancomycin", "fluoroquinolone", "macrolide", "aminoglycoside",
            "tetracycline", "doxycycline", "azithromycin", "ceftriaxone", "meropenem",
            "isoniazid", "rifampicin", "sofosbuvir", "tenofovir", "dolutegravir",
            "emtricitabine", "oseltamivir", "amoxicillin", "stewardship", "drug resistance",
            "multidrug-resistant", "mdr", "xdr",
        ),
    ),
    (
        "Virologia",
        (
            "virus", "viruses", "viral", "virology", "retrovirus", "flavivirus",
            "papillomavirus", "hpv", "herpesvirus", "adenovirus", "enterovirus",
            "norovirus", "rotavirus", "hantavirus", "rabies virus",
        ),
    ),
    (
        "Bacteriologia",
        (
            "bacteria", "bacterial", "bacteriology", "mycobacterium", "escherichia",
            "klebsiella", "pseudomonas", "acinetobacter", "borrelia", "rickettsia",
            "treponema", "neisseria", "haemophilus", "brucella", "leptospira", "vibrio",
        ),
    ),
    (
        "Micologia",
        (
            "fungus", "fungi", "fungal", "mycology", "mycosis", "mycoses", "candida",
            "candidiasis", "aspergillus", "aspergillosis", "cryptococcus", "cryptococcal",
            "histoplasmosis", "coccidioidomycosis", "paracoccidioidomycosis", "mucormycosis",
        ),
    ),
    (
        "Parasitologia",
        (
            "parasite", "parasites", "parasitic", "parasitology", "protozoa", "protozoan",
            "plasmodium", "toxoplasma", "toxoplasmosis", "giardia", "cryptosporidium",
            "entamoeba", "strongyloides", "ascaris", "hookworm", "leishmania", "trypanosoma",
        ),
    ),
    (
        "Microbiologia",
        (
            "microbiology", "microbial", "microbiome", "microbiota", "pathogen",
            "pathogens", "biofilm", "gram-positive", "gram-negative", "culture media",
        ),
    ),
    (
        "Imunologia",
        (
            "immunology", "immune", "immunity", "immunodeficiency", "autoimmune",
            "cytokine", "antibody", "antibodies", "immunoglobulin", "t cell", "b cell",
            "macrophage", "dendritic", "complement system", "hypersensitivity", "allergy",
            "anaphylaxis", "transplant rejection",
        ),
    ),
    (
        "Epidemiologia",
        (
            "epidemiology", "epidemiological", "incidence", "prevalence", "morbidity",
            "mortality", "surveillance", "cohort", "case-control", "odds ratio",
            "relative risk", "transmission dynamics", "contact tracing", "burden of disease",
        ),
    ),
    (
        "Farmacologia",
        (
            "pharmacology", "pharmacokinetics", "pharmacodynamics", "pharmacoeconomic",
            "adverse drug", "drug interaction", "dosage", "dosing", "therapeutics",
            "medication", "pharmaceutical", "biologic", "monoclonal antibody", "statpearls",
            "drug review", "cdr", "cadth", "drug expert", "toxicology", "poisoning",
        ),
    ),
    (
        "Diagnóstico clínico",
        (
            "diagnosis", "diagnostic", "screening", "biomarker", "pcr", "elisa",
            "serology", "imaging", "radiography", "ultrasound", "mri", "ct scan",
            "biopsy", "pathology", "laboratory test", "point-of-care", "sensitivity",
            "specificity",
        ),
    ),
    (
        "Fisiopatologia",
        (
            "pathophysiology", "pathogenesis", "mechanism of disease", "etiology",
            "inflammatory", "necrosis", "apoptosis", "hemodynamic", "homeostasis",
            "cellular mechanism", "fibrosis",
        ),
    ),
    (
        "Saúde pública",
        (
            "public health", "primary care", "preventive services", "uspstf",
            "health promotion", "maternal health", "child health", "health inequality",
            "global health", "sanitation", "water quality", "occupational health",
            "community health", "health care delivery", "environmental health",
        ),
    ),
    (
        "Medicina interna",
        (
            "internal medicine", "clinical practice", "clinical guideline", "clinical management",
            "inpatient", "outpatient", "ambulatory care", "hospital medicine",
            "multimorbidity", "chronic disease",
        ),
    ),
]

GENERAL_SPECIALTY_RULES: list[tuple[str, tuple[str, ...]]] = [
    (
        "Oncologia",
        (
            "cancer", "carcinoma", "adenocarcinoma", "melanoma", "leukemia", "leukaemia",
            "lymphoma", "myeloma", "sarcoma", "oncology", "tumor", "tumour", "neoplasm",
            "chemotherapy", "radiotherapy", "metastatic", "glioblastoma", "mesothelioma",
        ),
    ),
    (
        "Cardiologia",
        (
            "cardiology", "cardiac", "cardiovascular", "heart failure", "myocardial",
            "coronary", "hypertension", "arrhythmia", "atrial fibrillation", "stroke",
            "thrombosis", "anticoagulant", "venous thromboembolism", "aneurysm", "atherosclerosis",
        ),
    ),
    (
        "Neurologia",
        (
            "neurology", "neurological", "neuroscience", "brain", "epilepsy", "seizure",
            "alzheimer", "dementia", "parkinson", "multiple sclerosis", "migraine",
            "neuropathy", "spinal cord", "traumatic brain injury", "neurodegenerative",
        ),
    ),
    (
        "Endocrinologia / Metabolismo",
        (
            "diabetes", "diabetic", "insulin", "thyroid", "endocrine", "obesity",
            "metabolic", "osteoporosis", "pituitary", "adrenal", "dyslipidemia",
        ),
    ),
    (
        "Saúde mental / Psiquiatria",
        (
            "psychiatry", "psychiatric", "mental health", "depression", "depressive",
            "anxiety", "schizophrenia", "bipolar", "ptsd", "suicide", "substance use",
            "alcohol use", "opioid", "addiction", "behavioral health", "adhd", "autism",
        ),
    ),
    (
        "Pediatria",
        (
            "pediatric", "paediatric", "neonatal", "neonate", "newborn", "infant",
            "childhood", "children", "adolescent", "preterm", "congenital",
        ),
    ),
    (
        "Ginecologia / Obstetrícia",
        (
            "pregnancy", "pregnant", "obstetric", "gynecolog", "gynaecolog", "maternal",
            "caesarean", "cesarean", "pre-eclampsia", "preeclampsia", "endometriosis",
            "contraception", "fertility", "postpartum", "fetal", "foetal",
        ),
    ),
    (
        "Pneumologia / Nefrologia / Gastroenterologia",
        (
            "asthma", "copd", "pulmonary", "respiratory", "cystic fibrosis", "renal",
            "kidney", "dialysis", "nephrology", "hepatic", "liver", "cirrhosis",
            "gastrointestinal", "inflammatory bowel", "crohn", "ulcerative colitis",
        ),
    ),
    (
        "Genética médica",
        (
            "genereviews", "genetic", "genomics", "inherited", "hereditary", "syndrome",
            "mutation", "chromosomal", "rare disease", "autosomal", "karyotype",
        ),
    ),
    (
        "Cirurgia / Ortopedia",
        (
            "surgery", "surgical", "arthroplasty", "orthopedic", "orthopaedic", "fracture",
            "prosthesis", "laparoscopic", "transplant", "perioperative", "anesthesia",
            "anaesthesia", "wound healing",
        ),
    ),
    (
        "Oftalmologia / Dermatologia / ORL",
        (
            "ophthalmology", "glaucoma", "macular degeneration", "retinopathy", "cataract",
            "dermatology", "psoriasis", "eczema", "atopic dermatitis", "otolaryngology",
            "hearing loss", "rhinitis", "sinusitis", "dental", "oral health",
        ),
    ),
    (
        "Urgência / Terapia intensiva",
        (
            "emergency medicine", "emergency department", "intensive care", "critical care",
            "icu", "resuscitation", "septic shock", "cardiogenic shock", "hypovolemic shock",
            "anaphylactic shock", "hemorrhagic shock", "mechanical ventilation", "triage",
        ),
    ),
    (
        "Geriatria / Cuidados paliativos",
        (
            "geriatric", "older adults", "elderly", "frailty", "dementia care",
            "palliative", "end-of-life", "hospice", "long-term care",
        ),
    ),
]

BROAD_CLINICAL_HINTS = (
    "patient", "patients", "clinical", "treatment", "therapy", "disease", "diseases",
    "disorder", "disorders", "syndrome", "symptom", "symptoms", "medical", "medicine",
    "health", "healthcare", "hospital", "care", "guideline", "guidelines", "systematic review",
    "meta-analysis", "randomised", "randomized", "controlled trial", "effectiveness",
    "cost-effectiveness", "safety", "efficacy", "toxic", "toxicity", "exposure",
    "carcinogen", "carcinogens", "biomarker", "risk assessment", "etiology", "prognosis",
    "rehabilitation", "nursing", "physicians", "clinicians", "pharmacist", "drug", "drugs",
    "nutrition", "dietary", "blood", "anemia", "anaemia", "pain", "chronic", "acute",
    "mortality", "epidemic", "vaccine", "genome", "molecular", "biomedical",
    "antigen", "antigens", "retina", "visual system", "stem cell", "stembook",
    "assay guidance", "salutogenesis", "transcriptomic", "surgeon general",
    "consensus statement", "breast implant", "diving report",
)

ADMIN_EXCLUSION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "manual_software_ncbi",
        re.compile(
            r"\b(?:ncbi style guide|ncbi short courses|blast\b.*help|entrez\b.*help|"
            r"pubmed\b.*help|bookshelf\b.*help|my ncbi\b.*help|toolkit|e-utilities|"
            r"dbsnp\b.*help|dbvar\b.*help|genbank\b.*handbook|medgen\b.*help|"
            r"clinvar\b.*help|gtr\b.*help|sra\b.*handbook|biosample|bioproject|"
            r"refseq\b.*help|taxonomy\b.*help|pubchem\b.*help|omim\b.*help|"
            r"pmc\b.*user guide|pmc\b.*help|nlm catalog\b.*help|linkout\b.*help|"
            r"ncbi handbook|handbook of.*ncbi|ncbi news|ncbi help manual|"
            r"ncbi video vault|coffee break:.*ncbi|gene help|snp faq|gap faq|"
            r"nih manuscript submission help|web link help|umls.*reference manual)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "guia_editorial_ou_administrativo_puro",
        re.compile(
            r"\b(?:style guide|cataloging|copyright manual|grant writing|"
            r"procurement|accounting standards|auditing standard|taxation|"
            r"telecommunications|aviation safety|highway construction|"
            r"medicare physician payments|medicaid in \d{4}|hydro-economic|"
            r"food-energy-water|edge intelligence|internet of things|iot\b|"
            r"literature and the senses|políticas etnográficas|fraud in social media|"
            r"inner speech)\b",
            re.IGNORECASE,
        ),
    ),
]

RECONSTRUCT_INFECTO_RE = re.compile(
    r"\b(?:hiv|aids|tuberculosis|malaria|hepatitis|dengue|chagas|leishmaniasis|"
    r"sepsis|septic|meningitis|antimicrobial resistance|antibiotic resistance|"
    r"hantavirus|influenza|mpox|monkeypox|covid-19|syphilis|ebola|cholera|"
    r"infectious disease|infectious diseases|zika|chikungunya|yellow fever|"
    r"leprosy|schistosomiasis|toxoplasmosis|rabies|cryptococcal|fungal infection)\b",
    re.IGNORECASE,
)

# Stopwords leves para inferência de idioma quando xml:lang estiver ausente
LANG_STOPWORDS: dict[str, set[str]] = {
    "en": {"the", "and", "of", "in", "to", "for", "with", "that", "is", "are", "was", "from", "by"},
    "pt": {"de", "do", "da", "dos", "das", "para", "com", "não", "em", "uma", "que", "por", "são"},
    "es": {"de", "del", "la", "las", "los", "el", "para", "con", "por", "que", "una", "como", "salud"},
    "fr": {"de", "la", "le", "les", "des", "pour", "avec", "dans", "par", "une", "qui", "sont", "santé"},
    "de": {"der", "die", "das", "und", "für", "mit", "von", "zu", "den", "eine", "auf", "bei"},
    "no": {"og", "av", "for", "med", "som", "til", "en", "et", "er", "ikke", "på", "om"},
    "sv": {"och", "av", "för", "med", "som", "till", "en", "ett", "är", "inte", "på", "om"},
}

WORD_TOKEN_RE = re.compile(r"[A-Za-z\u00c0-\u017f]+")


def _match_terms(text_low: str, terms: tuple[str, ...]) -> list[str]:
    found = []
    for t in terms:
        if " " in t or "-" in t:
            if t in text_low:
                found.append(t)
        else:
            if re.search(rf"\b{re.escape(t)}\w*", text_low):
                found.append(t)
    return found


def detectar_temas(texto: str) -> tuple[str, list[str], list[str]]:
    """Retorna (especialidade_principal, lista_temas, termos_casados)."""
    low = (texto or "").lower()
    matched_topics: list[tuple[str, int, list[str]]] = []

    for topic, kws in PRIORITY_RULES:
        hits = _match_terms(low, kws)
        if hits:
            matched_topics.append((topic, len(hits) * 2 + 1, hits))

    for topic, kws in GENERAL_SPECIALTY_RULES:
        hits = _match_terms(low, kws)
        if hits:
            matched_topics.append((topic, len(hits), hits))

    if matched_topics:
        matched_topics.sort(key=lambda x: (-x[1], PRIORITY_RULES.index((x[0], next((k for t, k in PRIORITY_RULES if t == x[0]), ()))) if any(t == x[0] for t, _ in PRIORITY_RULES) else 99))
        especialidade = matched_topics[0][0]
        temas = [m[0] for m in matched_topics[:6]]
        termos = []
        for m in matched_topics[:4]:
            termos.extend(m[2][:3])
        return especialidade, temas, list(dict.fromkeys(termos))

    if any(re.search(rf"\b{re.escape(h)}\w*", low) for h in BROAD_CLINICAL_HINTS):
        return "Medicina clínica geral", ["Medicina clínica geral"], []

    return "indefinido", [], []


def classificar_tipo_publicacao(titulo: str, editora: str) -> str:
    """Classifica tipo provável da publicação pelos metadados."""
    t = (titulo or "").lower()
    e = (editora or "").lower()
    if any(k in t for k in ("guideline", "guidelines", "recommendation", "recommendations", "consensus statement", "practice standard")):
        return "diretriz_clinica"
    if any(k in t for k in ("systematic review", "meta-analysis", "evidence review", "evidence synthesis", "health technology assessment", "clinical review report", "pharmacoeconomic", "drug expert committee", "rapid response", "cadth", "comparative effectiveness")):
        return "revisao_sistematica_ats"
    if any(k in t for k in ("handbook", "manual", "guide for", "pocket book", "style guide", "short courses", "user guide", "reference guide", "help")):
        return "manual_tecnico"
    if any(k in t for k in ("report", "annual report", "surveillance", "health, united states", "morbidity", "statistic", "national toxicology", "toxicological profile", "ntp technical", "monograph")):
        return "relatorio_clinico"
    if any(k in e for k in ("springer", "statpearls", "wiley", "taylor", "oxford", "cambridge", "elsevier", "university", "world bank", "asm press", "american society for microbiology", "intech")):
        return "livro"
    return "livro" if ("edition" in t or "volume" in t or "textbook" in t or "principles" in t or "companions" in t) else "outro"


def classificar_preliminar_lote_b(titulo: str, editora: str) -> tuple[str, str, list[str], str, str]:
    """Classificação barata por título e editora para o Lote B."""
    tipo = classificar_tipo_publicacao(titulo, editora)
    combo = f"{titulo or ''} || {editora or ''}"

    for motivo_excl, pat in ADMIN_EXCLUSION_PATTERNS:
        if pat.search(combo):
            return "excluido_administrativo", "Não médico / Administrativo", [], tipo, f"excluido:{motivo_excl}"

    # NCBI como editora de manuais técnicos sem tema clínico
    ed_low = (editora or "").lower()
    if "national center for biotechnology information" in ed_low:
        esp, temas, termos = detectar_temas(titulo)
        if esp == "indefinido" or esp == "Medicina clínica geral":
            return "inconclusivo", esp, temas, tipo, "editora_ncbi_revisar_titulo"

    esp, temas, termos = detectar_temas(titulo)
    if esp != "indefinido":
        motivo = f"titulo_ou_editora:{','.join(termos[:5])}" if termos else "termos_clinicos_gerais"
        return "elegivel", esp, temas, tipo, motivo

    # Editoras eminentemente clínicas/biomédicas com títulos específicos curtos ou epônimos
    clinical_publishers = (
        "statpearls",
        "world health organization",
        "centers for disease control",
        "american society for microbiology",
        "canadian agency for drugs and technologies in health",
        "national institute for health and care research",
        "national institute for health and care excellence",
        "agency for healthcare research and quality",
        "patient-centered outcomes research institute",
        "swedish agency for health technology assessment",
        "norwegian institute for public health",
        "national toxicology program",
        "agency for toxic substances and disease registry",
        "international agency for research on cancer",
        "scottish intercollegiate guidelines network",
        "german institute for quality and efficiency",
        "veterans affairs",
        "university of washington, seattle",
    )
    if any(p in ed_low for p in clinical_publishers):
        return "elegivel", "Medicina clínica geral", ["Medicina clínica geral"], tipo, f"editora_clinica:{editora[:60]}"

    return "inconclusivo", "indefinido", [], tipo, "sem_evidencia_clara_no_titulo"


def confirmar_relevancia_texto(
    titulo: str,
    editora: str,
    resumo: str,
    titulos_secoes: list[str],
    lote: str,
) -> tuple[str, str, list[str], str]:
    """Confirma relevância após extrair XML (título + resumo + seções)."""
    amostra_txt = " ".join([titulo or "", resumo or "", " ".join(titulos_secoes[:40])])
    combo = f"{titulo or ''} || {editora or ''}"

    for motivo_excl, pat in ADMIN_EXCLUSION_PATTERNS:
        if pat.search(combo):
            return "descartado_administrativo", "Não médico / Administrativo", [], f"pos_extracao:{motivo_excl}"

    esp, temas, termos = detectar_temas(amostra_txt)
    if lote == "A_infectologia":
        if esp == "indefinido":
            return "selecionado", "Infectologia", ["Infectologia"], "lote_a_inicial_confirmado"
        if "Infectologia" not in temas and any(k in amostra_txt.lower() for k in ("infect", "virus", "bacter", "fung", "parasit", "hiv", "tubercul", "hepatit", "malaria", "sepsis", "syphilis", "antimicrob", "vaccine")):
            temas = ["Infectologia"] + temas
        return "selecionado", esp, temas, f"lote_a_confirmado:{','.join(termos[:5]) or 'infecto'}"

    if esp != "indefinido":
        return "selecionado", esp, temas, f"lote_b_confirmado:{','.join(termos[:5]) or 'clinico'}"

    # Fallback para textos longos médicos mesmo que título/amostra não casem regra estrita
    low = amostra_txt.lower()
    if any(w in low for w in ("clinical", "patient", "treatment", "diagnosis", "therapy", "medical", "disease", "syndrome")):
        return "selecionado", "Medicina clínica geral", ["Medicina clínica geral"], "lote_b_clinico_geral"

    return "descartado_nao_medico", "Não médico / Administrativo", [], "sem_termos_clinicos_no_xml"


def inferir_idioma(texto: str) -> str:
    """Infere código de idioma ISO-639-1 por contagem de stopwords."""
    words = [w.lower() for w in WORD_TOKEN_RE.findall((texto or "")[:12000])]
    if len(words) < 12:
        return "desconhecido"
    counts = Counter(words)
    scores: dict[str, int] = {}
    for lang, sw in LANG_STOPWORDS.items():
        scores[lang] = sum(counts[w] for w in sw)
    best_lang, best_score = max(scores.items(), key=lambda kv: kv[1])
    if best_score < max(4, int(len(words) * 0.04)):
        return "outro" if best_score == 0 else best_lang
    return best_lang


def resolver_idioma(xml_lang: str, texto: str) -> tuple[str, str]:
    """Retorna (idioma_normalizado, idioma_origem ['declarado'|'inferido'|'desconhecido'])."""
    raw = (xml_lang or "").strip().lower()
    if raw:
        norm = raw.split("-")[0].split("_")[0]
        if norm in {"eng", "en"}:
            return "en", "declarado"
        if norm in {"por", "pt"}:
            return "pt", "declarado"
        if norm in {"spa", "es"}:
            return "es", "declarado"
        if norm in {"fre", "fra", "fr"}:
            return "fr", "declarado"
        if norm in {"ger", "deu", "de"}:
            return "de", "declarado"
        if norm in {"nor", "nob", "nno", "no"}:
            return "no", "declarado"
        if norm in {"swe", "sv"}:
            return "sv", "declarado"
        if len(norm) == 2 and norm.isalpha():
            return norm, "declarado"
    inf = inferir_idioma(texto)
    if inf != "desconhecido":
        return inf, "inferido"
    return "desconhecido", "desconhecido"

