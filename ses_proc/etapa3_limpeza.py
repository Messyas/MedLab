"""Etapa 3: limpeza de prosa, descarte de gráficos/tabelas numéricas e filtragem rigorosa de 1 página."""

import json
import os
import re
from collections import Counter

from ses_proc.config import (
    CHART_OR_MAP_KEYWORD_RE,
    CLINICAL_POSITIVE_RE,
    CLINICAL_TYPES,
    CPF_RE,
    EMAIL_LINEAR_RE,
    MEDIA_LINK_RE,
    MUN_VALUE_LINE_RE,
    NEWS_OR_PROMO_RE,
    OUT_ROOT,
    URL_INLINE_RE,
)
from ses_proc.utils import char_ratios, is_non_portuguese, normalize_nfc_lines, write_json_atomic

REF_HDR_RE = re.compile(
    r"^(?:[\d.]+\s*[-–:]?\s*)?(?:refer[êe]ncias?(?:\s+bibliogr[aá]ficas?(?:\s+consultadas)?)?|"
    r"bibliografia|references|literatura\s+consultada)\s*[:.]?$",
    re.IGNORECASE,
)
RESTART_HDR_RE = re.compile(
    r"^(?:[\d.]+\s*)?(?:anexo|ap[êe]ndice|termo\s+de\s+esclarecimento|portaria|protocolo\s+cl[ií]nico|"
    r"introdu[cç][aã]o|classifica[cç][aã]o\s+estat[ií]stica|metodologia|recomenda[cç][õo]es|fluxograma|"
    r"diagn[oó]stico|tratamento|crit[eé]rios\s+de\s+inclus[aã]o)\b",
    re.IGNORECASE,
)
CITATION_RE = re.compile(
    r"\bet\s+al\.?|(?:19|20)\d\d\s*[;:]\s*\d+|\b(?:pubmed|PMID|doi|crossref|clinicaltrials\.gov)\b|\b[A-Z][a-z]+\s+[A-Z]{1,3},\s+[A-Z]"
)
DOT_LEADER_RE = re.compile(r"\.{5,}\s*\d*\s*$")
NUM_ONLY_LINE_RE = re.compile(r"^[\d\s.,%_–-]+$")
MOJIBAKE_RE = re.compile(r"[Ω⌠⌡]|cid:\d+")
CORRUPT_OCR_UMLAUT_RE = re.compile(r"\b\w*[äöüåÄÖÜÅ]\w*\b")
PUBMED_QUERY_RE = re.compile(r"(?i)\[tiab\]|\[pdat\]|\[journal|mesh\s+terms|>mesh@|\s+OR\s+")
CITE_BRACKET_RE = re.compile(r"\[\d+(?:\s*[,–-]\s*\d+)*\]")
MONEY_RE = re.compile(r"\bR\$\s*\d")
RESIDUAL_URL_RE = re.compile(r"(?i)(?:https?\s*[:/]+|www\.)\S*")
WORD_TOKEN_RE = re.compile(r"\S+")
HEALTH_DOMAIN_RE = re.compile(
    r"(?i)\b(?:sa[uú]de|sus\b|vigil[aâ]ncia|epidemiolog|hospital|óbito|obito|mortalidade|"
    r"matern|gestant|medicament|farm[aá]c|enfermag|m[eé]dic|cl[ií]nic|terap[eê]ut|vacin|"
    r"sanit[aá]ri|doen[cç]a|agravo|notifica[cç][aã]o|laborat[oó]r|triatom|vetor|arboviro|"
    r"ambulat[oó]r|aten[cç][aã]o\s+b[aá]sica|aten[cç][aã]o\s+prim[aá]ria|protocolo|pcdt|ceaf)\b"
)
NON_HEALTH_AGENCY_RE = re.compile(
    r"(?i)\b(?:bienal\s+internacional\s+do\s+livro|biblioteca\s+p[uú]blica|teatro\s+drag[aã]o\s+do\s+mar|"
    r"copa\s+do\s+mundo|secretaria\s+da\s+cultura|secretaria\s+(?:de\s+estado\s+)?da\s+educa[cç][aã]o|"
    r"seduc\b|tomadas?\s+de\s+contas?\s+especial|ipece\b)\b"
)


def _scrub_residual(text: str) -> str:
    """Garante ausência total de URLs, e-mails, citações numéricas e espaços redundantes."""
    t = MEDIA_LINK_RE.sub("", text)
    t = URL_INLINE_RE.sub("", t)
    t = RESIDUAL_URL_RE.sub("", t)
    if "@" in t:
        t = EMAIL_LINEAR_RE.sub("[EMAIL]", t)
    t = CPF_RE.sub("[CPF]", t)
    t = CITE_BRACKET_RE.sub("", t)
    return re.sub(r"\s+", " ", t).strip()


