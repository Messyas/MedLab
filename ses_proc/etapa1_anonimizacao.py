"""Etapa 1: anonimização-primeiro (spaCy pt_core_news_sm + Faker pt_BR + regex) e descarte de tabelas nominais."""

import json
import os
import re
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor

from ses_proc.config import (
    CPF_RE,
    EMAIL_LINEAR_RE,
    MARKERS,
    MEDIA_LINK_RE,
    MEDICAL_EPONYMS,
    OUT_ROOT,
    PCDT_TOOLS,
    PHONE_RE,
    REGISTRO_RE,
    SEI_BLOCK_RE,
    SEI_RESIDUAL_RE,
    URL_INLINE_RE,
)
from ses_proc.utils import write_json_atomic

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
if str(PCDT_TOOLS) not in sys.path:
    sys.path.insert(0, str(PCDT_TOOLS))

from faker.providers.person.pt_BR import Provider  # noqa: E402

FIRST_NAMES = (
    {w.lower() for w in Provider.first_names}
    | {
        "fernanda", "ana", "joão", "nelson", "antônio", "josé", "carlos", "rubens",
        "eliete", "nísia", "fábio", "fabio", "wesley", "helvécio", "márcia", "marcia",
        "hélio", "marcos", "francisco", "ricardo", "adriane", "adebal", "mozart", "paulo",
    }
) - ({"rosa", "vitória", "luz", "iris", "clara"} | MEDICAL_EPONYMS)

LAST_NAMES = {w.lower() for w in Provider.last_names} - MEDICAL_EPONYMS

WORD_CAP = r"[A-ZÀ-Þ][a-zA-ZÀ-ÿ-]{2,}"
PERSON_LIST_RE = re.compile(
    r"\b(?:"
    + "|".join(re.escape(w.title()) + "|" + re.escape(w.upper()) for w in sorted(FIRST_NAMES))
    + r")(?: (?:d[aoe]s? |D[AOE]S? |e |E )?"
    + WORD_CAP
    + r"){1,6}\b"
)
ET_AL_RE = re.compile(r"\b[A-ZÀ-Þ][\w-]+(?: [A-Z]\.?)? et al\.?(?:,? ?\(?\d{4,7}\)?)?")
INITIALS_PERSON_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(w.title()) for w in sorted(FIRST_NAMES)) + r") (?:[A-Z]\. ){1,3}" + WORD_CAP + r"\b"
)
TITLED_PERSON_RE = re.compile(
    r"\b(?:Dr[a]?\.|Prof[a]?\.|Sr[a]?\.|Nome\s+do\s+paciente:|Paciente:|Servidor(?:a)?:|Respons[aá]vel:)\s*"
    + WORD_CAP
    + r"(?: (?:d[aoe]s? )?"
    + WORD_CAP
    + r")*"
)
CANDIDATE_LINE_RE = re.compile(
    r"\b[A-ZÀ-Þ][a-zà-ÿA-ZÀ-Þ]{2,} (?:d[aeo]s? |e )?[A-ZÀ-Þ][a-zà-ÿA-ZÀ-Þ]{2,}\b|"
    r"(?:Dr[a]?\.|Prof\.|Sr[a]?\.|Paciente:|Nome:|Servidor:|Respons[aá]vel:|Assinado\s+por)"
)
CREDITS_ROLE_RE = re.compile(
    r"(?i)(?:consultor(?:es|as)?|equipe\s+t[eé]cnica|autores?|colaboradores|organiza[cç][aã]o|"
    r"revis[aã]o\s+t[eé]cnica|coordena[cç][aã]o\s+editorial|diagrama[cç][aã]o|elabora[cç][aã]o)\s*:"
)
EXPEDIENTE_RE = re.compile(
    r"(?i)\b(?:governador(?:a)?|secret[aá]rio\s+de\s+estado|secret[aá]rio\s+adjunto|"
    r"elabora[cç][aã]o|colaboradores|organizadores|revis[aã]o\s+t[eé]cnica|"
    r"assinado\s+eletronicamente|ficha\s+catalogr[aá]fica|coordena[cç][aã]o\s+geral)\b"
)
NON_PERSON_ENTITY_RE = re.compile(
    r"(?i)termo|esclarecimento|nome\s+do|paciente|evid[eê]ncia|journal|clinical|declarar|health|"
    r"cochrane|reviews|disease|doen[cç]a|terapia|s[ií]ndrome|infec[cç][aã]o|diagn[oó]stico|"
    r"tratamento|cl[ií]nic|protocolo|escala|minist[eé]rio|anexo|t[eé]cnica|consentimento|"
    r"responsabilidade|secretaria|avalia[cç][aã]o|assist[eê]ncia|ci[eê]ncia|tecnologia|"
    r"diretriz|nacional|sistema|medicamento|aten[cç][aã]o|servi[cç]o|departamento|estudo|"
    r"hospital|revis[aã]o|controle|grupo|comiss[aã]o|pesquisa|instituto|sociedade|brasileir|"
    r"dados|an[aá]lise|risco|quadro|tabela|grau|teste|portaria|c[aâ]ncer|diabetes|dores|"
    r"estrat[eé]gic|transplante|classifica[cç][aã]o|vigil[aâ]ncia|epidemiolog|programa|"
    r"unidade|ubs\b|sus\b|ceaf\b|pcdt\b|hiv\b|tuberculose|hansen[ií]ase|dengue|s[ií]filis|"
    r"hepatite|mal[aá]ria|leishmaniose|chikungunya|influenza|covid"
)

