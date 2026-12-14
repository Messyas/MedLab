"""Transferência retomável e extração streaming de XML/NXML para fragmentos por obra."""

import gzip
import hashlib
import json
import os
import re
import shutil
import tarfile
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import requests
from requests.adapters import HTTPAdapter

from nlm.classificacao import confirmar_relevancia_texto, resolver_idioma
from nlm.config import (
    DATA_DIR,
    DEFAULT_RESERVE_GIB,
    FRAGMENTS_DIR,
    MAX_RETRIES,
    REQUEST_TIMEOUT,
    TMP_DIR,
)
from nlm.estado import get_conn, update_pub

XML_LANG_ATTR = "{http://www.w3.org/XML/1998/namespace}lang"
XLINK_HREF_ATTR = "{http://www.w3.org/1999/xlink}href"

SKIP_CONTAINER_TAGS = {
    "ref-list",
    "toc",
    "ack",
    "fn-group",
    "table-wrap",
    "table",
    "fig-group",
    "fig",
    "tex-math",
    "math",
    "media",
    "graphic",
    "inline-graphic",
    "supplementary-material",
    "permissions",
}

INLINE_SKIP_TAGS = {
    "table-wrap",
    "table",
    "fig",
    "tex-math",
    "math",
    "alternatives",
    "graphic",
    "inline-graphic",
    "media",
}