def _clean_doc_pages(doc_obj: dict) -> tuple[list[dict], list[dict], Counter]:
    meta = doc_obj["meta"]
    raw_pages = doc_obj["pages"]
    counts = Counter()

    doc_head = (meta.get("titulo", "") + " " + " ".join((p.get("text") or "")[:3000] for p in raw_pages))[:8000]
    doc_drop_reason = ""
    if meta.get("formato") == "html":
        if len(HEALTH_DOMAIN_RE.findall(doc_head)) < 3 or (
            NON_HEALTH_AGENCY_RE.search(doc_head) and len(CLINICAL_POSITIVE_RE.findall(doc_head)) < 2
        ):
            doc_drop_reason = "doc_html_fora_saude"
    elif NON_HEALTH_AGENCY_RE.search(doc_head) and len(CLINICAL_POSITIVE_RE.findall(doc_head)) < 3:
        doc_drop_reason = "doc_orgao_fora_saude"

    if doc_drop_reason:
        audit_rows = []
        for p in raw_pages:
            counts["paginas_entrada"] += 1
            counts[f"descarte_{doc_drop_reason}"] += 1
            counts["paginas_descartadas"] += 1
            audit_rows.append({
                "doc_id": meta["doc_id"],
                "uf": meta["uf"],
                "titulo": meta["titulo"],
                "page": int(p["pagina"]),
                "origem_texto": p.get("origem_texto", "nativo"),
                "mantida_limpeza": False,
                "motivo": doc_drop_reason,
                "trecho": (p.get("text") or "")[:180].replace("\n", " | "),
            })
        return [], audit_rows, counts

    parsed_pages: list[tuple[dict, list[str]]] = []
    for p in raw_pages:
        norm = normalize_nfc_lines(p.get("text") or "")
        lines = [ln for ln in norm.splitlines() if ln.strip()]
        parsed_pages.append((p, lines))

    edges = Counter(
        ln
        for _, lns in parsed_pages
        for ln in set(lns[:2] + lns[-2:])
        if len(ln) < 120
    )

    prelim_kept: list[dict] = []
    audit_rows: list[dict] = []
    refs_active = False

    for p, lines in parsed_pages:
        counts["paginas_entrada"] += 1
        pno = int(p["pagina"])
        orig_txt = p.get("origem_texto", "nativo")
        counts["pouco_texto"] += int(sum(len(ln) for ln in lines) < 80)

        bib_lines = sum(1 for ln in lines if CITATION_RE.search(ln))
        if refs_active and bib_lines == 0 and len(lines) > 8:
            refs_active = False

        out_lines = []
        for j, ln in enumerate(lines):
            if REF_HDR_RE.fullmatch(ln):
                refs_active = True
                continue
            if refs_active and RESTART_HDR_RE.match(ln) and len(ln) < 140:
                refs_active = False
            if refs_active or (bib_lines >= 5 and bib_lines >= len(lines) * 0.16):
                continue
            if (j < 2 or j >= len(lines) - 2) and len(parsed_pages) >= 6 and edges[ln] >= 4:
                continue
            if NUM_ONLY_LINE_RE.fullmatch(ln) or DOT_LEADER_RE.search(ln):
                continue
            if CITATION_RE.search(ln) and re.match(r"^\d+[.)\s]", ln):
                continue
            out_lines.append(ln)

        joined_lines = "\n".join(out_lines)
        joined_space = " ".join(out_lines)
        reason = ""

        if len(PUBMED_QUERY_RE.findall(joined_space)) >= 6 or len(re.findall(r"\bet\s+al\.|doi:|PMID:", joined_space)) >= 5:
            reason = "pagina_bibliografia_ou_pubmed"
        elif len(MOJIBAKE_RE.findall(joined_space)) >= 3:
            reason = "erro_codificacao_fonte"
        else:
            clean_txt = _scrub_residual(joined_space)
            nchar, _, alpha_r, digit_r = char_ratios(clean_txt)
            tokens_ws = WORD_TOKEN_RE.findall(clean_txt)
            single_char_ratio = (
                sum(1 for w in tokens_ws if len(w) == 1 and w.isalnum()) / max(1, len(tokens_ws))
            )

            if nchar < 200:
                reason = "texto_muito_curto"
            elif alpha_r < 0.50:
                reason = "baixa_proporcao_letras"
            elif digit_r > 0.22:
                reason = "tabela_ou_grafico_numerico"
            elif is_non_portuguese(clean_txt):
                reason = "pagina_nao_portugues"
            elif len(CORRUPT_OCR_UMLAUT_RE.findall(clean_txt[:4000])) >= 4 or (len(tokens_ws) >= 25 and single_char_ratio >= 0.18):
                reason = "ocr_fragmentado_ou_corrompido"
            elif len(MONEY_RE.findall(clean_txt)) >= 6 or sum(1 for ln in out_lines if MUN_VALUE_LINE_RE.match(ln)) >= 8:
                reason = "tabela_financeira_ou_municipal"
            elif len(out_lines) >= 12:
                avg_ln = sum(len(ln) for ln in out_lines) / len(out_lines)
                pct_cnt = clean_txt.count("%")
                if avg_ln < 22.0 and (digit_r > 0.12 or pct_cnt >= 4 or CHART_OR_MAP_KEYWORD_RE.search(clean_txt)):
                    reason = "grafico_mapa_ou_legenda_curta"

            if not reason:
                prelim_kept.append({
                    "source": meta["source"],
                    "doc_id": meta["doc_id"],
                    "uf": meta["uf"],
                    "orgao_emissor": meta["orgao_emissor"],
                    "titulo": meta["titulo"],
                    "tipo": meta["tipo"],
                    "origem": meta["origem"],
                    "formato": meta["formato"],
                    "data_publicacao": meta["data_publicacao"],
                    "edicao": meta["edicao"],
                    "page": pno,
                    "origem_texto": orig_txt,
                    "text": clean_txt,
                })
                continue

        counts[f"descarte_{reason}"] += 1
        counts["paginas_descartadas"] += 1
        audit_rows.append({
            "doc_id": meta["doc_id"],
            "uf": meta["uf"],
            "titulo": meta["titulo"],
            "page": pno,
            "origem_texto": orig_txt,
            "mantida_limpeza": False,
            "motivo": reason,
            "trecho": joined_lines[:180].replace("\n", " | "),
        })

    # Filtro rigoroso para documentos de 1 página (original ou sobrevivente única)
    if len(prelim_kept) == 1:
        row = prelim_kept[0]
        txt = row["text"]
        nchar, _, alpha_r, _ = char_ratios(txt)
        word_cnt = len(re.findall(r"[A-Za-zÀ-ÿ]{2,}", txt))
        punct_cnt = len(re.findall(r"[.!?;:]\s+", txt + " "))
        clin_hits = len(CLINICAL_POSITIVE_RE.findall(f"{row['titulo']} {txt[:4000]}"))

        single_drop = ""
        if nchar < 350 or alpha_r < 0.60 or word_cnt < 55:
            single_drop = "doc_1_pag_curto_ou_fragmentado"
        elif punct_cnt < 2:
            single_drop = "doc_1_pag_sem_frases_completas"
        elif row["formato"] == "html" and NEWS_OR_PROMO_RE.search(txt) and nchar < 1500:
            single_drop = "doc_1_pag_noticia_html"
        elif row["tipo"] not in CLINICAL_TYPES and clin_hits < 2:
            single_drop = "doc_1_pag_baixa_relevancia_clinica"
        elif clin_hits == 0:
            single_drop = "doc_1_pag_sem_termos_clinicos"

        if single_drop:
            counts[f"descarte_{single_drop}"] += 1
            counts["paginas_descartadas"] += 1
            audit_rows.append({
                "doc_id": row["doc_id"],
                "uf": row["uf"],
                "titulo": row["titulo"],
                "page": row["page"],
                "origem_texto": row["origem_texto"],
                "mantida_limpeza": False,
                "motivo": single_drop,
                "trecho": txt[:200],
            })
            prelim_kept = []

    counts["paginas_mantidas"] += len(prelim_kept)
    return prelim_kept, audit_rows, counts


