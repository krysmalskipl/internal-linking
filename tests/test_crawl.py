import types

from internal_linking import crawl as crawl_mod
from internal_linking.common import read_jsonl, set_data_root

HTML = """<!doctype html><html lang="pl-PL"><head><title>Wpis - Serwis</title>
<meta name="description" content="Opis wpisu"><link rel="canonical" href="https://example.pl/wpis/"></head>
<body><header><nav><a href="/">Start</a><a href="/uslugi/">Usługi</a></nav></header>
<nav aria-label="Breadcrumb"><a href="/">Start</a><a href="/blog/">Blog</a></nav>
<main></main>
<article>
  <h1>Tytuł wpisu</h1>
  <h2>Nagłówek sekcji</h2>
  <p>Pierwszy akapit z <a href="/kontakt/">linkiem do kontaktu</a> w środku zdania.</p>
  <ul><li>Punkt listy o wymianie opon</li></ul>
  <pre><code>kod programu</code></pre>
</article>
<footer><a href="/regulamin/">Regulamin</a></footer></body></html>"""


def test_extract_blocks_links_and_language():
    p = crawl_mod.extract("https://example.pl/wpis/", HTML, "example.pl")
    assert p["lang"] == "pl"
    assert p["title"] == "Wpis - Serwis" and p["h1"] == "Tytuł wpisu" and p["meta"] == "Opis wpisu"
    # empty <main> next to the article: content comes from <article>
    assert "Pierwszy akapit" in p["text"] and "Regulamin" not in p["text"]
    tags = [b["tag"] for b in p["blocks"]]
    assert tags[:4] == ["h1", "h2", "p", "li"]
    para = p["blocks"][2]
    assert "¶" in para["text"] and "linkiem do kontaktu" not in para["text"]  # link text is off limits
    assert "linkiem do kontaktu" in para["raw"]                              # but kept for context
    assert all("kod programu" not in b["text"] for b in p["blocks"])
    assert p["content_links"] == ["example.pl/kontakt/"]
    assert set(p["breadcrumb_links"]) == {"example.pl/", "example.pl/blog/"}
    assert "example.pl/regulamin/" in p["other_links"]


def fake_fetch(pages: dict):
    def fetch(url):
        body = pages.get(url)
        if body is None:
            return types.SimpleNamespace(ok=False, status_code=404, text="", content=b"", url=url, headers={})
        kind = "application/xml" if url.endswith(".xml") else "text/plain" if url.endswith(".txt") else "text/html"
        return types.SimpleNamespace(ok=True, status_code=200, text=body, content=body.encode(), url=url,
                                     headers={"content-type": kind})
    return fetch


def test_crawl_respects_robots_txt(tmp_path, monkeypatch):
    sitemap = ('<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
               '<url><loc>https://example.pl/wpis/</loc></url>'
               '<url><loc>https://example.pl/prywatne/strona/</loc></url></urlset>')
    monkeypatch.setattr(crawl_mod, "fetch", fake_fetch({
        "https://example.pl/robots.txt": "User-agent: *\nDisallow: /prywatne/\nSitemap: https://example.pl/sitemap.xml",
        "https://example.pl/sitemap.xml": sitemap,
        "https://example.pl/wpis/": HTML,
        "https://example.pl/prywatne/strona/": HTML,
    }))
    monkeypatch.setattr(crawl_mod, "reachable", lambda base: None)
    monkeypatch.setattr(crawl_mod.time, "sleep", lambda s: None)
    set_data_root(tmp_path)
    pages = crawl_mod.crawl("example.pl")
    assert [p["url"] for p in pages] == ["https://example.pl/wpis/"]
    assert read_jsonl(tmp_path / "example.pl" / "pages.jsonl")[0]["url"] == "https://example.pl/wpis/"


def test_template_blocks_repeated_across_pages_are_removed():
    bar = {"tag": "p", "text": "Call us now ¶", "raw": "Call us now +44 20 000", "links": ["example.com/contact/"]}
    pages = []
    for i in range(5):
        own = {"tag": "p", "text": f"Unique article text number {i}.", "raw": f"Unique article text number {i}.",
               "links": ["example.com/guide/"] if i == 0 else []}
        pages.append({"url": f"https://example.com/{i}/", "lang": "en", "blocks": [bar, own],
                      "text": f"Call us now +44 20 000 Unique article text number {i}.", "text_free": "",
                      "content_links": ["example.com/contact/"] + own["links"], "other_links": []})
    assert crawl_mod.strip_boilerplate(pages) == 5
    first = pages[0]
    assert [b["raw"] for b in first["blocks"]] == ["Unique article text number 0."]
    assert first["text"] == "Unique article text number 0."
    assert first["content_links"] == ["example.com/guide/"]        # template link no longer counts as content
    assert "example.com/contact/" in first["other_links"]