_NLP = None


def _init_worker():
    global _NLP
    if str(PCDT_TOOLS) not in sys.path:
        sys.path.insert(0, str(PCDT_TOOLS))
    import pt_core_news_sm

    _NLP = pt_core_news_sm.load(enable=["ner"])


def _has_eponym(text: str) -> bool:
    tokens = re.findall(r"[A-Za-zÀ-ÿ]+", text.lower())
    return any(tok in MEDICAL_EPONYMS for tok in tokens)


def build_ner_pattern(names: list[str] | set[str]) -> re.Pattern | None:
    """Filtra entidades PER para evitar falso-positivo em termos médicos e epônimos."""
    keep = set()
    for name in names:
        name = name.strip(" *.,;:")
        if not name or NON_PERSON_ENTITY_RE.search(name) or _has_eponym(name):
            continue
        parts = name.split()
        if not 2 <= len(parts) <= 7:
            continue
        if not all(re.fullmatch(WORD_CAP, w) or w.lower() in ("de", "da", "do", "das", "dos", "e") for w in parts):
            continue
        if parts[0].lower() in FIRST_NAMES or parts[-1].lower() in LAST_NAMES or len(parts) >= 3:
            keep.add(name)
    if not keep:
        return None
    return re.compile(r"\b(?:" + "|".join(map(re.escape, sorted(keep, key=len, reverse=True))) + r")\b")


def _safe_sub_person(match: re.Match) -> str:
    txt = match.group(0)
    if _has_eponym(txt) or NON_PERSON_ENTITY_RE.search(txt):
        return txt
    return "[PESSOA]"


def anonymize_line(line: str, ner_re: re.Pattern | None) -> str:
    """Anonimiza uma única linha mantendo estrutura de quebra de linhas do documento."""
    t = line
    if not t:
        return ""
    if "assinado eletronicamente" in t.lower() or "código verificador" in t.lower() or "codigo verificador" in t.lower():
        t = SEI_BLOCK_RE.sub("", t)
        t = SEI_RESIDUAL_RE.sub("", t)
    if "http" in t.lower() or "www." in t.lower() or ".gov." in t.lower() or ".pdf" in t.lower() or "@@display-file" in t.lower():
        t = MEDIA_LINK_RE.sub("", t)
        t = URL_INLINE_RE.sub("", t)
    if "@" in t:
        t = EMAIL_LINEAR_RE.sub("[EMAIL]", t)
    t = CPF_RE.sub("[CPF]", t)
    t = PHONE_RE.sub("[TELEFONE]", t)
    t = REGISTRO_RE.sub("[REGISTRO]", t)
    t = ET_AL_RE.sub("[PESSOA]", t)
    t = INITIALS_PERSON_RE.sub("[PESSOA]", t)
    t = TITLED_PERSON_RE.sub("[PESSOA]", t)
    t = PERSON_LIST_RE.sub(_safe_sub_person, t)
    if ner_re is not None:
        t = ner_re.sub("[PESSOA]", t)
    if CREDITS_ROLE_RE.search(t) and len(t) < 220:
        t = "[PESSOA]"
    # Colapsa sequências repetidas de [PESSOA] na mesma linha sem remover estrutura útil
    t = re.sub(r"(?:\[PESSOA\](?:\s*[,;/]\s*|\s+)){2,}\[PESSOA\]", "[PESSOA]", t)
    return " ".join(t.split()).strip()


