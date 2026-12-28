"""Optional Playwright JS/SPA rendering: shell detection, crawl/verify integration, missing-dep errors."""
import types
import urllib.robotparser

import pytest

from internal_linking import agent, crawl as crawl_mod, render, verify
from internal_linking.common import set_data_root

SPA_SHELL = '<!doctype html><html lang="pl"><head><title>App</title></head><body><div id="root"></div><script src="/app.js"></script></body></html>'
SSR_PAGE = (
    '<!doctype html><html lang="pl"><head><title>Artykuł SSR</title></head><body><main><h1>Artykuł SSR</h1>'
    '<p>' + "To jest pełna treść artykułu wyrenderowana po stronie serwera dla czytelników i wyszukiwarek. " * 6
    + '</p></main></body></html>'
)
RENDERED_SPA = (
    '<!doctype html><html lang="pl"><head><title>Strona SPA</title></head><body><main><h1>Strona SPA</h1>'
    '<p>Treść wyrenderowana przez JavaScript z linkiem do <a href="/uslugi/audyt/">audyt SEO</a> w akapicie.</p>'
    '</main></body></html>'
)


def test_looks_like_js_shell_distinguishes_spas_from_ssr():
    assert render.looks_like_js_shell(SPA_SHELL)
    assert render.looks_like_js_shell('<html><body><app-root></app-root><script src="main.js"></script></body></html>')
    assert render.looks_like_js_shell('<html><body><noscript>Please enable JavaScript to run this app.</noscript></body></html>')
    assert render.looks_like_js_shell("")
    assert not render.looks_like_js_shell(SSR_PAGE)


def test_missing_playwright_raises_actionable_error(monkeypatch):
    monkeypatch.setattr(render.importlib.util, "find_spec", lambda name: None)
    with pytest.raises(RuntimeError, match=r"internal-linking\[js\].*playwright install chromium"):
        render.check_available()


def make_fake_renderer(rendered_map: dict[str, str]):
    calls = []

    class FakeRenderer:
        def __init__(self, user_agent="", timeout_ms=30_000):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def render(self, url: str):
            calls.append(url)
            return rendered_map[url], url, 200

    return FakeRenderer, calls


def test_crawl_render_js_auto_only_renders_spa_shells_and_always_renders_all(tmp_path, monkeypatch):
    sitemap = (
        '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        '<url><loc>https://example.pl/ssr/</loc></url>'
        '<url><loc>https://example.pl/spa/</loc></url></urlset>'
    )

    def fake_fetch(url, headers=None):
        if url.endswith("robots.txt"):
            return types.SimpleNamespace(ok=True, status_code=200, text="", content=b"", url=url, headers={"content-type": "text/plain"})
        if url.endswith("sitemap.xml"):
            return types.SimpleNamespace(ok=True, status_code=200, text=sitemap, content=sitemap.encode(), url=url, headers={"content-type": "application/xml"})
        body = SSR_PAGE if url.endswith("/ssr/") else SPA_SHELL
        return types.SimpleNamespace(ok=True, status_code=200, text=body, content=body.encode(), url=url, headers={"content-type": "text/html"})

    fake_cls, calls = make_fake_renderer({
        "https://example.pl/ssr/": SSR_PAGE,
        "https://example.pl/spa/": RENDERED_SPA,
    })
    set_data_root(tmp_path)
    monkeypatch.setattr(crawl_mod, "reachable", lambda base: base)
    monkeypatch.setattr(crawl_mod, "fetch", fake_fetch)
    monkeypatch.setattr(crawl_mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(render, "check_available", lambda: None)
    monkeypatch.setattr(render, "Renderer", fake_cls)

    pages = crawl_mod.crawl("example.pl", render_js="auto")
    assert calls == ["https://example.pl/spa/"]  # SSR page was not rendered unnecessarily
    by_url = {p["url"]: p for p in pages}
    assert "wyrenderowana przez JavaScript" in by_url["https://example.pl/spa/"]["text"]

    calls.clear()
    crawl_mod.crawl("example.pl", render_js="always")
    assert calls == ["https://example.pl/ssr/", "https://example.pl/spa/"]


def test_link_crawl_discovers_links_injected_by_js(tmp_path, monkeypatch):
    rendered_home = (
        '<html lang="pl"><head><title>Start SPA</title></head><body><main>'
        '<p>Strona główna z linkiem do <a href="/o-nas/">o nas</a>.</p></main></body></html>'
    )
    about = '<html lang="pl"><head><title>O nas</title></head><body><main><p>' + "Informacje o firmie. " * 20 + '</p></main></body></html>'

    def fake_fetch(url, headers=None):
        if url.endswith("robots.txt"):
            return types.SimpleNamespace(ok=True, status_code=200, text="", content=b"", url=url, headers={"content-type": "text/plain"})
        if url == "https://example.pl/":
            return types.SimpleNamespace(ok=True, status_code=200, text=SPA_SHELL, content=SPA_SHELL.encode(), url=url, headers={"content-type": "text/html"})
        if url == "https://example.pl/o-nas/":
            return types.SimpleNamespace(ok=True, status_code=200, text=about, content=about.encode(), url=url, headers={"content-type": "text/html"})
        return types.SimpleNamespace(ok=False, status_code=404, text="", content=b"", url=url, headers={})

    fake_cls, calls = make_fake_renderer({"https://example.pl/": rendered_home})
    set_data_root(tmp_path)
    monkeypatch.setattr(crawl_mod, "reachable", lambda base: base)
    monkeypatch.setattr(crawl_mod, "fetch", fake_fetch)
    monkeypatch.setattr(crawl_mod.time, "sleep", lambda s: None)
    monkeypatch.setattr(render, "check_available", lambda: None)
    monkeypatch.setattr(render, "Renderer", fake_cls)

    pages = crawl_mod.crawl("example.pl", follow_links=True, render_js="auto")
    assert [p["url"] for p in pages] == ["https://example.pl/", "https://example.pl/o-nas/"]
    assert calls == ["https://example.pl/"]


def test_verify_supports_render_js_on_spa_pages(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    set_data_root(tmp_path / "data")
    ddir = tmp_path / "data" / "example.pl"
    ddir.mkdir(parents=True)
    links = [{
        "source_url": "https://example.pl/spa/",
        "anchor": "audyt SEO",
        "target_url": "https://example.pl/uslugi/audyt/",
        "context": "Treść wyrenderowana przez JavaScript z linkiem do audyt SEO w akapicie.",
    }]
    (ddir / "links-for-agent.md").write_text(agent.agent_markdown("example.pl", links), encoding="utf-8")

    allow_all = urllib.robotparser.RobotFileParser()
    allow_all.parse([])
    monkeypatch.setattr(verify, "load_robots", lambda base: (allow_all, []))
    monkeypatch.setattr(verify.time, "sleep", lambda s: None)
    monkeypatch.setattr(verify, "fetch", lambda url: types.SimpleNamespace(
        status_code=200,
        text=SPA_SHELL if url.endswith("/spa/") else SSR_PAGE,
        url=url,
    ))
    fake_cls, calls = make_fake_renderer({"https://example.pl/spa/": RENDERED_SPA})
    monkeypatch.setattr(render, "check_available", lambda: None)
    monkeypatch.setattr(render, "Renderer", fake_cls)

    results = verify.verify("example.pl", render_js="auto")
    assert results[0]["status"] == "ok" and calls == ["https://example.pl/spa/"]