def run() -> dict:
    """Executa Etapa 3 sobre tmp_etapa2.jsonl e grava limpo.local.jsonl + revisao.jsonl + extracao.json."""
    inp_path = OUT_ROOT / "tmp_etapa2.jsonl"
    if not inp_path.is_file():
        inp_path = OUT_ROOT / "tmp_etapa1.jsonl"

    out_path = OUT_ROOT / "limpo.local.jsonl"
    out_part = out_path.with_name(out_path.name + ".part")
    rev_path = OUT_ROOT / "revisao.jsonl"
    rev_part = rev_path.with_name(rev_path.name + ".part")

    totals = Counter()
    docs_in = 0
    docs_kept = 0

    with (
        inp_path.open("rb") as inp,
        out_part.open("w", encoding="utf-8", newline="\n") as out,
        rev_part.open("w", encoding="utf-8", newline="\n") as rev,
    ):
        for line in inp:
            docs_in += 1
            doc_obj = json.loads(line)
            kept, audit_rows, cnts = _clean_doc_pages(doc_obj)
            totals.update(cnts)
            if kept:
                docs_kept += 1
                for r in kept:
                    out.write(json.dumps(r, ensure_ascii=False) + "\n")
            for a in audit_rows:
                rev.write(json.dumps(a, ensure_ascii=False) + "\n")
            if docs_in % 3000 == 0:
                print(
                    f"[Etapa 3] docs={docs_in:,} mantidos_docs={docs_kept:,} "
                    f"pags_mantidas={totals['paginas_mantidas']:,} descartadas={totals['paginas_descartadas']:,}",
                    flush=True,
                )

    os.replace(out_part, out_path)
    os.replace(rev_part, rev_path)

    totals["docs_entrada"] = docs_in
    totals["docs_mantidos"] = docs_kept
    summary = dict(totals)
    write_json_atomic(OUT_ROOT / "extracao.json", summary)
    print(
        f"[Etapa 3] concluida: docs {docs_in:,} -> {docs_kept:,} | "
        f"pags {totals['paginas_entrada']:,} -> {totals['paginas_mantidas']:,} | "
        f"descartadas={totals['paginas_descartadas']:,}",
        flush=True,
    )
    return summary

