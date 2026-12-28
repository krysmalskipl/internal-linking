"""Broken internal links: found in the content, checked once, repaired instead of doubled (no network)."""
import types

from internal_linking import agent, broken, pipeline
from internal_linking.common import read_jsonl
from internal_linking.config import load_config

from conftest import page

CFG = {**load_config(), "min_words": 0}
OLD = "example.pl/blog/robots.txt-w-2026-jak-skonfigurowac-(gptbot,-claudebot"


def site_with_a_broken_link() -> dict:
    text = "Zweryfikuj reguły pliku robots. Zobacz jak skonfigurować robots.txt pod crawlery AI w praktyce."
    src = page("https://example.pl/blog/aeo/", "AEO kontra SEO", text, blocks=[
        {"tag": "p", "text": text, "raw": text, "links": [OLD],
         "anchors": [[OLD, "jak skonfigurować robots.txt pod crawlery AI"], ["example.pl/plik.pdf", "PDF"]]}])
    robots = page("https://example.pl/blog/robots-txt-crawlery-ai-2026/", "Robots.txt a boty AI w 2026", "Treść o robots.txt.")
    other = page("https://example.pl/blog/lazy-loading/", "Lazy loading obrazów", "Treść o lazy loading.")
    return pipeline.prepare([src, robots, other], CFG)


def answers(monkeypatch, status: int, final: str | None = None, html: str = "<title>Strona</title>"):
    calls = []

    def get(url, timeout, allow_redirects):
        calls.append(url)
        return types.SimpleNamespace(status_code=status, url=final or url, text=html)
    monkeypatch.setattr(broken.session, "get", get)
    monkeypatch.setattr(broken.time, "sleep", lambda s: None)
    return calls


def test_a_404_link_is_found_with_the_page_it_was_meant_for(tmp_path, monkeypatch):
    calls = answers(monkeypatch, 404)
    found = broken.find(site_with_a_broken_link(), tmp_path)
    assert calls == [f"https://{OLD}"]  # files (the PDF) are not checked
    assert len(found) == 1
    b = found[0]
    assert b["status"] == 404 and b["anchor"] == "jak skonfigurować robots.txt pod crawlery AI"
    assert b["suggested_url"] == "https://example.pl/blog/robots-txt-crawlery-ai-2026/"
    assert "robots.txt pod crawlery AI" in b["context"]
    # checked once a week: a second run sends nothing
    broken.find(site_with_a_broken_link(), tmp_path)
    assert len(calls) == 1 and read_jsonl(tmp_path / broken.CACHE)[0]["status"] == 404


def test_a_redirect_to_a_working_page_or_another_answer_is_not_broken(tmp_path, monkeypatch):
    answers(monkeypatch, 200, "https://example.pl/blog/robots-txt-crawlery-ai-2026/")
    assert broken.find(site_with_a_broken_link(), tmp_path) == []
    answers(monkeypatch, 503)  # a server error is not proof the page is gone
    (tmp_path / "fresh").mkdir()
    assert broken.find(site_with_a_broken_link(), tmp_path / "fresh") == []


def test_a_not_found_page_served_with_200_is_broken_too(tmp_path, monkeypatch):
    answers(monkeypatch, 200, html='<html><head><title>Wpis nie znaleziony - Example</title><meta name="robots" content="noindex">')
    found = broken.find(site_with_a_broken_link(), tmp_path)
    assert [b["status"] for b in found] == ["soft 404"]
    answers(monkeypatch, 200, html="<title>Jak skonfigurować robots.txt</title>")  # a real page outside the sitemap
    (tmp_path / "real").mkdir()
    assert broken.find(site_with_a_broken_link(), tmp_path / "real") == []