def test_small_language_groups_are_left_alone():
    block = {"tag": "p", "text": "Same text", "raw": "Same text", "links": []}
    pages = [{"url": f"https://example.com/{i}/", "lang": "pl", "blocks": [block], "text": "Same text",
              "text_free": "", "content_links": [], "other_links": []} for i in range(3)]
    assert crawl_mod.strip_boilerplate(pages) == 0


def test_block_repeated_on_five_pages_is_template_even_in_a_big_site():
    bio = {"tag": "p", "text": "Author bio", "raw": "Author bio", "links": []}
    pages = [{"url": f"https://example.com/{i}/", "lang": "en", "text": "", "text_free": "", "content_links": [],
              "other_links": [], "blocks": ([bio] if i < 5 else []) + [
                  {"tag": "p", "text": f"Text {i}", "raw": f"Text {i}", "links": []}]} for i in range(40)]
    assert crawl_mod.strip_boilerplate(pages) == 5   # 5 of 40 pages is only 12%, still a template


def test_pages_without_a_charset_header_are_read_by_their_meta_charset(monkeypatch):
    import requests

    def response(body: bytes, content_type: str):
        r = requests.Response()
        r.status_code, r._content, r.headers["content-type"] = 200, body, content_type
        return r

    utf8 = "<html><head><meta charset='utf-8'></head><body>Sprawdź źródło</body></html>".encode()
    cp1250 = '<html><head><meta http-equiv="Content-Type" content="text/html; charset=windows-1250"></head>' \
             "<body>Sprawdź źródło</body></html>"
    for body, ctype in [(utf8, "text/html"), (cp1250.encode("cp1250"), "text/html"), (utf8, "text/html; charset=utf-8"),
                        ("<p>Sprawdź</p>".encode(), "text/html")]:
        monkeypatch.setattr(crawl_mod.session, "get", lambda url, timeout: response(body, ctype))
        assert "Sprawdź" in crawl_mod.fetch("https://example.pl/").text


def test_gzipped_and_namespaceless_sitemaps_are_parsed(monkeypatch):
    import gzip
    xml_ns = (b'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
              b'<url><loc>https://example.pl/gz/</loc></url></urlset>')
    xml_plain = b'<urlset><url><loc>https://example.pl/plain/</loc></url></urlset>'
    assert crawl_mod.parse_sitemap(gzip.compress(xml_ns)) is not None
    assert crawl_mod.parse_sitemap(b"\x1f\x8bnot-gzip") is None
    data = {"https://example.pl/s.xml.gz": gzip.compress(xml_ns), "https://example.pl/p.xml": xml_plain}
    monkeypatch.setattr(crawl_mod, "fetch", lambda url: types.SimpleNamespace(ok=True, content=data[url]))
    assert crawl_mod.sitemap_urls("https://example.pl/s.xml.gz") == ["https://example.pl/gz/"]
    assert crawl_mod.sitemap_urls("https://example.pl/p.xml") == ["https://example.pl/plain/"]


def test_fetch_retries_transient_status(monkeypatch):
    import requests
    bad = requests.Response()
    bad.status_code, bad._content, bad.headers["content-type"] = 503, b"", "text/html"
    good = requests.Response()
    good.status_code, good._content, good.headers["content-type"] = 200, b"<p>ok</p>", "text/html; charset=utf-8"
    replies = iter([bad, good])
    waits = []
    monkeypatch.setattr(crawl_mod.session, "get", lambda url, timeout: next(replies))
    monkeypatch.setattr(crawl_mod.time, "sleep", waits.append)
    r = crawl_mod.fetch("https://example.pl/a/")
    assert r is not None and r.status_code == 200 and len(waits) == 1


