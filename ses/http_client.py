"""Cliente HTTP educado, verificação de robots.txt, backoff e renderização JS."""

import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import requests
import truststore

from ses.config import USER_AGENT

truststore.inject_into_ssl()

CHROME_CANDIDATES = [
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
]

BLOCK_MARKERS = re.compile(
    r"(?i)(?:just a moment\.\.\.|/cdn-cgi/challenge-platform|cf-turnstile|"
    r"g-recaptcha-response|h-captcha|please verify you are a human|"
    r"attention required!\s*\|\s*cloudflare|access denied.*waf|"
    r"request rejected|the requested url was rejected|"
    r"request blocked|sua sessão expirou|faça login para continuar|"
    r"autenticação obrigatória|acesso restrito a servidores)",
)

LOGIN_URL_MARKERS = re.compile(
    r"(?i)(?:/login|/signin|/auth/|accounts\.google\.com|sso\.acesso\.gov\.br|"
    r"com_liferay_login|/Protocolo/Login|/wp-login\.php|ServiceLogin)"
)


@dataclass
class FetchResult:
    """Resultado padronizado de requisição HTTP ou renderização DOM."""

    ok: bool
    status_code: int
    url_final: str
    content: bytes
    text: str
    content_type: str
    headers: dict
    error_kind: str = ""  # "", "transitoria", "bloqueio_acesso", "not_found", "ssl"
    error_detail: str = ""


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return min(float(value), 60.0)
    try:
        dt = parsedate_to_datetime(value)
        delta = dt.timestamp() - time.time()
        return max(1.0, min(delta, 60.0))
    except Exception:
        return None


def detect_barrier(url_final: str, status_code: int, text_sample: str) -> tuple[str, str] | None:
    """Detecta login, CAPTCHA ou bloqueio persistente sem tentar contorná-los."""
    if status_code in (401, 403, 407, 451):
        return "bloqueio_acesso", f"HTTP {status_code} em {url_final}"
    if LOGIN_URL_MARKERS.search(url_final):
        return "bloqueio_acesso", f"Redirecionado para login: {url_final}"
    if text_sample and len(text_sample) < 60000:
        m = BLOCK_MARKERS.search(text_sample)
        if m:
            # Ignora scripts passivos de recaptcha em formulários públicos quando há conteúdo real extenso
            snippet = m.group(0)
            if "g-recaptcha" in snippet.lower() and len(text_sample) > 8000:
                return None
            return "bloqueio_acesso", f"Barreira detectada ({snippet}) em {url_final}"
    return None


