"""Descoberta multirrota de documentos clínicos e farmacêuticos nas SES."""

import html
import json
import re
from collections import deque
from urllib.parse import quote_plus, urljoin, urlparse

from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
import warnings

from ses.classify import (
    CLINICAL_TITLE_RE,
    NOISE_TITLE_RE,
    REPETITIVE_SITREP_TITLE_RE,
    REPETITIVE_SITREP_URL_RE,
    classify_origin,
    classify_type,
    extract_edition,
    extract_parent_relation,
    extract_publication_date,
    extract_usage_evidence,
    is_candidate_relevant,
)
from ses.config import (
    DOC_EXTENSIONS,
    EXCLUDE_URL_PATTERNS,
    NAV_KEYWORDS,
    SEARCH_TERMS,
    UF_PORTALS,
)
from ses.http_client import PoliteHttpClient
from ses.state import StateStore, canonicalize_url

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

ATTACHMENT_URL_RE = re.compile(
    r"(?i)(?:\.(?:pdf|docx?|odt|epub|rtf|txt|zip)(?:$|[?#])|"
    r"@@display-file|@@download|/documents?/\d+|/documents?/d/|"
    r"/download(?:$|[/?])|pub\.do\?action=d|action=download|"
    r"wpfb_dl=|wpdmdl=|file_id=|id_arquivo=|baixar|"
    r"drive\.google\.com/(?:file/d/|uc\?|open\?)|docs\.google\.com/(?:document|spreadsheets)/)"
)

PAGINATION_RE = re.compile(
    r"(?i)(?:[?&](?:page|pagina|pag|p|start|offset|cur)=\d+|/page/\d+/?$)"
)

JS_SHELL_RE = re.compile(
    r"(?i)(?:<div[^>]+id=[\"'](?:root|app|__next)[\"']|ng-app|data-reactroot|window\.__INITIAL_STATE__)"
)

USAGE_LINK_RE = re.compile(
    r"(?i)(?:termos?\s+de\s+uso|pol[ií]tica\s+de\s+privacidade|licen[çc]a|acesso\s+[àa]\s+informa[çc][aã]o|lai\b|direitos\s+autorais)"
)


MEDIA_OR_ASSET_RE = re.compile(
    r"(?i)\.(?:mp4|mp3|avi|mov|wmv|flv|mkv|jpg|jpeg|png|gif|svg|webp|ico|css|js|woff2?|ttf|eot)(?:$|[?#])"
)

DAILY_BULLETIN_PDF_RE = re.compile(
    r"(?i)/(?:covid|dengue|srag|boletim[-_]?diario)\d{6,8}\.pdf(?:$|[?#])"
)

HTML_NON_DOC_URL_RE = re.compile(
    r"(?i)(?:/noticias?/|/servicos?/|/locais-de-vacinacao|/eventos?/|/galeria|/midia|/imprensa)"
)


def is_excluded_url(url: str) -> bool:
    p = urlparse(url)
    if p.scheme not in ("http", "https") or "." not in p.netloc:
        return True
    low = url.lower()
    if MEDIA_OR_ASSET_RE.search(low) or DAILY_BULLETIN_PDF_RE.search(p.path) or REPETITIVE_SITREP_URL_RE.search(low):
        return True
    if any(k in low for k in ("transparencia_passiva", "como_pedir_uma_informacao", "manual_de_visitantes", "carta_de_servicos", "modelo_de_plano_de_trabalho", "carta-de-ciencia")):
        return True
    return any(pat in low for pat in EXCLUDE_URL_PATTERNS)


def is_substantive_clinical_html(url: str, title: str, body_text: str) -> bool:
    if not body_text or PAGINATION_RE.search(url) or HTML_NON_DOC_URL_RE.search(url):
        return False
    if NOISE_TITLE_RE.search(title) or NOISE_TITLE_RE.search(url):
        return False
    low_t = (title or "").strip().lower()
    if low_t in ("saúde", "início", "home", "secretaria da saúde", "secretaria de estado da saúde", "secretaria de saúde do distrito federal"):
        if not any(k in url.lower() for k in ("protocolo", "manual", "diretriz", "guia", "assistencia-farmaceutica", "ceaf", "medicamentos", "elenco", "vigilancia")):
            return False
    return CLINICAL_TITLE_RE.search(f"{title} {url}") is not None


def is_official_uf_host(host: str, uf: str) -> bool:
    host = (host or "").lower().split(":")[0]
    if not host:
        return False
    info = UF_PORTALS[uf]
    for allowed in info["allowed_hosts"]:
        if host == allowed or host.endswith("." + allowed):
            return True
    uf_low = uf.lower()
    if host.endswith(f".{uf_low}.gov.br") and any(
        k in host for k in ("saude", "ses", "fhemig", "funed", "esp.", "cve", "cevs", "farmacia", "documentador", "vigilancia")
    ):
        return True
    return False


