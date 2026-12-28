"""Broken internal links: links in the content to pages of the site that do not load, and the page
each was most likely meant for.

A link in a page's content to an address of the same site that is not among the crawled pages is
checked with one request to the address exactly as written (www, query and trailing slash matter to
some servers): 404 or 410 is broken, and so is a "soft 404" - a 200 whose title says the page was
not found ("Wpis nie znaleziony", "Page not found"), which many CMSs serve for a missing post. An
article about 404 errors, with that in its own address, is not one. A redirect to a working page or
any other answer is left alone. The answer is cached in
data/<domain>/link_status.jsonl for a week. For a broken link the tool picks the crawled page whose
title, H1 or slug best matches the link text and the old address (an old slug usually still names
the topic), so the fix is to change the address, not to add a new link - and a new suggestion for
the same pair is dropped.

Results: broken_links.csv, the report's "Broken links" tab and a section in links-for-agent.md.
"""
import re
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import requests

from .anchors import content_words, same_word
from .common import append_jsonl, norm_url, now, parallel, read_jsonl, write_csv
from .crawl import UA, session
from .jev.client import short_error

FILES = re.compile(r"\.(pdf|jpe?g|png|gif|webp|avif|svg|zip|rar|docx?|xlsx?|pptx?|mp4|mp3|webm|xml|txt)$", re.I)
BROKEN = {404, 410}
NOT_FOUND = re.compile(r"<title[^>]*>[^<]*(\b404\b|not found|nie znalezion|nie istnieje|nie ma takiej strony|page does not exist)",
                       re.I)
# an address that names the topic itself ("/blog/blad-404-co-to/"): the page is about 404, not missing
ABOUT_404 = re.compile(r"404|not-found|nie-znalezion|nie-istnieje|does-not-exist", re.I)
NOINDEX = re.compile(r"<meta[^>]+name=[\"']?robots[\"']?[^>]*noindex", re.I)
MAX_AGE = timedelta(days=7)
CACHE = "link_status.jsonl"
MIN_COVER = 0.5   # share of the target's name words the link text and old address must contain
FIELDS = ["source_url", "source_title", "anchor", "broken_url", "status", "suggested_url", "suggested_title", "context"]


def unknown_links(pages: list[dict]) -> list[dict]:
    """Links in content blocks to addresses of the site that are not crawled pages (files excluded).
    `href` is the normalised address, `url` the one a visitor opens."""
    crawled = {norm_url(p["url"]) for p in pages}
    inner = [p["url"] for p in pages if urlsplit(p["url"]).path.strip("/")]
    slash = sum(u.endswith("/") for u in inner) * 2 >= len(inner)  # does this site end its addresses with one?
    out = []
    for i, p in enumerate(pages):
        for b, block in enumerate(p.get("blocks", [])):
            for target, text, *written in block.get("anchors", []):
                if target not in crawled and not FILES.search(target.rstrip("/")):
                    out.append({"page": i, "block": b, "href": target, "anchor": text,
                                "url": written[0] if written else rebuilt(target, p["url"], slash)})
    return out


def rebuilt(target: str, page_url: str, slash: bool) -> str:
    """The address of a link in pages crawled by 0.7.0 or older, which kept only its normalised form:
    the scheme and host of the page it stands on, a trailing slash when the site's pages have one."""
    page, path = urlsplit(page_url), target.partition("/")[2]
    return f"{page.scheme}://{page.netloc}/{path if slash else path.rstrip('/')}"


def says_not_found(url: str, html: str) -> bool:
    """A 200 answer that is a "page not found" page: its title says so - unless the address asked for
    is about that very topic and the page wants to be indexed."""
    head = html[:20000]
    return bool(NOT_FOUND.search(head)) and (not ABOUT_404.search(urlsplit(url).path) or bool(NOINDEX.search(head)))


_ORIG_GET = session.get
_local = threading.local()
MAX_WORKERS = 6


def _get(url: str):
    if session.get is not _ORIG_GET:
        return session.get(url, timeout=20, allow_redirects=True)
    s = getattr(_local, "session", None)
    if s is None:
        s = requests.Session()
        s.headers["User-Agent"] = UA
        _local.session = s
    return s.get(url, timeout=20, allow_redirects=True)


class _RateLimiter:
    """Spaces request starts by `delay` seconds across worker threads without serialising slow responses."""

    def __init__(self, delay: float):
        self.delay = max(0.0, delay)
        self.lock = threading.Lock()
        self.next_at = 0.0

    def wait(self) -> None:
        if self.delay <= 0:
            return
        with self.lock:
            t = time.monotonic()
            sleep_for = max(0.0, self.next_at - t)
            self.next_at = max(t, self.next_at) + self.delay
        if sleep_for > 0:
            time.sleep(sleep_for)