def test_removing_excerpts_does_not_depend_on_the_order_of_a_set():
    """A listing quotes one text found on pages 0 and 1 and one found on pages 1 and 2. Taken for
    quotes of two pages they are excerpts, taken for two quotes of page 1 they stay - and Python
    orders a set of strings differently in every process."""
    import os
    import subprocess
    import sys

    program = """
import json, sys
sys.path.insert(0, "tests")
from conftest import page
from internal_linking.crawl import strip_excerpts
first = "Oferujemy kompleksowe usługi remontowe dla domów i mieszkań w całej okolicy miasta"
second = "Wymiana instalacji elektrycznej w starym budownictwie wymaga zgody i projektu technicznego"
def with_texts(url, *texts, **kw):
    return page(url, url, "", blocks=[{"tag": "p", "text": t, "raw": t} for t in texts], **kw)
urls = [f"example.pl/p{n}/" for n in range(3)]
pages = [with_texts("https://" + u, *texts) for u, texts in zip(urls, ([first], [first, second], [second]))]
pages.append(with_texts("https://example.pl/lista/", first, second, "Własny tekst listy.", content_links=urls))
strip_excerpts(pages, 5)
print(json.dumps([b["raw"] for b in pages[-1]["blocks"]], ensure_ascii=False))
"""
    runs = [subprocess.Popen([sys.executable, "-c", program], stdout=subprocess.PIPE, text=True, encoding="utf-8",
                             env={**os.environ, "PYTHONHASHSEED": str(seed), "PYTHONIOENCODING": "utf-8"}) for seed in range(1, 9)]
    results = {run.communicate()[0].strip() for run in runs}
    assert results == {'["Własny tekst listy."]'}


def test_apply_charset_falls_back_on_unknown_encoding():
    import requests

    r = requests.Response()
    r.status_code = 200
    r.headers["content-type"] = "text/html"
    r._content = b'<html><head><meta charset="totally-fake-charset-999"></head><body>Cze\xc5\x9b\xc4\x87</body></html>'
    crawl_mod.apply_charset(r)
    assert r.encoding == "utf-8" and "Cześć" in r.text


def test_reachable_falls_back_to_www(monkeypatch):
    import requests

    tried = []

    def fake_get(url, timeout):
        tried.append(url)
        if url == "https://example.pl":
            raise requests.exceptions.SSLError("CERTIFICATE_VERIFY_FAILED")
        return types.SimpleNamespace(status_code=200)

    monkeypatch.setattr(crawl_mod.session, "get", fake_get)
    assert crawl_mod.reachable("https://example.pl") == "https://www.example.pl"
    assert tried == ["https://example.pl", "https://www.example.pl"]


def test_crawl_respects_x_robots_tag_max_pages_and_resume(tmp_path, monkeypatch):
    from internal_linking.common import write_jsonl

    sitemap = (
        '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        '<url><loc>https://example.pl/p1/</loc></url>'
        '<url><loc>https://example.pl/p2/</loc></url>'
        '<url><loc>https://example.pl/p3/</loc></url>'
        '<url><loc>https://example.pl/p4/</loc></url></urlset>'
    )
    html = lambda n: f'<html lang="pl"><head><title>Strona {n}</title></head><body><main><p>Treść strony numer {n}.</p></main></body></html>'
    fetched = []

    def fake(url):
        fetched.append(url)
        if url.endswith("robots.txt"):
            return types.SimpleNamespace(ok=True, status_code=200, text="", content=b"", url=url, headers={"content-type": "text/plain"})
        if url.endswith("sitemap.xml"):
            return types.SimpleNamespace(ok=True, status_code=200, text=sitemap, content=sitemap.encode(), url=url, headers={"content-type": "application/xml"})
        if url.endswith("/p2/"):
            body = html(2)
            return types.SimpleNamespace(ok=True, status_code=200, text=body, content=body.encode(), url=url,
                                         headers={"content-type": "text/html", "x-robots-tag": "noindex, nofollow"})
        n = url.rstrip("/")[-1]
        body = html(n)
        return types.SimpleNamespace(ok=True, status_code=200, text=body, content=body.encode(), url=url,
                                     headers={"content-type": "text/html"})

    set_data_root(tmp_path)
    monkeypatch.setattr(crawl_mod, "reachable", lambda base: base)
    monkeypatch.setattr(crawl_mod, "fetch", fake)
    monkeypatch.setattr(crawl_mod.time, "sleep", lambda s: None)

    pages = crawl_mod.crawl("example.pl", max_pages=2)
    assert [p["url"] for p in pages] == ["https://example.pl/p1/", "https://example.pl/p3/"]
    assert "https://example.pl/p4/" not in fetched
    assert not (tmp_path / "example.pl" / crawl_mod.PARTIAL_FILE).exists()

    partial = tmp_path / "example.pl" / crawl_mod.PARTIAL_FILE
    write_jsonl(partial, [pages[0], {"_skip": "https://example.pl/p2/", "reason": "noindex (X-Robots-Tag)"}])
    fetched.clear()
    resumed = crawl_mod.crawl("example.pl", resume=True)
    assert [p["url"] for p in resumed] == [
        "https://example.pl/p1/",
        "https://example.pl/p3/",
        "https://example.pl/p4/",
    ]
    assert "https://example.pl/p1/" not in fetched and "https://example.pl/p2/" not in fetched
    assert not partial.exists()