def looks_like_attachment_url(url: str, anchor_text: str = "", context: str = "") -> bool:
    if ATTACHMENT_URL_RE.search(url):
        return True
    low_u = url.lower()
    if any(low_u.endswith(ext) for ext in DOC_EXTENSIONS):
        return True
    txt = f"{anchor_text} {context}".lower()
    if re.search(r"\b(?:pdf|docx?|odt|epub|baixar|download|anexo\s+[ivx\d]+)\b", txt):
        # Evita confundir links de navegação comuns com anexo se a URL for claramente só página HTML genérica
        if re.search(r"(?i)(?:arquivo|anexo|doc|midia|upload|download|pub\.do|view|get)", low_u):
            return True
    return False


def normalize_google_drive_url(url: str) -> str:
    """Converte links públicos de visualização do Google Drive em link direto quando possível."""
    m = re.search(r"drive\.google\.com/file/d/([a-zA-Z0-9_-]+)", url)
    if m:
        return f"https://drive.google.com/uc?export=download&id={m.group(1)}"
    m2 = re.search(r"drive\.google\.com/open\?id=([a-zA-Z0-9_-]+)", url)
    if m2:
        return f"https://drive.google.com/uc?export=download&id={m2.group(1)}"
    return url


def extract_clean_body_text(soup: BeautifulSoup) -> tuple[str, str]:
    """Extrai título e texto principal limpo de HTML para avaliar relevância clínica."""
    title = ""
    if soup.h1:
        title = " ".join(soup.h1.get_text(" ", strip=True).split())
    if not title and soup.title:
        title = " ".join(soup.title.get_text(" ", strip=True).split())

    clone = BeautifulSoup(str(soup), "html.parser")
    for tag in clone(["script", "style", "noscript", "svg", "nav", "header", "footer", "aside"]):
        tag.decompose()
    for sel in (".menu", ".navbar", ".breadcrumb", ".breadcrumbs", ".rodape", ".footer", ".sidebar", "#menu", "#footer", "#header"):
        for el in clone.select(sel):
            el.decompose()

    main = (
        clone.select_one("article")
        or clone.select_one("main")
        or clone.select_one(".entry-content, .post-content, .field-name-body, .portlet-body, #content-core, #content")
        or clone.body
        or clone
    )
    all_text = " ".join(main.get_text(" ", strip=True).split())
    link_text_len = sum(len(" ".join(a.get_text(" ", strip=True).split())) for a in main.select("a"))
    ratio = 1.0 - (link_text_len / max(len(all_text), 1))
    # Retorna texto se for prosa substancial e não só lista de links
    if len(all_text) >= 900 and ratio >= 0.45:
        return title, all_text
    return title, ""


def extract_links_from_html(base_url: str, html_bytes_or_text: str | bytes) -> tuple[BeautifulSoup, list[dict]]:
    soup = BeautifulSoup(html_bytes_or_text, "html.parser")
    found = []
    for a in soup.select("a[href]"):
        href = (a.get("href") or "").strip()
        if not href or href.startswith("#"):
            continue
        abs_url = urljoin(base_url, href)
        abs_url = re.sub(r"^https?://[^/]+(https?://)", r"\1", abs_url, flags=re.IGNORECASE)
        if is_excluded_url(abs_url):
            continue
        anchor_text = " ".join(a.get_text(" ", strip=True).split())
        title_attr = " ".join((a.get("title") or "").split())
        parent_txt = ""
        if a.parent:
            parent_txt = " ".join(a.parent.get_text(" ", strip=True).split())[:240]
        label = anchor_text or title_attr or parent_txt[:120]
        found.append(
            {
                "url": abs_url,
                "label": label,
                "context": parent_txt,
            }
        )
    for tag in soup.select("iframe[src], embed[src], object[data]"):
        src = (tag.get("src") or tag.get("data") or "").strip()
        if not src:
            continue
        abs_url = urljoin(base_url, src)
        if not is_excluded_url(abs_url):
            found.append({"url": abs_url, "label": "anexo_embutido", "context": ""})
    return soup, found


def score_nav_link(url: str, label: str, context: str) -> int:
    """Pontua prioridade de navegação interna."""
    combo = f"{url} {label}".lower()
    if NOISE_TITLE_RE.search(combo):
        return -10
    score = 0
    for kw in NAV_KEYWORDS:
        if kw in combo:
            score += 3
    if CLINICAL_TITLE_RE.search(f"{label} {url}"):
        score += 4
    if PAGINATION_RE.search(url) and any(k in combo for k in ("protocolo", "nota", "manual", "medicamento", "publica", "farmac", "ceaf", "page=")):
        score += 2
    if "/noticias/" in combo or "/noticia/" in combo:
        # Só segue notícia se mencionar explicitamente protocolo/manual/nota/livro/ceaf
        if not re.search(r"(?i)\b(?:protocolo|manual|livro|colet[aâ]nea|nota\s+t[eé]cnica|ceaf|elenco)\b", label):
            score -= 4
    return score