def evaluate_and_anonymize_pages(pages: list[dict], nlp_model) -> tuple[list[dict], list[dict], Counter]:
    """Executa NER spaCy no documento e retorna (pages_kept, pages_dropped, doc_counters)."""
    lines_for_ner: list[str] = []
    seen_cand = set()
    for p in pages:
        for ln in (p.get("text") or "").splitlines():
            s = " ".join(ln.split())
            if s and len(s) < 350 and s not in seen_cand and CANDIDATE_LINE_RE.search(s):
                seen_cand.add(s)
                lines_for_ner.append(s)
                if len(lines_for_ner) >= 1800:
                    break
        if len(lines_for_ner) >= 1800:
            break

    ner_names = set()
    if lines_for_ner:
        for parsed in nlp_model.pipe(lines_for_ner, batch_size=128):
            for ent in parsed.ents:
                if ent.label_ == "PER":
                    ner_names.add(ent.text)

    ner_re = build_ner_pattern(ner_names)
    counts = Counter()
    kept_pages = []
    dropped_pages = []

    for p in pages:
        raw_text = p.get("text") or ""
        had_sei = bool(SEI_BLOCK_RE.search(raw_text) or SEI_RESIDUAL_RE.search(raw_text))
        anon_lines = [anonymize_line(ln, ner_re) for ln in raw_text.splitlines()]
        anon_lines = [ln for ln in anon_lines if ln]
        anon_text = "\n".join(anon_lines).strip()

        n_pessoa = anon_text.count("[PESSOA]")
        n_cpf = anon_text.count("[CPF]")
        n_reg = anon_text.count("[REGISTRO]")
        n_email = anon_text.count("[EMAIL]")
        n_tel = anon_text.count("[TELEFONE]")

        marker_chars = (
            n_pessoa * len("[PESSOA]")
            + n_cpf * len("[CPF]")
            + n_reg * len("[REGISTRO]")
            + n_email * len("[EMAIL]")
            + n_tel * len("[TELEFONE]")
        )
        total_chars = max(1, len(anon_text))
        pii_ratio = marker_chars / total_chars
        non_pii_chars = len(re.sub(r"\[(?:PESSOA|CPF|EMAIL|TELEFONE|REGISTRO)\]", "", anon_text).strip())
        nominal_lines = sum(
            1 for ln in anon_lines if "[PESSOA]" in ln or "[CPF]" in ln or "[REGISTRO]" in ln
        )
        nominal_line_ratio = nominal_lines / max(1, len(anon_lines))

        counts["[PESSOA]"] += n_pessoa
        counts["[CPF]"] += n_cpf
        counts["[REGISTRO]"] += n_reg
        counts["[EMAIL]"] += n_email
        counts["[TELEFONE]"] += n_tel
        counts["total_cpfs_doc"] += n_cpf

        drop_reason = ""
        if n_cpf >= 3:
            drop_reason = "tabela_com_cpfs"
            counts["cpf_pages"] += 1
        elif n_cpf >= 1:
            counts["cpf_pages"] += 1

        if not drop_reason:
            if n_pessoa >= 12 and (pii_ratio >= 0.22 or nominal_line_ratio >= 0.35):
                drop_reason = "tabela_nominal_pessoas"
            elif n_reg >= 6 and n_pessoa >= 6:
                drop_reason = "listagem_registros_profissionais"
            elif (had_sei or EXPEDIENTE_RE.search(raw_text)) and pii_ratio >= 0.25 and non_pii_chars < 400:
                drop_reason = "pagina_expediente_ou_assinaturas"
            elif not anon_text:
                drop_reason = "vazia_pos_anonimizacao"

        page_rec = {
            "pagina": p["pagina"],
            "secao": p.get("secao", f"Página {p['pagina']}"),
            "origem_texto": p.get("origem_texto", "nativo"),
            "reparada_coluna": bool(p.get("reparada_coluna", False)),
            "text": anon_text,
            "pii_stats": {
                "n_pessoa": n_pessoa,
                "n_cpf": n_cpf,
                "n_reg": n_reg,
                "n_email": n_email,
                "n_tel": n_tel,
                "pii_ratio": round(pii_ratio, 3),
                "nominal_line_ratio": round(nominal_line_ratio, 3),
            },
        }
        if drop_reason:
            page_rec["motivo"] = drop_reason
            dropped_pages.append(page_rec)
        else:
            kept_pages.append(page_rec)

    return kept_pages, dropped_pages, counts


def _process_doc_worker(doc_obj: dict) -> dict:
    meta = doc_obj["meta"]
    pages = doc_obj["pages"]
    kept_pages, dropped_pages, counts = evaluate_and_anonymize_pages(pages, _NLP)
    return {
        "meta": meta,
        "kept_pages": kept_pages,
        "dropped_pages": dropped_pages,
        "counts": dict(counts),
        "total_in_pages": len(pages),
    }