def test_incremental_crawl_reuses_by_lastmod_and_304_and_updates_changed(tmp_path, monkeypatch):
    sitemap_v1 = (
        '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        '<url><loc>https://example.pl/p1/</loc><lastmod>2026-10-01</lastmod></url>'
        '<url><loc>https://example.pl/p2/</loc></url>'
        '<url><loc>https://example.pl/p3/</loc></url></urlset>'
    )
    sitemap_v2 = (
        '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        '<url><loc>https://example.pl/p1/</loc><lastmod>2026-10-01</lastmod></url>'
        '<url><loc>https://example.pl/p2/</loc></url>'
        '<url><loc>https://example.pl/p3/</loc></url>'
        '<url><loc>https://example.pl/p4/</loc><lastmod>2026-12-01</lastmod></url></urlset>'
    )
    html = lambda title, body: f'<html lang="pl"><head><title>{title}</title></head><body><main><p>{body}</p></main></body></html>'
    state = {"v": 1, "calls": []}

    def fake(url, headers=None):
        state["calls"].append((url, dict(headers or {})))
        if url.endswith("robots.txt"):
            return types.SimpleNamespace(ok=True, status_code=200, text="", content=b"", url=url, headers={"content-type": "text/plain"})
        if url.endswith("sitemap.xml"):
            sm = sitemap_v1 if state["v"] == 1 else sitemap_v2
            return types.SimpleNamespace(ok=True, status_code=200, text=sm, content=sm.encode(), url=url, headers={"content-type": "application/xml"})
        if url.endswith("/p2/") and (headers or {}).get("If-None-Match") == '"etag-p2"' and (headers or {}).get("If-Modified-Since") == "Mon, 01 Oct 2026 00:00:00 GMT":
            return types.SimpleNamespace(ok=False, status_code=304, text="", content=b"", url=url, headers={})
        if url.endswith("/p3/") and state["v"] == 2:
            body = html("Strona 3 nowa", "Zaktualizowana treść trzeciej strony.")
            return types.SimpleNamespace(ok=True, status_code=200, text=body, content=body.encode(), url=url,
                                         headers={"content-type": "text/html", "etag": '"etag-p3-v2"'})
        slug = url.rstrip("/").split("/")[-1]
        body = html(f"Strona {slug}", f"Treść strony {slug}.")
        hdrs = {"content-type": "text/html"}
        if slug == "p2":
            hdrs.update({"etag": '"etag-p2"', "last-modified": "Mon, 01 Oct 2026 00:00:00 GMT"})
        elif slug == "p3":
            hdrs["etag"] = '"etag-p3-v1"'
        return types.SimpleNamespace(ok=True, status_code=200, text=body, content=body.encode(), url=url, headers=hdrs)

    set_data_root(tmp_path)
    monkeypatch.setattr(crawl_mod, "reachable", lambda base: base)
    monkeypatch.setattr(crawl_mod, "fetch", fake)
    monkeypatch.setattr(crawl_mod.time, "sleep", lambda s: None)

    first = crawl_mod.crawl("example.pl")
    assert [p["url"] for p in first] == ["https://example.pl/p1/", "https://example.pl/p2/", "https://example.pl/p3/"]
    assert first[0]["lastmod"] == "2026-10-01" and first[1]["etag"] == '"etag-p2"'

    state["v"] = 2
    state["calls"].clear()
    second = crawl_mod.crawl("example.pl", incremental=True)
    by_url = {p["url"]: p for p in second}
    assert set(by_url) == {"https://example.pl/p1/", "https://example.pl/p2/", "https://example.pl/p3/", "https://example.pl/p4/"}
    called_urls = [u for u, _ in state["calls"]]
    assert "https://example.pl/p1/" not in called_urls  # reused via unchanged lastmod without HTTP request
    assert by_url["https://example.pl/p2/"]["text"] == "Treść strony p2."  # reused via 304
    assert "Zaktualizowana treść" in by_url["https://example.pl/p3/"]["text"]  # refreshed on 200
    assert by_url["https://example.pl/p4/"]["lastmod"] == "2026-12-01"


