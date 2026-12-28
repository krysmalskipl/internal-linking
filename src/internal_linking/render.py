"""Optional headless browser rendering for JavaScript-rendered (SPA / CSR) pages via Playwright.

Install with:
    pip install "internal-linking[js]" && playwright install chromium

Modes (--render-js):
- off:    static HTML only (default - Playwright is never imported)
- auto:   fetches static HTML first; renders with Chromium only when the page looks like a JS shell
- always: renders every HTML page with Chromium

A single headless Chromium instance is started lazily on first use and reused across the whole run,
blocking images, media, fonts and stylesheets so rendering stays fast.
"""
import importlib.util
import re

from bs4 import BeautifulSoup

RENDER_MODES = ("off", "auto", "always")
SHELL_MIN_WORDS = 40
BLOCKED_RESOURCES = {"image", "media", "font", "stylesheet"}
_STRIP_TAGS = ("script", "style", "noscript", "svg")
_SPA_ROOT = re.compile(
    r'id=["\'](?:root|app|__next|__nuxt|svelte|gatsby-focus-wrapper)["\']|<app-root\b|enable javascript|requires javascript|włącz javascript',
    re.I,
)
INSTALL_HINT = (
    "Playwright is required for --render-js. Install it with:\n"
    '  pip install "internal-linking[js]" && playwright install chromium'
)


def looks_like_js_shell(html: str) -> bool:
    """True when static HTML looks like an unrendered SPA shell rather than real content."""
    if not html or not html.strip():
        return True
    soup = BeautifulSoup(html, "html.parser")
    body = soup.body or soup
    has_scripts = bool(soup.find("script"))
    for tag in body.find_all(_STRIP_TAGS):
        tag.decompose()
    words = body.get_text(" ", strip=True).split()
    if len(words) >= SHELL_MIN_WORDS:
        return False
    if _SPA_ROOT.search(html):
        return True
    return has_scripts and len(words) < 20


def check_available() -> None:
    """Fails fast with an actionable install message when playwright is not installed."""
    if importlib.util.find_spec("playwright") is None:
        raise RuntimeError(INSTALL_HINT)


class Renderer:
    """Lazy headless Chromium context manager reused across a crawl or verify run."""

    def __init__(self, user_agent: str = "", timeout_ms: int = 30_000):
        self.user_agent = user_agent
        self.timeout_ms = timeout_ms
        self._pw = None
        self._browser = None
        self._context = None
        self._page = None

    def __enter__(self) -> "Renderer":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _start(self) -> None:
        if self._page is not None:
            return
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise RuntimeError(INSTALL_HINT) from None
        try:
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(headless=True)
            ctx_kw = {"user_agent": self.user_agent} if self.user_agent else {}
            self._context = self._browser.new_context(**ctx_kw)
            self._page = self._context.new_page()
            self._page.route(
                "**/*",
                lambda route: route.abort() if route.request.resource_type in BLOCKED_RESOURCES else route.continue_(),
            )
        except Exception as e:  # noqa: BLE001
            self.close()
            msg = str(e)
            if "Executable doesn't exist" in msg or "playwright install" in msg:
                raise RuntimeError("Chromium is not installed for Playwright - run: playwright install chromium") from None
            raise RuntimeError(f"cannot start Playwright Chromium: {msg}") from None

    def render(self, url: str) -> tuple[str, str, int]:
        """Loads `url` in headless Chromium and returns (html, final_url, status_code)."""
        self._start()
        resp = None
        try:
            resp = self._page.goto(url, wait_until="networkidle", timeout=self.timeout_ms)
        except Exception:  # noqa: BLE001 - long-polling / analytics can keep networkidle waiting
            try:
                resp = self._page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
                self._page.wait_for_timeout(400)
            except Exception as e:  # noqa: BLE001
                raise RuntimeError(f"JS render failed for {url}: {e}") from None
        status = resp.status if resp is not None else 200
        return self._page.content(), self._page.url, status

    def close(self) -> None:
        for obj, method in ((self._page, "close"), (self._context, "close"),
                            (self._browser, "close"), (self._pw, "stop")):
            if obj is not None:
                try:
                    getattr(obj, method)()
                except Exception:  # noqa: BLE001
                    pass
        self._page = self._context = self._browser = self._pw = None