def run(workers: int = 6) -> dict:
    """Executa Etapa 1 sobre tmp_etapa0.jsonl e grava tmp_etapa1.jsonl."""
    inp_path = OUT_ROOT / "tmp_etapa0.jsonl"
    out_path = OUT_ROOT / "tmp_etapa1.jsonl"
    out_part = out_path.with_name(out_path.name + ".part")
    drop_path = OUT_ROOT / "descartes_anonimizacao.jsonl"
    drop_part = drop_path.with_name(drop_path.name + ".part")

    stats = Counter()
    marker_totals = Counter()
    drop_reasons = Counter()

    with (
        inp_path.open("rb") as inp,
        out_part.open("w", encoding="utf-8", newline="\n") as out,
        drop_part.open("w", encoding="utf-8", newline="\n") as dlog,
        ProcessPoolExecutor(max_workers=workers, initializer=_init_worker) as pool,
    ):
        docs_iter = (json.loads(line) for line in inp)
        for idx, res in enumerate(pool.map(_process_doc_worker, docs_iter, chunksize=16), 1):
            meta = res["meta"]
            kept = res["kept_pages"]
            dropped = res["dropped_pages"]
            counts = res["counts"]
            total_pg = res["total_in_pages"]

            stats["docs_entrada"] += 1
            stats["paginas_entrada"] += total_pg
            for m in MARKERS[3:]:
                marker_totals[m] += counts.get(m, 0)

            for dp in dropped:
                drop_reasons[dp["motivo"]] += 1

            # Cascata documental: maioria nominal/PII ou lista com >=10 CPFs espalhados
            nominal_drops = [d for d in dropped if d["motivo"] != "vazia_pos_anonimizacao"]
            doc_cascade = False
            cascade_reason = ""
            if total_pg >= 3 and len(nominal_drops) / total_pg >= 0.65:
                doc_cascade = True
                cascade_reason = "descarte_doc_nominal_pii"
            elif counts.get("total_cpfs_doc", 0) >= 10 and counts.get("cpf_pages", 0) >= 3:
                doc_cascade = True
                cascade_reason = "descarte_doc_multi_cpfs"

            if doc_cascade:
                stats["docs_descartados_cascata"] += 1
                stats["paginas_descartadas"] += total_pg
                drop_reasons[cascade_reason] += len(kept)
                dlog.write(json.dumps({
                    "nivel": "documento",
                    "doc_id": meta["doc_id"],
                    "uf": meta["uf"],
                    "titulo": meta["titulo"],
                    "paginas_total": total_pg,
                    "paginas_nominais": len(nominal_drops),
                    "total_cpfs": counts.get("total_cpfs_doc", 0),
                    "motivo": cascade_reason,
                }, ensure_ascii=False) + "\n")
                continue

            # Grava descarte das páginas individuais removidas
            for dp in dropped:
                stats["paginas_descartadas"] += 1
                dlog.write(json.dumps({
                    "nivel": "pagina",
                    "doc_id": meta["doc_id"],
                    "uf": meta["uf"],
                    "titulo": meta["titulo"],
                    "pagina": dp["pagina"],
                    "motivo": dp["motivo"],
                    "pii_stats": dp["pii_stats"],
                    "trecho": dp["text"][:220],
                }, ensure_ascii=False) + "\n")

            if not kept:
                stats["docs_sem_paginas_apos_anon"] += 1
                continue

            stats["docs_mantidos"] += 1
            stats["paginas_mantidas"] += len(kept)
            out.write(json.dumps({"meta": meta, "pages": kept}, ensure_ascii=False) + "\n")

            if idx % 2000 == 0:
                print(
                    f"[Etapa 1] docs={idx:,} mantidos={stats['docs_mantidos']:,} "
                    f"pags_mantidas={stats['paginas_mantidas']:,} pags_descartadas={stats['paginas_descartadas']:,}",
                    flush=True,
                )

    os.replace(out_part, out_path)
    os.replace(drop_part, drop_path)

    result = {
        "stats": dict(stats),
        "marcadores": dict(marker_totals),
        "motivos_descarte": dict(drop_reasons),
    }
    write_json_atomic(OUT_ROOT / "estatisticas_etapa1.json", result)
    print(
        f"[Etapa 1] concluida: docs {stats['docs_entrada']:,} -> {stats['docs_mantidos']:,} | "
        f"pags {stats['paginas_entrada']:,} -> {stats['paginas_mantidas']:,} | "
        f"descartadas={stats['paginas_descartadas']:,} (cascata={stats['docs_descartados_cascata']:,})",
        flush=True,
    )
    return result