URL_RE = re.compile(r"https?://[^\s<>)\"']+", re.IGNORECASE)
PII_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@(?!ncbi\.nlm\.nih\.gov\b|who\.int\b|nih\.gov\b)[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
PII_PHONE_RE = re.compile(r"(?<!\d)(?:\+\d{1,3}[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\d)")
BOILERPLATE_RE = re.compile(
    r"^(?:this page intentionally left blank|suggested citation\s*:|for more information,?\s+visit|"
    r"copyright\s+notice|all rights reserved)\b",
    re.IGNORECASE,
)


class DiskReserveError(RuntimeError):
    """Sinaliza que o espaço livre atingiu a reserva configurada."""


def local_tag(tag: str) -> str:
    if not tag:
        return ""
    if "}" in tag:
        return tag.rsplit("}", 1)[-1]
    return tag


def check_disk_reserve(reserve_gib: float = DEFAULT_RESERVE_GIB) -> float:
    """Retorna espaço livre em GiB e lança DiskReserveError se abaixo da reserva."""
    free_gib = shutil.disk_usage(DATA_DIR).free / (1024**3)
    if free_gib < reserve_gib:
        raise DiskReserveError(f"Espaço livre {free_gib:.2f} GiB abaixo da reserva de {reserve_gib:.2f} GiB.")
    return free_gib


def _clean_space(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _inline_text(elem: ET.Element) -> str:
    """Extrai texto inline preservando ordem, acentos, números e marcações sem duplicar filhos."""
    parts: list[str] = []
    if elem.text:
        parts.append(elem.text)
    for child in elem:
        ctag = local_tag(child.tag)
        if ctag not in INLINE_SKIP_TAGS:
            sub = _inline_text(child)
            if sub:
                parts.append(sub)
        if child.tail:
            parts.append(child.tail)
    return _clean_space("".join(parts))


def classify_license(license_text: str, urls: list[str], copyright_text: str = "", publisher: str = "") -> tuple[str, bool, str, str]:
    """Classifica licença em uma das categorias exigidas e retorna (categoria, elegivel_traducao, evidencia, url)."""
    joined = " | ".join(x for x in (license_text, copyright_text) if x).strip()
    low = joined.lower()
    url_str = "; ".join(dict.fromkeys(u.strip() for u in urls if u and u.strip()))
    u_low = url_str.lower()
    combo = f"{low} {u_low}"

    # Ordem importa: mais restritivas antes das mais permissivas
    if "cc0" in combo or "publicdomain/zero" in u_low or "creativecommons.org/publicdomain/zero" in u_low:
        return "CC0", True, joined[:380], url_str
    if "public domain" in low or "works of the united states government" in low or "u.s. government work" in low or "no copyright" in low or "not subject to copyright" in low or "17 u.s.c. 105" in low:
        return "Domínio público", True, joined[:380], url_str
    if "nationalarchives.gov.uk" in u_low or "non-commercial-government-licence" in u_low or "open government licence" in low or "crown copyright" in low:
        return "Outras licenças", False, joined[:380], url_str
    if "by-nc-nd" in u_low or "nc-nd" in low or "noncommercial-noderivs" in low or "non-commercial-noderivatives" in low or "no derivative" in low or "noderivatives" in low or "by-nd" in u_low or re.search(r"\bcc[\s-]*by[\s-]*nd\b", low):
        if "by-nc-nd" in u_low or "nc-nd" in low or "noncommercial-noderivs" in low:
            return "Outras licenças", False, f"[CC BY-NC-ND] {joined[:360]}", url_str
        return "CC BY-ND", False, joined[:380], url_str
    if "by-nc-sa" in u_low or "nc-sa" in low or "noncommercial-sharealike" in low or "non-commercial-sharealike" in low:
        return "CC BY-NC-SA", True, joined[:380], url_str
    if "by-nc" in u_low or re.search(r"\bcc[\s-]*by[\s-]*nc\b", low) or "noncommercial" in low or "non-commercial" in low:
        return "CC BY-NC", True, joined[:380], url_str
    if "by-sa" in u_low or re.search(r"\bcc[\s-]*by[\s-]*sa\b", low) or "sharealike" in low or "share-alike" in low:
        return "CC BY-SA", True, joined[:380], url_str
    if "creativecommons.org/licenses/by/" in u_low or re.search(r"\bcc[\s-]*by\b", low) or "creative commons attribution" in low:
        return "CC BY", True, joined[:380], url_str
    if joined or url_str:
        return "Outras licenças", False, joined[:380], url_str
    return "Licença desconhecida", False, "", ""


def _extract_permissions(meta_elem: ET.Element | None, publisher: str = "") -> tuple[str, bool, str, str]:
    """Extrai licença primária de <book-meta>, <book-part-meta> ou <article-meta> sem poluição de notas de terceiros."""
    if meta_elem is None:
        return "Licença desconhecida", False, "", ""
    lic_texts: list[str] = []
    cp_texts: list[str] = []
    declared_urls: list[str] = []
    inline_urls: list[str] = []

    for el in meta_elem.iter():
        t = local_tag(el.tag)
        if t == "permissions":
            for sub in el.iter():
                st = local_tag(sub.tag)
                if st == "license":
                    href = sub.attrib.get(XLINK_HREF_ATTR) or sub.attrib.get("href") or ""
                    if href:
                        declared_urls.append(href)
                    txt = _inline_text(sub)
                    if txt:
                        lic_texts.append(txt)
                    inline_urls.extend(URL_RE.findall(txt))
                elif st == "license-p":
                    txt = _inline_text(sub)
                    if txt and txt not in lic_texts:
                        lic_texts.append(txt)
                    inline_urls.extend(URL_RE.findall(txt))
                elif st == "license_ref":
                    href = _inline_text(sub) or sub.attrib.get(XLINK_HREF_ATTR) or ""
                    if href:
                        declared_urls.append(href)
                elif st == "copyright-statement":
                    txt = _inline_text(sub)
                    if txt:
                        cp_texts.append(txt)
                elif st in ("ext-link", "uri"):
                    href = sub.attrib.get(XLINK_HREF_ATTR) or _inline_text(sub)
                    if href and href.startswith("http"):
                        inline_urls.append(href)
        elif t == "license" and not lic_texts:
            href = el.attrib.get(XLINK_HREF_ATTR) or ""
            if href:
                declared_urls.append(href)
            txt = _inline_text(el)
            if txt:
                lic_texts.append(txt)
            inline_urls.extend(URL_RE.findall(txt))

    # Se não há texto de licença nem URL de licença (apenas copyright-statement genérico sem declaração de direitos),
    # trata como desconhecida no capítulo para poder herdar a licença explícita de <book-meta>.
    lic_joined = " ".join(dict.fromkeys(lic_texts))
    cp_joined = " ".join(dict.fromkeys(cp_texts))
    if not lic_joined and not declared_urls:
        # Só classifica a partir do copyright se ele declarar explicitamente domínio público ou CC
        cp_low = cp_joined.lower()
        if any(k in cp_low for k in ("public domain", "creativecommons", "cc by", "cc0", "17 u.s.c.", "government work")):
            return classify_license("", inline_urls, cp_joined, publisher)
        return "Licença desconhecida", False, "", ""

    # Se há URL explícito em <license xlink:href=...> ou <ali:license_ref>, usa-o prioritariamente
    # para evitar falso positivo com links de exceções de terceiros no rodapé de license-p.
    if declared_urls:
        cat_d, elig_d, _, _ = classify_license("", declared_urls, "", publisher)
        if cat_d != "Licença desconhecida":
            return cat_d, elig_d, (lic_joined or cp_joined)[:380], "; ".join(dict.fromkeys(declared_urls))

    # Caso contrário, prioriza a primeira sentença de license-p + primeiro URL citado antes de exceções "third party/except"
    first_sentence = re.split(r"(?:except where|third[- ]party|note that separate)", lic_joined, maxsplit=1, flags=re.IGNORECASE)[0]
    first_urls = URL_RE.findall(first_sentence) or inline_urls[:1]
    return classify_license(first_sentence, first_urls, cp_joined, publisher)


def _extract_ids(meta_elem: ET.Element | None) -> dict[str, str]:
    out = {"doi": "", "pmid": "", "pmcid": "", "isbn": ""}
    if meta_elem is None:
        return out
    for el in meta_elem.iter():
        t = local_tag(el.tag)
        if t in ("book-id", "article-id"):
            kind = (el.attrib.get("pub-id-type") or el.attrib.get("book-id-type") or "").lower()
            val = _inline_text(el)
            if not val:
                continue
            if kind == "doi" and not out["doi"]:
                out["doi"] = val
            elif kind == "pmid" and not out["pmid"]:
                out["pmid"] = val
            elif kind in ("pmcid", "pmc") and not out["pmcid"]:
                out["pmcid"] = val
        elif t == "isbn" and not out["isbn"]:
            val = _inline_text(el)
            if val:
                out["isbn"] = val
    return out


def _walk_sections(
    container: ET.Element,
    section_path: list[str],
    out_sections: list[tuple[str, list[str]]],
    current_paras: list[str],
) -> None:
    """Percorre seções preservando ordem e sem duplicar nós pai e filho."""
    sec_title = ""
    local_paras: list[str] = []

    for child in container:
        tag = local_tag(child.tag)
        if tag in SKIP_CONTAINER_TAGS:
            continue
        if tag == "title" and not sec_title:
            sec_title = _inline_text(child)
            continue
        if tag in ("subtitle",):
            st = _inline_text(child)
            if st and st != sec_title:
                local_paras.append(st)
        elif tag == "p":
            ptxt = _inline_text(child)
            if ptxt:
                local_paras.append(ptxt)
        elif tag in ("list", "def-list"):
            for li in child:
                ltag = local_tag(li.tag)
                if ltag == "list-item":
                    # Verifica se tem <p> filho; se não tiver, extrai inline direto
                    has_p = any(local_tag(g.tag) == "p" for g in li)
                    if has_p:
                        for g in li:
                            if local_tag(g.tag) == "p":
                                ptxt = _inline_text(g)
                                if ptxt:
                                    local_paras.append(f"- {ptxt}")
                    else:
                        ptxt = _inline_text(li)
                        if ptxt:
                            local_paras.append(f"- {ptxt}")
                elif ltag == "def-item":
                    term_t = ""
                    def_t = ""
                    for g in li:
                        gt = local_tag(g.tag)
                        if gt == "term":
                            term_t = _inline_text(g)
                        elif gt == "def":
                            def_t = _inline_text(g)
                    line = f"{term_t}: {def_t}".strip(": ")
                    if line:
                        local_paras.append(line)
        elif tag in ("disp-quote", "boxed-text"):
            sub_title = ""
            sub_paras: list[str] = []
            for g in child:
                gt = local_tag(g.tag)
                if gt == "title" and not sub_title:
                    sub_title = _inline_text(g)
                elif gt == "p":
                    pt = _inline_text(g)
                    if pt:
                        sub_paras.append(pt)
                elif gt == "sec":
                    _walk_sections(g, section_path + ([sec_title] if sec_title else []), out_sections, local_paras)
            if sub_title and sub_paras:
                local_paras.append(f"{sub_title}: " + " ".join(sub_paras))
            elif sub_paras:
                local_paras.extend(sub_paras)
        elif tag == "sec":
            # Fecha parágrafos acumulados antes da subseção
            if local_paras:
                title_full = " > ".join(section_path + ([sec_title] if sec_title else [])) or "Introdução"
                out_sections.append((title_full, list(local_paras)))
                local_paras.clear()
            next_path = section_path + ([sec_title] if sec_title else [])
            _walk_sections(child, next_path, out_sections, local_paras)
        elif tag in ("book-part", "body", "named-book-part-body", "front-matter", "app-group", "app"):
            if local_paras:
                title_full = " > ".join(section_path + ([sec_title] if sec_title else [])) or "Introdução"
                out_sections.append((title_full, list(local_paras)))
                local_paras.clear()
            next_path = section_path + ([sec_title] if sec_title else [])
            _walk_sections(child, next_path, out_sections, local_paras)

    if local_paras:
        title_full = " > ".join(section_path + ([sec_title] if sec_title else [])) or "Corpo principal"
        out_sections.append((title_full, list(local_paras)))


def _assess_section_quality(text: str, sec_title: str) -> tuple[str, str]:
    """Classifica qualidade da seção em ('ok' | 'revisao' | 'descarte', motivo)."""
    if len(text) < 40:
        return "descarte", "texto_muito_curto"
    if BOILERPLATE_RE.search(text):
        return "descarte", "boilerplate_editorial"
    # Muitos caracteres de substituição Unicode ou de controle
    bad_chars = sum(1 for ch in text if ch == "\ufffd" or (ord(ch) < 32 and ch not in "\n\t\r"))
    if bad_chars >= 3 or (len(text) > 0 and bad_chars / len(text) > 0.02):
        return "revisao", "caracteres_invalidos"
    if re.search(r"^[.\-_=*\d\s/]+$", text):
        return "descarte", "sem_conteudo_textual"
    # Possíveis dados pessoais (emails pessoais não institucionais ou telefones pessoais em formulário)
    if PII_EMAIL_RE.search(text) or (PII_PHONE_RE.search(text) and any(k in text.lower() for k in ("patient name", "home address", "date of birth", "social security"))):
        return "revisao", "possivel_pii_detectado"
    low_t = (sec_title or "").lower()
    if any(k in low_t for k in ("suggested citation", "publication details", "copyright notice", "about the author")):
        return "descarte", "secao_administrativa"
    # Texto parece truncado no meio sem pontuação em bloco grande
    if len(text) > 300 and text[-1].isalnum() and text.endswith((" and", " or", " of", " the", " to", " in")):
        return "revisao", "texto_aparentemente_truncado"
    return "ok", "aprovado"


def _extract_meta_title_and_abstract(meta_elem: ET.Element | None) -> tuple[str, list[str]]:
    title = ""
    abstract_paras: list[str] = []
    if meta_elem is None:
        return title, abstract_paras
    for msub in meta_elem:
        mst = local_tag(msub.tag)
        if mst in ("title-group", "book-title-group") and not title:
            for tsub in msub:
                if local_tag(tsub.tag) in ("article-title", "book-title", "title") and not title:
                    title = _inline_text(tsub)
        elif mst == "abstract":
            ab_secs: list[tuple[str, list[str]]] = []
            _walk_sections(msub, ["Resumo"], ab_secs, [])
            for _, ps in ab_secs:
                abstract_paras.extend(ps)
    return title, abstract_paras


def _extract_book_part_node(
    bp: ET.Element,
    *,
    member_name: str,
    fallback_title: str,
    fallback_publisher: str,
    parent_lic: tuple[str, bool, str, str],
    parent_lang: str,
    out_chapters: list[dict[str, Any]],
) -> None:
    """Extrai conteúdo de um nó <book-part>, <book-app> ou <front-matter-part> e subcapítulos sem duplicar."""
    bp_tag = local_tag(bp.tag)
    ctype = (bp.attrib.get("content-type") or "").lower()
    if ctype in ("toc", "acknowledgments", "acknowledgements") or Path(member_name).stem.lower().startswith("ack"):
        return

    bp_meta = None
    bp_title = ""
    bp_lang = bp.attrib.get(XML_LANG_ATTR) or bp.attrib.get("lang") or parent_lang
    bp_abstract: list[str] = []
    bp_sections: list[tuple[str, list[str]]] = []
    child_parts: list[ET.Element] = []

    for sub in bp:
        st = local_tag(sub.tag)
        if st in SKIP_CONTAINER_TAGS:
            continue
        if st in ("book-part-meta", "article-meta"):
            bp_meta = sub
            t, ab = _extract_meta_title_and_abstract(sub)
            if t and not bp_title:
                bp_title = t
            bp_abstract.extend(ab)
        elif st == "title-group" and not bp_title:
            for tsub in sub:
                if local_tag(tsub.tag) == "title" and not bp_title:
                    bp_title = _inline_text(tsub)
        elif st == "title" and not bp_title:
            bp_title = _inline_text(sub)
        elif st in ("body", "named-book-part-body", "front-matter"):
            # Se houver sub <book-part> dentro de body/named-book-part-body, separa os diretos dos aninhados
            has_sub_bp = any(local_tag(g.tag) == "book-part" for g in sub)
            if has_sub_bp and st != "front-matter":
                for g in sub:
                    gt = local_tag(g.tag)
                    if gt == "book-part":
                        child_parts.append(g)
                    elif gt not in SKIP_CONTAINER_TAGS:
                        if gt == "sec":
                            _walk_sections(g, [], bp_sections, [])
                        elif gt == "p":
                            pt = _inline_text(g)
                            if pt:
                                bp_sections.append((bp_title or "Introdução", [pt]))
            else:
                _walk_sections(sub, [], bp_sections, [])
        elif st == "back":
            for bsub in sub:
                bt = local_tag(bsub.tag)
                if bt in ("app-group", "app", "glossary"):
                    _walk_sections(bsub, ["Apêndice" if bt != "glossary" else "Glossário"], bp_sections, [])
        elif st == "sec":
            _walk_sections(sub, [], bp_sections, [])
        elif st == "p":
            pt = _inline_text(sub)
            if pt:
                bp_sections.append((bp_title or fallback_title or bp_tag, [pt]))
        elif st in ("book-part", "book-app", "front-matter-part"):
            child_parts.append(sub)

    bp_lic = _extract_permissions(bp_meta, fallback_publisher)
    if bp_lic[0] == "Licença desconhecida":
        bp_lic = parent_lic
    bp_ids = _extract_ids(bp_meta)

    if bp_sections or bp_abstract:
        out_chapters.append(
            {
                "capitulo": bp_title or fallback_title or Path(member_name).stem,
                "member": member_name,
                "xml_lang": bp_lang,
                "licenca": bp_lic,
                "ids": bp_ids,
                "abstract": "\n".join(bp_abstract),
                "sections": bp_sections,
            }
        )

    for cp in child_parts:
        _extract_book_part_node(
            cp,
            member_name=member_name,
            fallback_title=bp_title or fallback_title,
            fallback_publisher=fallback_publisher,
            parent_lic=bp_lic,
            parent_lang=bp_lang,
            out_chapters=out_chapters,
        )


def parse_xml_member(xml_bytes: bytes, member_name: str, fallback_title: str, fallback_publisher: str) -> dict[str, Any]:
    """Faz parsing de um membro XML/NXML BITS ou JATS retornando capítulos, seções, resumo e licenças."""
    root = ET.fromstring(xml_bytes)
    root_tag = local_tag(root.tag)
    root_lang = root.attrib.get(XML_LANG_ATTR) or root.attrib.get("lang") or ""

    book_meta = None
    article_meta = None
    for child in root:
        ct = local_tag(child.tag)
        if ct == "book-meta":
            book_meta = child
        elif ct in ("article-meta", "front"):
            if ct == "front":
                for sub in child:
                    if local_tag(sub.tag) == "article-meta":
                        article_meta = sub
            else:
                article_meta = child

    top_meta = book_meta if book_meta is not None else article_meta
    top_ids = _extract_ids(top_meta)
    top_lic = _extract_permissions(top_meta, fallback_publisher)
    top_title, abstracts = _extract_meta_title_and_abstract(top_meta)

    chapters: list[dict[str, Any]] = []

    if root_tag == "book-part":
        _extract_book_part_node(
            root,
            member_name=member_name,
            fallback_title=fallback_title,
            fallback_publisher=fallback_publisher,
            parent_lic=top_lic,
            parent_lang=root_lang,
            out_chapters=chapters,
        )
    elif root_tag == "book-part-wrapper":
        for child in root:
            ct = local_tag(child.tag)
            if ct in ("book-part", "book-app", "front-matter-part"):
                _extract_book_part_node(
                    child,
                    member_name=member_name,
                    fallback_title=top_title or fallback_title,
                    fallback_publisher=fallback_publisher,
                    parent_lic=top_lic,
                    parent_lang=root_lang,
                    out_chapters=chapters,
                )
        # Se era TOC.nxml apenas com abstract em book-meta (sem capítulos dentro deste arquivo), guarda o resumo
        if not chapters and abstracts:
            chapters.append(
                {
                    "capitulo": top_title or fallback_title or Path(member_name).stem,
                    "member": member_name,
                    "xml_lang": root_lang,
                    "licenca": top_lic,
                    "ids": top_ids,
                    "abstract": "\n".join(abstracts),
                    "sections": [("Resumo", abstracts)],
                }
            )
    elif root_tag == "book":
        for child in root:
            ct = local_tag(child.tag)
            if ct == "front-matter":
                for fsub in child:
                    if local_tag(fsub.tag) in ("front-matter-part", "preface", "dedication"):
                        _extract_book_part_node(
                            fsub,
                            member_name=member_name,
                            fallback_title=top_title or fallback_title,
                            fallback_publisher=fallback_publisher,
                            parent_lic=top_lic,
                            parent_lang=root_lang,
                            out_chapters=chapters,
                        )
            elif ct == "book-body":
                secs_direct: list[tuple[str, list[str]]] = []
                for bsub in child:
                    bt = local_tag(bsub.tag)
                    if bt in ("book-part", "book-app"):
                        _extract_book_part_node(
                            bsub,
                            member_name=member_name,
                            fallback_title=top_title or fallback_title,
                            fallback_publisher=fallback_publisher,
                            parent_lic=top_lic,
                            parent_lang=root_lang,
                            out_chapters=chapters,
                        )
                    elif bt == "sec":
                        _walk_sections(bsub, [], secs_direct, [])
                if secs_direct:
                    chapters.append(
                        {
                            "capitulo": top_title or fallback_title or Path(member_name).stem,
                            "member": member_name,
                            "xml_lang": root_lang,
                            "licenca": top_lic,
                            "ids": top_ids,
                            "abstract": "\n".join(abstracts),
                            "sections": secs_direct,
                        }
                    )
            elif ct == "book-back":
                for ksub in child:
                    if local_tag(ksub.tag) in ("book-app-group", "app-group"):
                        for app in ksub:
                            if local_tag(app.tag) in ("book-app", "app"):
                                _extract_book_part_node(
                                    app,
                                    member_name=member_name,
                                    fallback_title=top_title or fallback_title,
                                    fallback_publisher=fallback_publisher,
                                    parent_lic=top_lic,
                                    parent_lang=root_lang,
                                    out_chapters=chapters,
                                )
        if not chapters and abstracts:
            chapters.append(
                {
                    "capitulo": top_title or fallback_title or Path(member_name).stem,
                    "member": member_name,
                    "xml_lang": root_lang,
                    "licenca": top_lic,
                    "ids": top_ids,
                    "abstract": "\n".join(abstracts),
                    "sections": [("Resumo", abstracts)],
                }
            )
    else:
        # <article> ou estrutura genérica
        secs: list[tuple[str, list[str]]] = []
        if abstracts:
            secs.append(("Resumo", abstracts))
        for el in root:
            et = local_tag(el.tag)
            if et in ("body", "book-body", "named-book-part-body"):
                _walk_sections(el, [], secs, [])
            elif et == "back":
                for bsub in el:
                    if local_tag(bsub.tag) in ("app-group", "app"):
                        _walk_sections(bsub, ["Apêndice"], secs, [])
        if secs:
            chapters.append(
                {
                    "capitulo": top_title or fallback_title or Path(member_name).stem,
                    "member": member_name,
                    "xml_lang": root_lang,
                    "licenca": top_lic,
                    "ids": top_ids,
                    "abstract": "\n".join(abstracts),
                    "sections": secs,
                }
            )

    return {
        "root_tag": root_tag,
        "xml_lang": root_lang,
        "top_ids": top_ids,
        "top_lic": top_lic,
        "abstracts": "\n".join(abstracts),
        "chapters": chapters,
    }


_TLS = threading.local()


def _get_session() -> requests.Session:
    sess = getattr(_TLS, "session", None)
    if sess is None:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=8, pool_maxsize=8)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        _TLS.session = sess
    return sess


def download_package(url: str, dest_tar: Path, *, max_retries: int = MAX_RETRIES, timeout: int = REQUEST_TIMEOUT) -> tuple[str, int]:
    """Baixa .tar.gz em streaming com cálculo SHA-256, backoff e respeito a Retry-After."""
    dest_tar.parent.mkdir(parents=True, exist_ok=True)
    part = dest_tar.with_suffix(".tar.gz.part")
    sess = _get_session()

    last_exc: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            h = hashlib.sha256()
            n_bytes = 0
            with sess.get(url, stream=True, timeout=timeout) as r:
                if r.status_code in (429, 503):
                    ra = r.headers.get("Retry-After")
                    wait_s = min(60.0, float(ra)) if ra and ra.isdigit() else float(2**attempt * 2)
                    time.sleep(wait_s)
                    r.raise_for_status()
                r.raise_for_status()
                with part.open("wb") as f:
                    for chunk in r.iter_content(chunk_size=262144):
                        if chunk:
                            f.write(chunk)
                            h.update(chunk)
                            n_bytes += len(chunk)
            if n_bytes == 0:
                raise RuntimeError("Arquivo baixado vazio (0 bytes).")
            part.replace(dest_tar)
            return h.hexdigest(), n_bytes
        except Exception as exc:
            last_exc = exc
            if part.exists():
                part.unlink(missing_ok=True)
            if attempt < max_retries:
                time.sleep(min(30.0, 2.0**attempt))
    assert last_exc is not None
    raise last_exc


def extract_tar_to_fragment(
    tar_path: Path,
    pub_row: dict[str, Any],
    frag_path: Path,
) -> dict[str, Any]:
    """Lê membros XML regulares diretamente do TAR.GZ e grava fragmento comprimido atomicamente."""
    nbk = pub_row["nbk"]
    lote = pub_row["lote"]
    titulo = pub_row["titulo"]
    editora = pub_row["editora"]
    ano = pub_row["ano"]
    last_updated = pub_row["last_updated"]

    frag_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_frag = frag_path.parent / f"{frag_path.name}.part"

    n_xml = 0
    n_chapters = 0
    n_sections = 0
    n_valid = 0
    n_rev = 0
    n_disc = 0
    n_words = 0

    xml_errors: list[str] = []
    chap_lics: list[tuple[str, bool, str, str]] = []
    agg_ids = {"doi": "", "pmid": "", "pmcid": "", "isbn": ""}
    sec_titles_sample: list[str] = []
    abstracts_sample: list[str] = []
    lang_votes: list[tuple[str, str]] = []
    seen_chap_sec_text: set[str] = set()

    with tarfile.open(tar_path, "r|gz") as tf, gzip.open(tmp_frag, "wt", encoding="utf-8", compresslevel=6) as out_gz:
        for mem in tf:
            if not mem.isfile():
                continue
            if ".." in Path(mem.name).parts or not mem.name.lower().endswith((".nxml", ".xml")):
                continue
            n_xml += 1
            fobj = tf.extractfile(mem)
            if fobj is None:
                continue
            raw_xml = fobj.read()
            try:
                parsed = parse_xml_member(raw_xml, mem.name, titulo, editora)
            except Exception as exc:
                xml_errors.append(f"{mem.name}: {exc}")
                continue

            for k in agg_ids:
                if not agg_ids[k] and parsed["top_ids"].get(k):
                    agg_ids[k] = parsed["top_ids"][k]

            if parsed["abstracts"] and len(abstracts_sample) < 3:
                abstracts_sample.append(parsed["abstracts"][:1000])

            for ch in parsed["chapters"]:
                if not ch["sections"] and not ch["abstract"]:
                    continue
                n_chapters += 1
                ch_lic = ch["licenca"]
                if ch_lic[0] != "Licença desconhecida":
                    chap_lics.append(ch_lic)
                for k in agg_ids:
                    if not agg_ids[k] and ch["ids"].get(k):
                        agg_ids[k] = ch["ids"][k]

                sections_list = list(ch["sections"])
                if ch["abstract"] and not any(s[0] == "Resumo" for s in sections_list):
                    sections_list.insert(0, ("Resumo", [ch["abstract"]]))

                for sec_idx, (sec_title, paras) in enumerate(sections_list, start=1):
                    text = "\n\n".join(p for p in paras if p.strip()).strip()
                    if not text:
                        continue
                    # Evita repetição literal entre book.xml agregado e arquivos de capítulo dentro do mesmo pacote
                    h_dup = hashlib.blake2b(f"{ch['capitulo']}||{sec_title}||{text}".encode("utf-8"), digest_size=16).hexdigest()
                    if h_dup in seen_chap_sec_text:
                        continue
                    seen_chap_sec_text.add(h_dup)

                    n_sections += 1
                    if len(sec_titles_sample) < 50:
                        sec_titles_sample.append(sec_title)
                    if len(lang_votes) < 20:
                        lang_votes.append((ch["xml_lang"], text))

                    q_status, q_reason = _assess_section_quality(text, sec_title)
                    if q_status == "ok":
                        n_valid += 1
                        n_words += len(text.split())
                    elif q_status == "revisao":
                        n_rev += 1
                        n_words += len(text.split())
                    else:
                        n_disc += 1

                    rec = {
                        "nbk": nbk,
                        "last_updated": last_updated,
                        "lote": lote,
                        "titulo": titulo,
                        "editora": editora,
                        "ano": ano,
                        "arquivo_interno": mem.name,
                        "capitulo": ch["capitulo"],
                        "secao": sec_title,
                        "secao_idx": sec_idx,
                        "xml_lang": ch["xml_lang"],
                        "licenca_categoria": ch_lic[0],
                        "elegivel_traducao_cap": ch_lic[1],
                        "licenca_evidencia": ch_lic[2],
                        "licenca_url": ch_lic[3],
                        "qualidade": q_status,
                        "motivo_qualidade": q_reason,
                        "text": text,
                    }
                    out_gz.write(json.dumps(rec, ensure_ascii=False) + "\n")

    if n_sections == 0:
        tmp_frag.unlink(missing_ok=True)
        return {
            "estado_extracao": "sem_xml_aproveitavel",
            "n_xml": n_xml,
            "n_capitulos": 0,
            "n_secoes": 0,
            "erro": "; ".join(xml_errors[:3]) if xml_errors else "Nenhum parágrafo aproveitável em XML.",
        }

    # Valida leitura básica do arquivo gzip antes do replace atômico
    with gzip.open(tmp_frag, "rt", encoding="utf-8") as vf:
        _ = vf.readline()
    tmp_frag.replace(frag_path)

    # Consolida licença da obra e verifica conflitos entre capítulos
    unique_cats = {c[0] for c in chap_lics}
    lic_conflito = 1 if len(unique_cats) > 1 else 0
    if not chap_lics:
        final_lic = ("Licença desconhecida", False, "", "")
    elif lic_conflito:
        # Mantém categoria mais restritiva ou marca conflito para revisão
        ev_sample = " || ".join(dict.fromkeys(f"{c[0]}: {c[2][:120]}" for c in chap_lics[:3]))
        urls_sample = "; ".join(dict.fromkeys(c[3] for c in chap_lics if c[3]))
        all_elig = all(c[1] for c in chap_lics)
        final_lic = (chap_lics[0][0], all_elig, ev_sample[:380], urls_sample[:300])
    else:
        final_lic = chap_lics[0]

    # Resolve idioma usando texto agregado dos primeiros blocos
    sample_lang_txt = "\n".join(x[1] for x in lang_votes[:8])
    declared_lang = next((x[0] for x in lang_votes if x[0]), "")
    idioma, idioma_origem = resolver_idioma(declared_lang, sample_lang_txt)

    # Confirma relevância temática pós-extração
    est_sel, esp, temas, motivo_sel = confirmar_relevancia_texto(
        titulo,
        editora,
        "\n".join(abstracts_sample),
        sec_titles_sample,
        lote,
    )

    return {
        "estado_extracao": "concluido" if not xml_errors else "concluido_com_avisos",
        "estado_licenca": "conflito_para_revisao" if lic_conflito else ("identificada" if final_lic[0] != "Licença desconhecida" else "desconhecida"),
        "estado_selecao": est_sel,
        "especialidade": esp,
        "temas_json": json.dumps(temas, ensure_ascii=False),
        "motivo_selecao": motivo_sel,
        "n_xml": n_xml,
        "n_capitulos": n_chapters,
        "n_secoes": n_sections,
        "n_secoes_validas": n_valid,
        "n_secoes_revisao": n_rev,
        "n_secoes_descartadas": n_disc,
        "n_palavras": n_words,
        "idioma": idioma,
        "idioma_origem": idioma_origem,
        "licenca_categoria": final_lic[0],
        "licenca_evidencia": final_lic[2],
        "licenca_url": final_lic[3],
        "elegivel_traducao": 1 if (final_lic[1] and not lic_conflito) else 0,
        "licenca_conflito": lic_conflito,
        "doi": agg_ids["doi"],
        "pmid": agg_ids["pmid"],
        "pmcid": agg_ids["pmcid"],
        "isbn": agg_ids["isbn"],
        "fragmento_path": str(frag_path),
        "erro": "; ".join(xml_errors[:3]) if xml_errors else "",
    }


def process_publication(pub_row: dict[str, Any], *, keep_tar: bool = False, reserve_gib: float = DEFAULT_RESERVE_GIB) -> dict[str, Any]:
    """Executa download (ou reuso) + extração streaming + gravação atômica de uma publicação."""
    nbk = pub_row["nbk"]
    url = pub_row["url"]
    frag_path = FRAGMENTS_DIR / f"{nbk}.jsonl.gz"
    tar_path = TMP_DIR / f"{nbk}.tar.gz"
    t0 = time.perf_counter()

    # Reaproveita fragmento já válido quando retomando
    if pub_row["estado_extracao"] in ("concluido", "concluido_com_avisos") and frag_path.is_file() and frag_path.stat().st_size > 0:
        return {"nbk": nbk, "reutilizado": True, "bytes_tar": pub_row.get("bytes_tar", 0)}

    created_tar_here = False
    try:
        sha_tar = pub_row.get("sha256_tar") or ""
        bytes_tar = int(pub_row.get("bytes_tar") or 0)
        if tar_path.is_file() and tar_path.stat().st_size > 0:
            if not sha_tar:
                h_loc = hashlib.sha256()
                with tar_path.open("rb") as f_loc:
                    while chunk := f_loc.read(1048576):
                        h_loc.update(chunk)
                sha_tar = h_loc.hexdigest()
                bytes_tar = tar_path.stat().st_size
        else:
            check_disk_reserve(reserve_gib)
            sha_tar, bytes_tar = download_package(url, tar_path)
            created_tar_here = True

        ext = extract_tar_to_fragment(tar_path, pub_row, frag_path)
        dt = round(time.perf_counter() - t0, 3)

        fields = {
            "estado_transferencia": "concluido",
            "sha256_tar": sha_tar,
            "bytes_tar": bytes_tar,
            "duracao_s": dt,
            "tentativas": int(pub_row.get("tentativas") or 0) + 1,
            **ext,
        }
        # Remove .tar.gz temporário após confirmar sucesso da extração
        if not keep_tar and tar_path.exists():
            tar_path.unlink(missing_ok=True)
        return {"nbk": nbk, "reutilizado": False, "bytes_tar": bytes_tar if created_tar_here else 0, "fields": fields}
    except DiskReserveError:
        raise
    except Exception as exc:
        dt = round(time.perf_counter() - t0, 3)
        if created_tar_here and tar_path.exists():
            # Se extração falhou depois de baixar, podemos remover tar corrompido
            if isinstance(exc, tarfile.TarError):
                tar_path.unlink(missing_ok=True)
        return {
            "nbk": nbk,
            "reutilizado": False,
            "bytes_tar": 0,
            "fields": {
                "estado_transferencia": "falha" if not created_tar_here else "concluido",
                "estado_extracao": "falha",
                "duracao_s": dt,
                "tentativas": int(pub_row.get("tentativas") or 0) + 1,
                "erro": str(exc)[:500],
            },
        }


def run_batch_extraction(
    pubs: list[dict[str, Any]],
    *,
    workers: int = 2,
    keep_tar: bool = False,
    reserve_gib: float = DEFAULT_RESERVE_GIB,
    label: str = "lote",
) -> dict[str, Any]:
    """Processa lista de publicações em lotes concorrentes, persistindo no SQLite a cada obra concluída."""
    reused = 0
    ok = 0
    no_xml = 0
    failed = 0
    bytes_dl = 0
    disk_stopped = False

    pending: list[dict[str, Any]] = []
    for p in pubs:
        frag = FRAGMENTS_DIR / f"{p['nbk']}.jsonl.gz"
        if p["estado_extracao"] in ("concluido", "concluido_com_avisos") and frag.is_file() and frag.stat().st_size > 0:
            reused += 1
        elif p["estado_extracao"] == "sem_xml_aproveitavel":
            reused += 1
        else:
            pending.append(p)

    if not pending:
        return {"reutilizados": reused, "ok": 0, "sem_xml": 0, "falhas": 0, "bytes_transferidos": 0, "disco_limite": False}

    with get_conn() as conn:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
            future_map = {}
            for p in pending:
                fut = ex.submit(process_publication, p, keep_tar=keep_tar, reserve_gib=reserve_gib)
                future_map[fut] = p

            done_cnt = 0
            for fut in as_completed(future_map):
                p = future_map[fut]
                done_cnt += 1
                try:
                    res = fut.result()
                except DiskReserveError as de:
                    disk_stopped = True
                    print(f"[{label}] Reserva de disco atingida: {de}", flush=True)
                    for pending_fut in future_map:
                        pending_fut.cancel()
                    break

                if res.get("reutilizado"):
                    reused += 1
                    continue
                fields = res["fields"]
                bytes_dl += int(res.get("bytes_tar") or 0)
                update_pub(conn, p["nbk"], p["last_updated"], **fields)
                if done_cnt % 10 == 0 or done_cnt == len(pending):
                    conn.commit()
                st = fields.get("estado_extracao")
                if st in ("concluido", "concluido_com_avisos"):
                    ok += 1
                elif st == "sem_xml_aproveitavel":
                    no_xml += 1
                else:
                    failed += 1
        conn.commit()

    return {
        "reutilizados": reused,
        "ok": ok,
        "sem_xml": no_xml,
        "falhas": failed,
        "bytes_transferidos": bytes_dl,
        "disco_limite": disk_stopped,
    }