class PoliteHttpClient:
    """Cliente HTTP com baixa concorrência por domínio, robots.txt e backoff."""

    def __init__(self, min_delay: float = 0.25, timeout: tuple[int, int] = (12, 35)):
        self.min_delay = min_delay
        self.timeout = timeout
        self._lock = threading.Lock()
        self._host_locks: dict[str, threading.Lock] = {}
        self._host_next_ts: dict[str, float] = {}
        self._robots_cache: dict[str, tuple[RobotFileParser | None, float | None]] = {}
        self._local = threading.local()

    def _session(self) -> requests.Session:
        sess = getattr(self._local, "session", None)
        if sess is None:
            sess = requests.Session()
            sess.headers.update(
                {
                    "User-Agent": USER_AGENT,
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/pdf,*/*;q=0.8",
                    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
                }
            )
            self._local.session = sess
        return sess

    def _host_lock(self, host: str) -> threading.Lock:
        with self._lock:
            if host not in self._host_locks:
                self._host_locks[host] = threading.Lock()
            return self._host_locks[host]

    def _get_robots(self, url: str) -> tuple[RobotFileParser | None, float | None]:
        p = urlparse(url)
        base = f"{p.scheme}://{p.netloc}"
        with self._lock:
            if base in self._robots_cache:
                return self._robots_cache[base]

        rp = RobotFileParser()
        crawl_delay = None
        robots_url = f"{base}/robots.txt"
        try:
            r = self._session().get(robots_url, timeout=(6, 10))
            if r.status_code == 200 and "<html" not in r.text[:400].lower():
                lines = r.text.splitlines()
                rp.parse(lines)
                for line in lines:
                    if line.lower().startswith("crawl-delay:"):
                        try:
                            crawl_delay = min(float(line.split(":", 1)[1].strip()), 10.0)
                        except ValueError:
                            pass
            else:
                rp = None
        except Exception:
            rp = None

        with self._lock:
            self._robots_cache[base] = (rp, crawl_delay)
        return rp, crawl_delay

    def is_allowed(self, url: str) -> tuple[bool, str]:
        p = urlparse(url)
        if p.scheme not in ("http", "https"):
            return False, f"esquema não suportado: {p.scheme}"
        rp, _ = self._get_robots(url)
        if rp is None:
            return True, ""
        try:
            if not rp.can_fetch("MedLab-SES-Collector", url) or not rp.can_fetch("*", url):
                return False, f"robots.txt proíbe acesso a {p.path}"
        except Exception:
            return True, ""
        return True, ""

    def wait_slot(self, url: str) -> None:
        p = urlparse(url)
        host = p.netloc.lower()
        _, crawl_delay = self._get_robots(url)
        delay = max(self.min_delay, crawl_delay or 0.0)
        hlock = self._host_lock(host)
        with hlock:
            now = time.monotonic()
            next_ts = self._host_next_ts.get(host, 0.0)
            if next_ts > now:
                time.sleep(next_ts - now)
            self._host_next_ts[host] = time.monotonic() + delay

    def get(self, url: str, max_retries: int = 2, check_robots: bool = True) -> FetchResult:
        if check_robots:
            allowed, reason = self.is_allowed(url)
            if not allowed:
                return FetchResult(
                    ok=False,
                    status_code=0,
                    url_final=url,
                    content=b"",
                    text="",
                    content_type="",
                    headers={},
                    error_kind="bloqueio_acesso",
                    error_detail=reason,
                )

        last_err = ""
        last_kind = "transitoria"
        for attempt in range(max_retries + 1):
            self.wait_slot(url)
            try:
                r = self._session().get(url, timeout=self.timeout, allow_redirects=True)
                ctype = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
                text = ""
                if "html" in ctype or "xml" in ctype or "text" in ctype or "json" in ctype or not ctype:
                    # Respeita encoding HTTP ou charset declarado
                    if r.encoding is None or r.encoding.lower() == "iso-8859-1":
                        r.encoding = r.apparent_encoding or "utf-8"
                    text = r.text
                barrier = detect_barrier(r.url, r.status_code, text[:60000])
                if barrier:
                    kind, detail = barrier
                    # 403 pode ser bloqueio persistente; não insistir além de 1 retry
                    return FetchResult(
                        ok=False,
                        status_code=r.status_code,
                        url_final=r.url,
                        content=r.content,
                        text=text,
                        content_type=ctype,
                        headers=dict(r.headers),
                        error_kind=kind,
                        error_detail=detail,
                    )
                if r.status_code in (404, 410):
                    return FetchResult(
                        ok=False,
                        status_code=r.status_code,
                        url_final=r.url,
                        content=r.content,
                        text=text,
                        content_type=ctype,
                        headers=dict(r.headers),
                        error_kind="not_found",
                        error_detail=f"HTTP {r.status_code}",
                    )
                if r.status_code in (429, 500, 502, 503, 504):
                    last_kind = "transitoria"
                    last_err = f"HTTP {r.status_code}"
                    if attempt < max_retries:
                        wait_s = _parse_retry_after(r.headers.get("Retry-After")) or (2.0 * (2**attempt))
                        time.sleep(wait_s)
                        continue
                    return FetchResult(
                        ok=False,
                        status_code=r.status_code,
                        url_final=r.url,
                        content=b"",
                        text="",
                        content_type=ctype,
                        headers=dict(r.headers),
                        error_kind=last_kind,
                        error_detail=last_err,
                    )
                r.raise_for_status()
                return FetchResult(
                    ok=True,
                    status_code=r.status_code,
                    url_final=r.url,
                    content=r.content,
                    text=text,
                    content_type=ctype,
                    headers=dict(r.headers),
                )
            except requests.exceptions.SSLError as exc:
                last_kind = "ssl"
                last_err = f"SSLError: {exc}"
                break
            except requests.exceptions.RequestException as exc:
                last_kind = "transitoria"
                last_err = f"{type(exc).__name__}: {exc}"
                if attempt < max_retries:
                    time.sleep(2.0 * (2**attempt))
                    continue

        return FetchResult(
            ok=False,
            status_code=0,
            url_final=url,
            content=b"",
            text="",
            content_type="",
            headers={},
            error_kind=last_kind,
            error_detail=last_err[:400],
        )

    def stream_to_file(self, url: str, dest: Path, max_bytes: int = 200 * 1024 * 1024, max_retries: int = 2) -> FetchResult:
        """Baixa arquivo grande de forma atômica em .part, validando cabeçalhos."""
        allowed, reason = self.is_allowed(url)
        if not allowed:
            return FetchResult(
                ok=False,
                status_code=0,
                url_final=url,
                content=b"",
                text="",
                content_type="",
                headers={},
                error_kind="bloqueio_acesso",
                error_detail=reason,
            )

        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        last_err = ""
        last_kind = "transitoria"

        for attempt in range(max_retries + 1):
            self.wait_slot(url)
            part.unlink(missing_ok=True)
            try:
                with self._session().get(url, timeout=(15, 90), allow_redirects=True, stream=True) as r:
                    ctype = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
                    if r.status_code in (401, 403, 407, 451):
                        return FetchResult(
                            ok=False,
                            status_code=r.status_code,
                            url_final=r.url,
                            content=b"",
                            text="",
                            content_type=ctype,
                            headers=dict(r.headers),
                            error_kind="bloqueio_acesso",
                            error_detail=f"HTTP {r.status_code}",
                        )
                    if r.status_code in (404, 410):
                        return FetchResult(
                            ok=False,
                            status_code=r.status_code,
                            url_final=r.url,
                            content=b"",
                            text="",
                            content_type=ctype,
                            headers=dict(r.headers),
                            error_kind="not_found",
                            error_detail=f"HTTP {r.status_code}",
                        )
                    if r.status_code in (429, 500, 502, 503, 504):
                        last_kind = "transitoria"
                        last_err = f"HTTP {r.status_code}"
                        if attempt < max_retries:
                            wait_s = _parse_retry_after(r.headers.get("Retry-After")) or (2.0 * (2**attempt))
                            time.sleep(wait_s)
                            continue
                        return FetchResult(
                            ok=False,
                            status_code=r.status_code,
                            url_final=r.url,
                            content=b"",
                            text="",
                            content_type=ctype,
                            headers=dict(r.headers),
                            error_kind=last_kind,
                            error_detail=last_err,
                        )
                    r.raise_for_status()
                    if LOGIN_URL_MARKERS.search(r.url):
                        return FetchResult(
                            ok=False,
                            status_code=r.status_code,
                            url_final=r.url,
                            content=b"",
                            text="",
                            content_type=ctype,
                            headers=dict(r.headers),
                            error_kind="bloqueio_acesso",
                            error_detail=f"Redirecionado para login: {r.url}",
                        )
                    size = 0
                    first_bytes = bytearray()
                    with part.open("wb") as fh:
                        for chunk in r.iter_content(65536):
                            if not chunk:
                                continue
                            size += len(chunk)
                            if size > max_bytes:
                                raise ValueError(f"arquivo excede limite de {max_bytes} bytes")
                            if len(first_bytes) < 4096:
                                need = 4096 - len(first_bytes)
                                first_bytes.extend(chunk[:need])
                            fh.write(chunk)
                    head_text = first_bytes.decode("utf-8", errors="replace")
                    barrier = detect_barrier(r.url, r.status_code, head_text)
                    if barrier:
                        part.unlink(missing_ok=True)
                        return FetchResult(
                            ok=False,
                            status_code=r.status_code,
                            url_final=r.url,
                            content=b"",
                            text="",
                            content_type=ctype,
                            headers=dict(r.headers),
                            error_kind=barrier[0],
                            error_detail=barrier[1],
                        )
                    return FetchResult(
                        ok=True,
                        status_code=r.status_code,
                        url_final=r.url,
                        content=bytes(first_bytes),
                        text="",
                        content_type=ctype,
                        headers=dict(r.headers),
                    )
            except requests.exceptions.SSLError as exc:
                part.unlink(missing_ok=True)
                last_kind = "ssl"
                last_err = f"SSLError: {exc}"
                break
            except Exception as exc:
                part.unlink(missing_ok=True)
                last_kind = "transitoria"
                last_err = f"{type(exc).__name__}: {exc}"
                if attempt < max_retries:
                    time.sleep(2.0 * (2**attempt))
                    continue

        return FetchResult(
            ok=False,
            status_code=0,
            url_final=url,
            content=b"",
            text="",
            content_type="",
            headers={},
            error_kind=last_kind,
            error_detail=last_err[:400],
        )

    @staticmethod
    def find_browser() -> Path | None:
        for p in CHROME_CANDIDATES:
            if p.is_file():
                return p
        return None

    def render_dom(self, url: str, budget_ms: int = 9000) -> FetchResult:
        """Renderiza página pública dependente de JavaScript usando navegador local."""
        allowed, reason = self.is_allowed(url)
        if not allowed:
            return FetchResult(
                ok=False,
                status_code=0,
                url_final=url,
                content=b"",
                text="",
                content_type="text/html",
                headers={},
                error_kind="bloqueio_acesso",
                error_detail=reason,
            )
        browser = self.find_browser()
        if browser is None:
            return FetchResult(
                ok=False,
                status_code=0,
                url_final=url,
                content=b"",
                text="",
                content_type="text/html",
                headers={},
                error_kind="transitoria",
                error_detail="Navegador headless não encontrado",
            )
        self.wait_slot(url)
        cmd = [
            str(browser),
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            f"--virtual-time-budget={budget_ms}",
            "--dump-dom",
            url,
        ]
        try:
            env = dict(os.environ)
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=35,
                env=env,
            )
            dom = proc.stdout or ""
            if "error-code-color" in dom and len(dom) < 45000 and "<a " not in dom.lower():
                return FetchResult(
                    ok=False,
                    status_code=0,
                    url_final=url,
                    content=b"",
                    text="",
                    content_type="text/html",
                    headers={},
                    error_kind="transitoria",
                    error_detail="Falha de rede/erro ao renderizar DOM no navegador",
                )
            barrier = detect_barrier(url, 200, dom[:60000])
            if barrier:
                return FetchResult(
                    ok=False,
                    status_code=200,
                    url_final=url,
                    content=b"",
                    text=dom,
                    content_type="text/html",
                    headers={},
                    error_kind=barrier[0],
                    error_detail=barrier[1],
                )
            return FetchResult(
                ok=True,
                status_code=200,
                url_final=url,
                content=dom.encode("utf-8", errors="replace"),
                text=dom,
                content_type="text/html",
                headers={},
            )
        except Exception as exc:
            return FetchResult(
                ok=False,
                status_code=0,
                url_final=url,
                content=b"",
                text="",
                content_type="text/html",
                headers={},
                error_kind="transitoria",
                error_detail=f"{type(exc).__name__}: {exc}"[:400],
            )