def test_the_agent_file_lists_the_repairs_and_verify_still_reads_it(tmp_path):
    b = {"source_url": "https://example.pl/blog/aeo/", "anchor": "robots.txt pod crawlery AI", "status": 404,
         "broken_url": f"https://{OLD}", "suggested_url": "https://example.pl/blog/robots-txt-crawlery-ai-2026/",
         "suggested_title": "Robots.txt a boty AI", "context": "…robots.txt pod crawlery AI…"}
    link = {"source_url": "https://example.pl/a/", "anchor": "lazy loading", "target_url": "https://example.pl/b/",
            "context": "o lazy loading"}
    md = agent.agent_markdown("example.pl", [link], broken=[b])
    assert "## Broken links to repair" in md and "→ change to `/blog/robots-txt-crawlery-ai-2026/`" in md
    (tmp_path / "links.md").write_text(md, encoding="utf-8")
    assert [r["anchor"] for r in agent.read_links(tmp_path / "links.md")] == ["lazy loading"]


def test_run_repairs_a_broken_link_instead_of_adding_a_new_one(tmp_path, monkeypatch):
    from internal_linking import cli
    from internal_linking.common import read_csv, write_jsonl
    from internal_linking.jev import pairs

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.setattr(pairs, "judge", lambda state, lang: {"answers": {
        "kontekst": {"noul": 0.9}, "anchor": {"noul": 0.9}, "wartosc": {"score": 3.0}, "kanibalizacja": {"noul": 0.1},
        "powod": {"choice": "ok", "probabilities": {"ok": 0.97}}}})
    ddir = tmp_path / "data" / "example.pl"
    ddir.mkdir(parents=True)
    (tmp_path / "config.json").write_text('{"min_words": 0}', encoding="utf-8")
    pages = site_with_a_broken_link()["pages"]
    pages[0]["blocks"].append({"tag": "p", "text": "Dobrze ustawione Robots.txt a boty AI to podstawa.",
                               "raw": "Dobrze ustawione Robots.txt a boty AI to podstawa."})
    write_jsonl(ddir / "pages.jsonl", pages)
    pair = ("https://example.pl/blog/aeo/", "https://example.pl/blog/robots-txt-crawlery-ai-2026/")

    answers(monkeypatch, 200, "https://example.pl/")  # the old address works: the phrase match is proposed
    cli.main(["--data-dir", "data", "run", "--domain", "example.pl", "--no-crawl", "--no-embeddings"])
    assert pair in {(r["source_url"], r["target_url"]) for r in read_csv(ddir / "recommendations.csv")}
    assert not (ddir / "broken_links.csv").exists()

    (ddir / broken.CACHE).unlink()
    answers(monkeypatch, 404)  # now it is gone: repair it, no second link to the same page
    cli.main(["--data-dir", "data", "run", "--domain", "example.pl", "--no-crawl", "--no-embeddings"])
    assert pair not in {(r["source_url"], r["target_url"]) for r in read_csv(ddir / "recommendations.csv")}
    assert read_csv(ddir / "broken_links.csv")[0]["suggested_url"] == pair[1]
    assert "## Broken links to repair" in (ddir / "links-for-agent.md").read_text(encoding="utf-8")
    assert "Broken links" in (ddir / "report.html").read_text(encoding="utf-8")


def test_soft_404_without_charset_header_and_naive_cached_timestamp(tmp_path, monkeypatch):
    import json
    import requests
    from datetime import datetime

    r = requests.Response()
    r.status_code = 200
    r.url = f"https://{OLD}"
    r.headers["content-type"] = "text/html"
    r._content = "<html><head><meta charset='utf-8'><title>Nie znaleziono strony</title></head></html>".encode()
    calls = []

    def fake_get(url, timeout, allow_redirects):
        calls.append(url)
        return r

    monkeypatch.setattr(broken.session, "get", fake_get)
    monkeypatch.setattr(broken.time, "sleep", lambda s: None)
    found = broken.find(site_with_a_broken_link(), tmp_path)
    assert [b["status"] for b in found] == ["soft 404"] and len(calls) == 1

    # rewrite cached entry with a naive timestamp from today - must not raise TypeError
    naive = datetime.now().isoformat(timespec="minutes")
    (tmp_path / broken.CACHE).write_text(
        json.dumps({"url": f"https://{OLD}", "status": "soft 404", "final": OLD, "checked": naive}) + "\n", encoding="utf-8")
    found_again = broken.find(site_with_a_broken_link(), tmp_path)
    assert [b["status"] for b in found_again] == ["soft 404"] and len(calls) == 1