class DiscoveryRunner:
    """Executa rotas de descoberta por UF mantendo estado retomável."""

    def __init__(
        self,
        store: StateStore,
        client: PoliteHttpClient,
        use_js: bool = True,
        max_pages_per_uf: int = 85,
        max_depth: int = 3,
    ):
        self.store = store
        self.client = client
        self.use_js = use_js
        self.max_pages_per_uf = max_pages_per_uf
        self.max_depth = max_depth

    def _register_attachment(
        self,
        uf: str,
        url: str,
        discovery_page: str,
        label: str,
        context: str = "",
        portal_usage: str = "",
        pub_date_hint: str = "",
    ) -> str | None:
        url = normalize_google_drive_url(url)
        if is_excluded_url(url):
            return None
        ok, reason = is_candidate_relevant(label, url, context)
        if not ok:
            # Aceita anexos dentro de páginas explicitamente clínicas/farmacêuticas mesmo com rótulo genérico ("Acesse aqui", "Download", "Anexo I")
            generic = re.search(r"(?i)^(?:acesse|baixe|clique|download|abrir|ver|anexo|arquivo|pdf|aqui|saiba\s+mais)", (label or "").strip())
            page_ok = CLINICAL_TITLE_RE.search(discovery_page + " " + context) is not None
            if not (generic and page_ok) and not ATTACHMENT_URL_RE.search(url):
                return None
            if NOISE_TITLE_RE.search(f"{label} {context}"):
                return None

        titulo = label if label and label.lower() not in ("acesse aqui", "clique aqui", "download", "pdf", "baixar", "arquivo") else (context[:180] or urlparse(url).path.rsplit("/", 1)[-1])
        titulo = " ".join(titulo.split()) or "desconhecido"
        if REPETITIVE_SITREP_TITLE_RE.match(titulo.strip()) and not CLINICAL_TITLE_RE.search(url + " " + context[:120]):
            return None
        if NOISE_TITLE_RE.search(titulo):
            return None
        tipo = classify_type(titulo, url)
        origem = classify_origin(uf, url, url, titulo)
        pub_date = pub_date_hint or extract_publication_date(url, titulo, context)
        edicao = extract_edition(titulo, context)
        obra_pai, relacao = extract_parent_relation(titulo, url, context)
        orgao = UF_PORTALS[uf]["orgao"] if origem != "federal" else "Ministério da Saúde / CONITEC (republicação ou link estadual)"

        return self.store.upsert_candidate(
            uf=uf,
            url_original=url,
            pagina_descoberta=discovery_page,
            titulo=titulo,
            orgao_emissor=orgao,
            tipo=tipo,
            origem=origem,
            data_publicacao=pub_date,
            edicao=edicao,
            obra_pai=obra_pai,
            relacao_obra=relacao,
            evidencia_uso=portal_usage or "desconhecido",
            observacoes=f"motivo_descoberta={reason}",
        )

    def _inspect_portal_usage(self, uf: str, base_url: str, soup: BeautifulSoup, links: list[dict]) -> str:
        text = " ".join(soup.get_text(" ", strip=True).split())
        ev = extract_usage_evidence(text)
        if ev != "desconhecido":
            self.store.upsert_usage(uf, base_url, ev)
        for item in links[:200]:
            if USAGE_LINK_RE.search(item["label"] + " " + item["url"]) and is_official_uf_host(urlparse(item["url"]).netloc, uf):
                res = self.client.get(item["url"], max_retries=1)
                if res.ok and res.text:
                    sub_txt = " ".join(BeautifulSoup(res.content, "html.parser").get_text(" ", strip=True).split())
                    sub_ev = extract_usage_evidence(sub_txt)
                    if sub_ev != "desconhecido":
                        self.store.upsert_usage(uf, res.url_final, sub_ev)
                        return f"{sub_ev} ({res.url_final})"
                break
        usages = self.store.get_usage_for_uf(uf)
        if usages:
            return f"{usages[0]['snippet']} ({usages[0]['url']})"
        return "desconhecido"

    def _fetch_html_maybe_js(self, url: str) -> tuple[object, bool]:
        res = self.client.get(url, max_retries=2)
        used_js = False
        if not res.ok:
            # Se falhar SSL com requests ou se for shell vazio, ainda tenta navegador somente quando não é barreira de login/403
            if res.error_kind in ("bloqueio_acesso", "not_found"):
                return res, used_js
            if self.use_js and res.error_kind in ("transitoria",):
                js_res = self.client.render_dom(url)
                if js_res.ok:
                    return js_res, True
            return res, used_js

        if "pdf" in res.content_type or res.content.startswith(b"%PDF-"):
            return res, used_js

        if self.use_js and ("html" in res.content_type or not res.content_type):
            if len(res.text) < 4000:
                m_ref = re.search(r'<meta[^>]+http-equiv=["\']?refresh["\']?[^>]+url=([^"\'>;\s]+)', res.text, re.I)
                m_loc = re.search(r'window\.location(?:\.replace|\.href)?\s*(?:=|\()\s*["\']([^"\']+)["\']', res.text, re.I)
                redir = (m_ref and m_ref.group(1)) or (m_loc and m_loc.group(1))
                if redir:
                    target_u = urljoin(res.url_final, redir)
                    r2 = self.client.get(target_u, max_retries=1)
                    if r2.ok and len(r2.text) > len(res.text):
                        return r2, used_js
            soup_tmp = BeautifulSoup(res.content, "html.parser")
            a_count = len(soup_tmp.select("a[href]"))
            if (len(res.text) < 4000 and a_count < 6) or (JS_SHELL_RE.search(res.text[:25000]) and a_count < 12):
                js_res = self.client.render_dom(res.url_final)
                if js_res.ok and len(js_res.text) > len(res.text):
                    return js_res, True
        return res, used_js

    def discover_uf(self, uf: str, rediscover: bool = False, force_alt_routes: bool = False) -> dict:
        """Executa rotas de descoberta para uma UF com retomada e fallbacks."""
        info = UF_PORTALS[uf]
        routes = self.store.get_routes(uf)
        summary = {"uf": uf, "routes": {}, "new_candidates": 0, "blocks": []}
        portal_usage = ""
        usages = self.store.get_usage_for_uf(uf)
        if usages:
            portal_usage = f"{usages[0]['snippet']} ({usages[0]['url']})"

        # --- ROTA 1: Navegação por menus, paginação e índices ---
        if rediscover or routes.get("portal_menu", {}).get("status") != "done":
            route_items = 0
            blocked_msgs = []
            active_bases: list[str] = self._known_bases_from_pages(uf)
            # Evita semear espelho www/sem-www redundante quando a primeira URL oficial responde bem
            seed_urls = []
            primary_bare_hosts = set()
            for idx_u, cand_u in enumerate(info["urls"]):
                bare = urlparse(cand_u).netloc.lower().removeprefix("www.")
                if idx_u == 0 or bare not in primary_bare_hosts:
                    seed_urls.append(cand_u)
                    primary_bare_hosts.add(bare)
                elif not active_bases:
                    # Só testa espelho www/sem-www se a URL anterior não tiver respondido ainda
                    probe_first = self.client.get(info["urls"][0], max_retries=0)
                    if not probe_first.ok:
                        seed_urls.append(cand_u)

            queue: deque[tuple[str, int]] = deque((u, 0) for u in seed_urls)
            seen_queue = {canonicalize_url(u) for u in seed_urls}
            for qrow in self.store.get_queued_pages(uf):
                qc = qrow["url_canonica"]
                if qc not in seen_queue:
                    seen_queue.add(qc)
                    queue.append((qrow["url_original"], int(qrow["depth"])))
            pages_crawled = 0

            while queue and pages_crawled < self.max_pages_per_uf:
                url, depth = queue.popleft()
                canon = canonicalize_url(url)
                if not rediscover and self.store.is_page_done(uf, canon):
                    continue

                res, used_js = self._fetch_html_maybe_js(url)
                pages_crawled += 1
                if pages_crawled % 25 == 0:
                    print(f"[{uf}] portal_menu paginas={pages_crawled}/{self.max_pages_per_uf} novos={route_items}", flush=True)
                if not res.ok:
                    status_tag = "blocked" if res.error_kind == "bloqueio_acesso" else ("not_found" if res.error_kind == "not_found" else "error")
                    self.store.record_page(
                        uf, url, res.url_final, "portal_menu", depth, res.status_code, status_tag, error_detail=res.error_detail
                    )
                    if res.error_kind in ("bloqueio_acesso", "ssl"):
                        blocked_msgs.append(f"{url}: {res.error_detail}")
                    continue

                # Caso a URL inicial já seja um PDF direto
                if "pdf" in res.content_type or res.content.startswith(b"%PDF-"):
                    did = self._register_attachment(uf, res.url_final, url, urlparse(res.url_final).path.rsplit("/", 1)[-1], portal_usage=portal_usage)
                    if did:
                        route_items += 1
                    self.store.record_page(uf, url, res.url_final, "portal_menu", depth, res.status_code, "ok", links_found=1)
                    continue

                base = f"{urlparse(res.url_final).scheme}://{urlparse(res.url_final).netloc}"
                if base not in active_bases and is_official_uf_host(urlparse(base).netloc, uf):
                    active_bases.append(base)

                soup, links = extract_links_from_html(res.url_final, res.text or res.content)
                if depth == 0 and not portal_usage:
                    portal_usage = self._inspect_portal_usage(uf, res.url_final, soup, links)

                page_title, body_text = extract_clean_body_text(soup)
                self.store.record_page(
                    uf,
                    url,
                    res.url_final,
                    "portal_menu" + ("+js" if used_js else ""),
                    depth,
                    res.status_code,
                    "ok",
                    titulo=page_title,
                    links_found=len(links),
                )

                # Avalia se a própria página HTML tem prosa clínica/farmacêutica substancial
                if depth > 0 and is_substantive_clinical_html(res.url_final, page_title, body_text):
                    did = self._register_attachment(
                        uf,
                        res.url_final,
                        url,
                        page_title or res.url_final,
                        context=body_text[:300],
                        portal_usage=portal_usage,
                    )
                    if did:
                        self.store.update_document(did, formato="html", tipo=classify_type(page_title, res.url_final, body_text, formato="html"))
                        route_items += 1

                scored_next = []
                for item in links:
                    l_url = item["url"]
                    l_host = urlparse(l_url).netloc.lower()
                    if looks_like_attachment_url(l_url, item["label"], item["context"]):
                        did = self._register_attachment(
                            uf,
                            l_url,
                            res.url_final,
                            item["label"],
                            context=item["context"],
                            portal_usage=portal_usage,
                        )
                        if did:
                            route_items += 1
                        continue

                    is_allowed_follow = is_official_uf_host(l_host, uf) or (
                        uf == "PI" and l_url.lower().startswith("https://sites.google.com/view/farmaciaespecializada")
                    )
                    if depth < self.max_depth and is_allowed_follow:
                        sc = score_nav_link(l_url, item["label"], item["context"])
                        if sc >= 3:
                            scored_next.append((sc, l_url))

                scored_next.sort(key=lambda x: x[0], reverse=True)
                for _, next_url in scored_next[:45]:
                    n_canon = canonicalize_url(next_url)
                    if n_canon not in seen_queue:
                        seen_queue.add(n_canon)
                        self.store.enqueue_page(uf, next_url, "portal_menu", depth + 1)
                        queue.append((next_url, depth + 1))

            route_status = "done" if active_bases or route_items > 0 else ("blocked" if blocked_msgs else "error")
            self.store.set_route(
                uf,
                "portal_menu",
                route_status,
                items_found=route_items,
                detail="; ".join(blocked_msgs[:3]) if blocked_msgs else f"paginas={pages_crawled}",
            )
            summary["routes"]["portal_menu"] = route_status
            summary["new_candidates"] += route_items
            summary["blocks"].extend(blocked_msgs)
        else:
            active_bases = self._known_bases_from_pages(uf)

        if not active_bases:
            active_bases = [f"{urlparse(u).scheme}://{urlparse(u).netloc}" for u in info["urls"]]
        wp_bases: list[str] = []
        for u in info["urls"]:
            p = urlparse(u)
            if p.path.strip("/") and is_official_uf_host(p.netloc, uf):
                sub_base = f"{p.scheme}://{p.netloc}/{p.path.strip('/')}/"
                if sub_base not in wp_bases:
                    wp_bases.append(sub_base)
        for b in active_bases:
            b_clean = b.rstrip("/") + "/"
            if b_clean not in wp_bases:
                wp_bases.append(b_clean)

        # --- ROTA 2: Sitemaps XML ---
        if rediscover or routes.get("sitemap", {}).get("status") != "done":
            sm_items, sm_detail = self._discover_sitemaps(uf, active_bases, portal_usage)
            self.store.set_route(uf, "sitemap", "done", items_found=sm_items, detail=sm_detail)
            summary["routes"]["sitemap"] = "done"
            summary["new_candidates"] += sm_items

        # --- ROTA 3: API WordPress (/wp-json/wp/v2) quando disponível ---
        if rediscover or routes.get("wp_api", {}).get("status") != "done":
            wp_items, wp_detail = self._discover_wp_api(uf, wp_bases, portal_usage)
            self.store.set_route(uf, "wp_api", "done", items_found=wp_items, detail=wp_detail)
            summary["routes"]["wp_api"] = "done"
            summary["new_candidates"] += wp_items

        # --- ROTA 4: Busca interna do portal (quando poucos candidatos ou forçado) ---
        current_docs = len(self.store.get_documents([uf]))
        if rediscover or force_alt_routes or current_docs < 15 or routes.get("portal_search", {}).get("status") != "done":
            if routes.get("portal_search", {}).get("status") != "done" or rediscover or force_alt_routes:
                ps_items, ps_detail = self._discover_portal_search(uf, active_bases, portal_usage)
                self.store.set_route(uf, "portal_search", "done", items_found=ps_items, detail=ps_detail)
                summary["routes"]["portal_search"] = "done"
                summary["new_candidates"] += ps_items

        # --- ROTA 5: Busca pública por domínio (alternativa obrigatória se 0 ou poucos resultados) ---
        current_docs = len(self.store.get_documents([uf]))
        if force_alt_routes or current_docs < 5:
            if routes.get("public_search", {}).get("status") != "done" or rediscover or force_alt_routes:
                ws_items, ws_detail, ws_status = self._discover_public_web_search(uf, portal_usage)
                self.store.set_route(uf, "public_search", ws_status, items_found=ws_items, detail=ws_detail)
                summary["routes"]["public_search"] = ws_status
                summary["new_candidates"] += ws_items

        return summary

    def _known_bases_from_pages(self, uf: str) -> list[str]:
        bases = []
        for row in self.store.get_pages_for_uf(uf):
            if row["status"] == "ok" and row["url_final"]:
                p = urlparse(row["url_final"])
                b = f"{p.scheme}://{p.netloc}"
                if b not in bases and is_official_uf_host(p.netloc, uf):
                    bases.append(b)
        return bases

    def _crawl_discovered_page(self, uf: str, url: str, route: str, portal_usage: str) -> int:
        canon = canonicalize_url(url)
        if self.store.is_page_done(uf, canon):
            return 0
        res, _ = self._fetch_html_maybe_js(url)
        if not res.ok:
            self.store.record_page(uf, url, res.url_final, route, 2, res.status_code, "error", error_detail=res.error_detail)
            return 0
        if "pdf" in res.content_type or res.content.startswith(b"%PDF-"):
            did = self._register_attachment(uf, res.url_final, url, urlparse(res.url_final).path.rsplit("/", 1)[-1], portal_usage=portal_usage)
            self.store.record_page(uf, url, res.url_final, route, 2, res.status_code, "ok", links_found=1)
            return 1 if did else 0

        soup, links = extract_links_from_html(res.url_final, res.text or res.content)
        page_title, body_text = extract_clean_body_text(soup)
        self.store.record_page(uf, url, res.url_final, route, 2, res.status_code, "ok", titulo=page_title, links_found=len(links))
        added = 0
        if is_substantive_clinical_html(res.url_final, page_title, body_text):
            did = self._register_attachment(uf, res.url_final, url, page_title or res.url_final, context=body_text[:300], portal_usage=portal_usage)
            if did:
                self.store.update_document(did, formato="html", tipo=classify_type(page_title, res.url_final, body_text, formato="html"))
                added += 1
        for item in links:
            if looks_like_attachment_url(item["url"], item["label"], item["context"]):
                if self._register_attachment(uf, item["url"], res.url_final, item["label"], context=item["context"], portal_usage=portal_usage):
                    added += 1
        return added

    def _discover_sitemaps(self, uf: str, bases: list[str], portal_usage: str) -> tuple[int, str]:
        sitemap_urls: list[str] = []
        for base in bases[:3]:
            robots = self.client.get(urljoin(base, "/robots.txt"), max_retries=0, check_robots=False)
            if robots.ok and robots.text:
                for line in robots.text.splitlines():
                    if line.lower().startswith("sitemap:"):
                        sm = line.split(":", 1)[1].strip()
                        if sm not in sitemap_urls:
                            sitemap_urls.append(sm)
            for suffix in ("/sitemap.xml", "/sitemap_index.xml", "/wp-sitemap.xml"):
                sm = urljoin(base, suffix)
                if sm not in sitemap_urls:
                    sitemap_urls.append(sm)

        locs: list[str] = []
        visited_sm = set()
        sm_queue = deque(sitemap_urls[:12])
        while sm_queue and len(visited_sm) < 35:
            sm = sm_queue.popleft()
            if sm in visited_sm:
                continue
            visited_sm.add(sm)
            res = self.client.get(sm, max_retries=1, check_robots=False)
            if not res.ok or not res.text or "<loc>" not in res.text:
                continue
            text_xml = res.text
            if "<sitemapindex" in text_xml.lower():
                child_sitemaps = [
                    html.unescape(u.strip())
                    for u in re.findall(r"<sitemap>\s*<loc>(.*?)</loc>", text_xml, flags=re.S | re.I)
                ]
                if not child_sitemaps:
                    child_sitemaps = [html.unescape(u.strip()) for u in re.findall(r"<loc>(.*?)</loc>", text_xml)]
                # Prioriza page-sitemap, documentos e Liferay layouts antes de posts antigos
                child_sitemaps.sort(
                    key=lambda u: (
                        0 if any(k in u.lower() for k in ("page", "doc", "protocol", "p_l_id", "manual", "anexo")) else 1,
                        u,
                    )
                )
                for cu in child_sitemaps[:35]:
                    if cu not in visited_sm and cu not in sm_queue:
                        sm_queue.append(cu)
            else:
                found = [html.unescape(u.strip()) for u in re.findall(r"<loc>(.*?)</loc>", text_xml)]
                for u in found:
                    if u.endswith(".xml") and "sitemap" in u.lower():
                        if u not in visited_sm and len(sm_queue) < 40:
                            sm_queue.append(u)
                    else:
                        locs.append(u)

        # Verifica também /mapa-do-site/ quando disponível
        for base in bases[:2]:
            for map_suffix in ("/mapa-do-site/", "/mapa-do-site"):
                mr = self.client.get(urljoin(base, map_suffix), max_retries=0)
                if mr.ok and mr.text and len(mr.text) > 3000:
                    _, map_links = extract_links_from_html(mr.url_final, mr.text)
                    for ml in map_links:
                        locs.append(ml["url"])
                    break

        relevant_urls = []
        for u in dict.fromkeys(locs):
            low = u.lower()
            if is_excluded_url(u) or NOISE_TITLE_RE.search(u):
                continue
            if looks_like_attachment_url(u) or any(kw in low for kw in NAV_KEYWORDS):
                relevant_urls.append(u)

        relevant_urls.sort(
            key=lambda u: (
                0 if looks_like_attachment_url(u) else 1,
                -score_nav_link(u, u, ""),
                u,
            )
        )

        added = 0
        for u in relevant_urls[:140]:
            if looks_like_attachment_url(u):
                if self._register_attachment(uf, u, bases[0], urlparse(u).path.rsplit("/", 1)[-1], portal_usage=portal_usage):
                    added += 1
            elif is_official_uf_host(urlparse(u).netloc, uf):
                added += self._crawl_discovered_page(uf, u, "sitemap", portal_usage)
        return added, f"sitemaps={len(visited_sm)}, locs={len(locs)}, relevantes={len(relevant_urls)}"

    def _discover_wp_api(self, uf: str, bases: list[str], portal_usage: str) -> tuple[int, str]:
        added = 0
        checked_bases = []
        for base in bases[:5]:
            base_clean = base.rstrip("/") + "/"
            probe = self.client.get(urljoin(base_clean, "wp-json/wp/v2/"), max_retries=0)
            if not probe.ok or not probe.text or "routes" not in probe.text:
                continue
            checked_bases.append(base_clean)
            # 1) Mídia PDF via WP REST API
            for page_idx in range(1, 5):
                media_url = urljoin(base_clean, f"wp-json/wp/v2/media?mime_type=application/pdf&per_page=100&page={page_idx}")
                mr = self.client.get(media_url, max_retries=1)
                if not mr.ok:
                    break
                try:
                    items = json.loads(mr.text)
                except Exception:
                    break
                if not isinstance(items, list) or not items:
                    break
                for m in items:
                    src = m.get("source_url") or ""
                    tit = BeautifulSoup((m.get("title") or {}).get("rendered") or "", "html.parser").get_text(" ", strip=True)
                    dt = (m.get("date_gmt") or m.get("date") or "")[:10]
                    if src and self._register_attachment(uf, src, media_url, tit, pub_date_hint=dt, portal_usage=portal_usage):
                        added += 1
                if len(items) < 100:
                    break

            # 2) Páginas e posts com termos clínicos chave
            for term in ("protocolo", "manual", "nota tecnica", "assistencia farmaceutica", "ceaf", "infectologia", "elenco", "livro"):
                for ep in ("pages", "posts"):
                    api_url = urljoin(base_clean, f"wp-json/wp/v2/{ep}?search={quote_plus(term)}&per_page=25")
                    pr = self.client.get(api_url, max_retries=1)
                    if not pr.ok:
                        continue
                    try:
                        posts = json.loads(pr.text)
                    except Exception:
                        continue
                    if not isinstance(posts, list):
                        continue
                    for p in posts:
                        link = p.get("link") or ""
                        tit = BeautifulSoup((p.get("title") or {}).get("rendered") or "", "html.parser").get_text(" ", strip=True)
                        content_html = (p.get("content") or {}).get("rendered") or ""
                        if NOISE_TITLE_RE.search(tit):
                            continue
                        _, c_links = extract_links_from_html(link or base, content_html)
                        for cl in c_links:
                            if looks_like_attachment_url(cl["url"], cl["label"], cl["context"]):
                                if self._register_attachment(uf, cl["url"], link or api_url, cl["label"], context=cl["context"], portal_usage=portal_usage):
                                    added += 1
                        if link and CLINICAL_TITLE_RE.search(tit):
                            added += self._crawl_discovered_page(uf, link, "wp_api", portal_usage)
        return added, f"wp_bases={len(checked_bases)}"

    def _discover_portal_search(self, uf: str, bases: list[str], portal_usage: str) -> tuple[int, str]:
        added = 0
        probed = 0
        base = bases[0]
        templates = [
            "/?s={q}",
            "/busca?q={q}",
            "/search?SearchableText={q}",
            "/pesquisa?termo={q}",
        ]
        terms = ("protocolo", "assistencia farmaceutica", "ceaf", "nota tecnica", "manual", "medicamentos especiais")
        working_tpl = None
        for tpl in templates:
            test_url = urljoin(base, tpl.format(q=quote_plus("protocolo")))
            res = self.client.get(test_url, max_retries=0)
            probed += 1
            if res.ok and res.text and len(res.text) > 2000:
                _, links = extract_links_from_html(res.url_final, res.text)
                if any("protocolo" in (x["label"] + " " + x["url"]).lower() for x in links):
                    working_tpl = tpl
                    for item in links[:40]:
                        if looks_like_attachment_url(item["url"], item["label"], item["context"]):
                            if self._register_attachment(uf, item["url"], res.url_final, item["label"], context=item["context"], portal_usage=portal_usage):
                                added += 1
                        elif is_official_uf_host(urlparse(item["url"]).netloc, uf) and score_nav_link(item["url"], item["label"], item["context"]) >= 4:
                            added += self._crawl_discovered_page(uf, item["url"], "portal_search", portal_usage)
                    break

        if working_tpl:
            for term in terms[1:]:
                su = urljoin(base, working_tpl.format(q=quote_plus(term)))
                res = self.client.get(su, max_retries=0)
                probed += 1
                if not res.ok or not res.text:
                    continue
                _, links = extract_links_from_html(res.url_final, res.text)
                for item in links[:35]:
                    if looks_like_attachment_url(item["url"], item["label"], item["context"]):
                        if self._register_attachment(uf, item["url"], res.url_final, item["label"], context=item["context"], portal_usage=portal_usage):
                            added += 1
                    elif is_official_uf_host(urlparse(item["url"]).netloc, uf) and score_nav_link(item["url"], item["label"], item["context"]) >= 4:
                        added += self._crawl_discovered_page(uf, item["url"], "portal_search", portal_usage)

        return added, f"template={working_tpl or 'nenhum'}, consultas={probed}"

    def _discover_public_web_search(self, uf: str, portal_usage: str) -> tuple[int, str, str]:
        """Busca pública por domínio via DuckDuckGo HTML quando o portal falha ou retorna vazio."""
        domains = UF_PORTALS[uf]["allowed_hosts"]
        site_q = " OR ".join(f"site:{d}" for d in domains[:2])
        queries = [
            f"({site_q}) (protocolo OR diretriz OR manual OR livro OR CEAF)",
            f"({site_q}) (\"assistência farmacêutica\" OR \"nota técnica\" OR \"elenco complementar\" OR infectologia)",
        ]
        added = 0
        hits = 0
        for q in queries:
            ddg_url = f"https://html.duckduckgo.com/html/?q={quote_plus(q)}"
            res = self.client.get(ddg_url, max_retries=0, check_robots=False)
            if not res.ok:
                if res.error_kind == "bloqueio_acesso":
                    return added, f"Busca pública bloqueada ({res.error_detail})", "blocked"
                continue
            soup = BeautifulSoup(res.text, "html.parser")
            for a in soup.select("a.result__a[href], a[href*='uddg=']"):
                href = a.get("href") or ""
                if "uddg=" in href:
                    m = re.search(r"uddg=([^&]+)", href)
                    if m:
                        from urllib.parse import unquote
                        href = unquote(m.group(1))
                if not href.startswith("http"):
                    continue
                if not is_official_uf_host(urlparse(href).netloc, uf):
                    continue
                hits += 1
                label = " ".join(a.get_text(" ", strip=True).split())
                if looks_like_attachment_url(href, label, ""):
                    if self._register_attachment(uf, href, ddg_url, label, portal_usage=portal_usage):
                        added += 1
                else:
                    added += self._crawl_discovered_page(uf, href, "public_search", portal_usage)
        return added, f"ddg_hits={hits}", "done"