def statuses(urls: set[str], ddir: Path, delay: float = 0.5, workers: int = 4) -> dict[str, dict]:
    """Address → {status, final}: from the cache when checked within a week, else one GET each."""
    from .crawl import apply_charset

    cache = {}
    for r in read_jsonl(ddir / CACHE):
        cache[r["url"]] = r
    fresh = datetime.now().astimezone() - MAX_AGE

    def is_fresh(entry: dict) -> bool:
        dt = datetime.fromisoformat(entry["checked"])
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=fresh.tzinfo)
        return dt >= fresh

    todo = sorted(u for u in urls if u not in cache or not is_fresh(cache[u]))
    if todo:
        print(f"checking {len(todo)} links to pages outside the crawl ({len(urls) - len(todo)} checked this week)...")

    limiter = _RateLimiter(delay)

    def check_one(u: str) -> dict | None:
        limiter.wait()
        try:
            r = _get(u)
            apply_charset(r)
            soft = r.status_code == 200 and says_not_found(u, r.text)
            return {"url": u, "status": "soft 404" if soft else r.status_code, "final": norm_url(r.url), "checked": now()}
        except requests.RequestException as e:
            print(f"  ! {u}: {short_error(e)}")
            return None

    n_workers = max(1, min(workers, MAX_WORKERS, len(todo))) if todo else 1
    if n_workers == 1:
        for u in todo:
            row = check_one(u)
            if row is not None:
                append_jsonl(ddir / CACHE, row)
                cache[u] = row
    else:
        with closing(parallel(check_one, todo, n_workers)) as results:
            for u, row, err in results:
                if err is not None:
                    print(f"  ! {u}: {short_error(err)}")
                    continue
                if row is not None:
                    append_jsonl(ddir / CACHE, row)
                    cache[u] = row
    return {u: cache[u] for u in urls if u in cache}


def name_words(text: str, lang: str) -> list[str]:
    return content_words(text, lang)


def suggest(link_text: str, href: str, pages: list[dict], titles: list[str], lang: str,
            skip: set[int] = frozenset()) -> int | None:
    """The crawled page whose title, H1 or slug is best covered by the link text and the old
    address's last segment; None when no page has at least MIN_COVER of its name words there."""
    clue = name_words(link_text + " " + href.rstrip("/").rsplit("/", 1)[-1], lang)
    best, best_key = None, None
    for j, p in enumerate(pages):
        if p.get("lang") != lang or j in skip:
            continue
        slug = p["url"].rstrip("/").rsplit("/", 1)[-1]
        for name in (titles[j], p.get("h1", ""), slug):
            words = name_words(name, lang)
            if not words:
                continue
            cover = sum(any(same_word(w, c) for c in clue) for w in words) / len(words)
            key = (cover, len(words))
            if cover >= MIN_COVER and (best_key is None or key > best_key):
                best, best_key = j, key
    return best


def find(site: dict, ddir: Path, delay: float = 0.5, workers: int = 4) -> list[dict]:
    """Broken links in the content of the crawled pages, each with its likely intended page."""
    from .jev.pairs import context

    pages, titles = site["pages"], site["titles"]
    links = unknown_links(pages)
    if not links:
        return []
    status = statuses({x["url"] for x in links}, ddir, delay, workers=workers)
    crawled = {norm_url(p["url"]) for p in pages}
    out = []
    for x in links:
        s = status.get(x["url"])
        if not s or (s["status"] not in BROKEN and s["status"] != "soft 404") or s["final"] in crawled:
            continue
        src = pages[x["page"]]
        j = suggest(x["anchor"], x["href"], pages, titles, src["lang"], site["archives"])
        out.append({"source_url": src["url"], "source_title": titles[x["page"]], "anchor": x["anchor"],
                    "broken_url": x["url"], "status": s["status"],
                    "suggested_url": pages[j]["url"] if j is not None else "",
                    "suggested_title": titles[j] if j is not None else "",
                    "context": context(src["blocks"][x["block"]], x["anchor"])})
    return out


def write(ddir: Path, broken: list[dict]) -> None:
    write_csv(ddir / "broken_links.csv", broken, FIELDS)


def load(ddir: Path) -> list[dict]:
    from .common import read_csv

    path = ddir / "broken_links.csv"
    return read_csv(path) if path.exists() else []