def test_crawl_falls_back_to_following_links_when_no_sitemap_exists(tmp_path, monkeypatch):
    site_html = {
        "https://example.pl/": (
            '<html lang="pl"><head><title>Start</title></head><body><main><p>Strona główna '
            '<a href="/o-nas/">O nas</a> <a href="/blog/">Blog</a> <a href="/prywatne/">Prywatne</a> '
            '<a href="/plik.pdf">PDF</a> <a href="/blog/?sort=asc">Sort</a> '
            '<a href="https://zewnetrzna.pl/">Inna</a></p></main></body></html>'
        ),
        "https://example.pl/o-nas/": (
            '<html lang="pl"><head><title>O nas</title></head><body><main><p>Informacje o firmie.</p></main></body></html>'
        ),
        "https://example.pl/blog/": (
            '<html lang="pl"><head><title>Blog</title><meta name="robots" content="noindex, follow"></head>'
            '<body><main><p>Lista wpisów: <a href="/blog/wpis/">Wpis</a></p></main></body></html>'
        ),
        "https://example.pl/blog/wpis/": (
            '<html lang="pl"><head><title>Wpis</title></head><body><main>'
            '<p>Treść wpisu i <a href="/blog/gleboki/">głębsza strona</a>.</p></main></body></html>'
        ),
        "https://example.pl/blog/gleboki/": (
            '<html lang="pl"><head><title>Głęboki</title></head><body><main><p>Za głęboko.</p></main></body></html>'
        ),
        "https://example.pl/prywatne/": (
            '<html lang="pl"><head><title>Prywatne</title></head><body><main><p>Tajne.</p></main></body></html>'
        ),
    }

    def fake(url, headers=None):
        if url.endswith("robots.txt"):
            txt = "User-agent: *\nDisallow: /prywatne/\n"
            return types.SimpleNamespace(ok=True, status_code=200, text=txt, content=txt.encode(), url=url, headers={"content-type": "text/plain"})
        body = site_html.get(url)
        if body is None:
            return types.SimpleNamespace(ok=False, status_code=404, text="", content=b"", url=url, headers={})
        return types.SimpleNamespace(ok=True, status_code=200, text=body, content=body.encode(), url=url,
                                     headers={"content-type": "text/html", "etag": f'"{url}"'})

    set_data_root(tmp_path)
    monkeypatch.setattr(crawl_mod, "reachable", lambda base: base)
    monkeypatch.setattr(crawl_mod, "fetch", fake)
    monkeypatch.setattr(crawl_mod.time, "sleep", lambda s: None)

    pages = crawl_mod.crawl("example.pl", max_depth=2)
    # /blog/ is noindex,follow -> not saved, but /blog/wpis/ (depth 2) IS discovered; /blog/gleboki/ (depth 3) is beyond max_depth
    assert [p["url"] for p in pages] == [
        "https://example.pl/",
        "https://example.pl/o-nas/",
        "https://example.pl/blog/wpis/",
    ]

    # Incremental link crawl: 304 responses still traverse saved links
    def fake_304(url, headers=None):
        if url.endswith("robots.txt"):
            return fake(url)
        if (headers or {}).get("If-None-Match") == f'"{url}"':
            return types.SimpleNamespace(ok=False, status_code=304, text="", content=b"", url=url, headers={})
        return fake(url)

    monkeypatch.setattr(crawl_mod, "fetch", fake_304)
    pages_inc = crawl_mod.crawl("example.pl", follow_links=True, incremental=True, max_depth=2)
    assert [p["url"] for p in pages_inc] == [
        "https://example.pl/",
        "https://example.pl/o-nas/",
        "https://example.pl/blog/wpis/",
    ]