def linked_page(href: str, domain: str = "www.example.pl") -> dict:
    """A site of two pages, the first with one link in its content, crawled by the current version."""
    from internal_linking.crawl import extract

    html = f"""<html lang="pl"><head><title>Kontakt z firmą</title></head><body><main><h1>Kontakt z firmą</h1>
    <p>Szczegóły znajdziesz tutaj: <a href="{href}">zobacz stronę</a> i napisz do nas.</p></main></body></html>"""
    pages = [extract(f"https://{domain}/o-nas", html, domain),
             page(f"https://{domain}/oferta", "Oferta", "Treść oferty.")]
    return pipeline.prepare(pages, CFG)


def test_a_link_is_checked_at_the_address_a_visitor_opens(tmp_path, monkeypatch):
    calls = answers(monkeypatch, 404)
    found = broken.find(linked_page("/kontakt?lang=pl#formularz"), tmp_path)
    assert calls == ["https://www.example.pl/kontakt?lang=pl"]   # www, query, no added slash, no fragment
    assert found[0]["broken_url"] == "https://www.example.pl/kontakt?lang=pl"


def test_links_of_an_older_crawl_get_the_address_form_of_the_site(tmp_path, monkeypatch):
    for n, (home, inner, expected) in enumerate([
            ("https://www.example.pl/", "https://www.example.pl/oferta", "https://www.example.pl/stara"),
            ("https://example.pl/", "https://example.pl/oferta/", "https://example.pl/stara/")]):
        old = page(home, "Start", "Tekst.", blocks=[{"tag": "p", "text": "Tekst.", "raw": "Tekst.",
                                                    "anchors": [["example.pl/stara/", "stara strona"]]}])
        calls = answers(monkeypatch, 404)
        (tmp_path / str(n)).mkdir()
        broken.find(pipeline.prepare([old, page(inner, "Oferta", "Treść.")], CFG), tmp_path / str(n))
        assert calls == [expected]


def test_an_article_about_404_errors_is_not_a_missing_page(tmp_path, monkeypatch):
    title = "<title>Błąd 404 - co to jest i jak go naprawić</title>"
    noindex = title + '<meta name="robots" content="noindex, follow">'
    for n, (href, html, broken_too) in enumerate([
            ("/blog/blad-404", title, False),
            ("/blog/blad-404", noindex, True),        # not meant to be found: the error page itself
            ("/blog/stary-wpis", title, True)]):      # another address answered with the error page
        answers(monkeypatch, 200, html=html)
        (tmp_path / str(n)).mkdir()
        assert bool(broken.find(linked_page(href), tmp_path / str(n))) is broken_too, (href, html)


def test_a_broken_link_named_by_an_acronym_gets_its_page():
    pages = [page("https://example.pl/blog/eeat-poradnik/", "E-E-A-T: poradnik", "Tekst."),
             page("https://example.pl/blog/linki/", "Zdobywanie linków", "Tekst.")]
    titles = [p["title"] for p in pages]
    assert broken.suggest("sygnały E-E-A-T", "example.pl/blog/stary-wpis/", pages, titles, "pl") == 0
    assert broken.suggest("tutaj", "example.pl/blog/e-e-a-t/", pages, titles, "pl") == 0


def test_parallel_broken_link_checks_cache_every_url(tmp_path, monkeypatch):
    urls = {f"https://example.pl/old-{i}/" for i in range(8)}
    calls = answers(monkeypatch, 404)
    res = broken.statuses(urls, tmp_path, delay=0.0, workers=4)
    assert set(res) == urls and len(calls) == 8
    assert all(r["status"] == 404 for r in res.values())
    assert len(read_jsonl(tmp_path / broken.CACHE)) == 8
