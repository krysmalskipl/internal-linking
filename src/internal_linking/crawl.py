"""Sitemap or link-following crawl → data/<domain>/pages.jsonl.

For every page in the sitemap (or discovered by following internal links when --follow-links is set
or no sitemap exists): title, H1, meta description, language, the main content as text, typed content
blocks (paragraph, list item, heading...) and internal links - in the content, in breadcrumbs and
everywhere else (menu, footer, sidebar). Template blocks repeated across pages are then removed from
the content (strip_boilerplate), so any theme works without configuration, and so are excerpts of
other pages on listings - tag, category and blog index pages (strip_excerpts).

Supports incremental re-crawls (--incremental) using sitemap <lastmod> and HTTP conditional requests
(ETag / Last-Modified → 304 Not Modified), as well as checkpointing/resume (--resume). Respects
robots.txt Disallow rules and Crawl-delay for the "internal-linking" user agent.
"""
import codecs
import gzip
import re
import time
import xml.etree.ElementTree as ET
from collections import Counter, deque
from urllib import robotparser
from urllib.parse import urldefrag, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from . import __version__, render
from .common import append_jsonl, data_dir, is_internal, norm_url, read_jsonl, write_jsonl
from .jev.client import retry_after, short_error

ROBOTS_AGENT = "internal-linking"
UA = f"Mozilla/5.0 (compatible; {ROBOTS_AGENT}/{__version__}; +https://github.com/krysmalskipl/internal-linking)"
NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
LINK_MARK = "¶"  # boundary in block text: an existing link, code, or the end of a block
BLOCKS = ["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "td", "th", "dt", "dd", "blockquote", "figcaption"]
BOILERPLATE = ["script", "style", "noscript", "nav", "header", "footer", "aside", "form", "iframe", "svg"]
BREADCRUMB_HINTS = ("breadcrumb", "okruszk")
BOILERPLATE_SHARE = 0.3  # a block repeated on this share of pages (min. 3) is part of the template...
BOILERPLATE_PAGES = 5    # ...and so is one repeated verbatim on this many pages
EXCERPT_WORDS = 8        # a block this long that repeats another page's description or text is an excerpt
TRUNCATED = re.compile(r"\s*(?:…|\.\.\.|\[(?:…|\.\.\.)\]|czytaj dalej|czytaj więcej|read more|continue reading)\s*$")
TRANSIENT_STATUSES = {429, 500, 502, 503, 504}

session = requests.Session()
session.headers["User-Agent"] = UA


META_CHARSET = re.compile(rb"""<meta[^>]+charset=["']?\s*([\w-]+)""", re.I)
PARTIAL_FILE = "pages.partial.jsonl"
NON_HTML_EXT = re.compile(
    r"\.(pdf|jpe?g|png|gif|webp|avif|svg|ico|zip|rar|7z|tar|gz|docx?|xlsx?|pptx?|mp4|mp3|wav|webm|ogg|xml|txt|css|js|json|woff2?|ttf|eot)$",
    re.I,
)
DEFAULT_LINK_CRAWL_MAX_PAGES = 500
DEFAULT_MAX_DEPTH = 5


def apply_charset(r) -> None:
    """Sets r.encoding from <meta charset> (else UTF-8) when the HTTP header omits it,
    ignoring unknown/invalid codec names instead of letting r.text raise LookupError."""
    headers = getattr(r, "headers", None) or {}
    content = getattr(r, "content", None)
    if "charset" in headers.get("content-type", "").lower() or not isinstance(content, bytes):
        return
    m = META_CHARSET.search(content[:4096])
    enc = "utf-8"
    if m:
        try:
            candidate = m.group(1).decode("ascii")
            codecs.lookup(candidate)
            enc = candidate
        except (UnicodeDecodeError, LookupError):
            enc = "utf-8"
    r.encoding = enc


def fetch(url: str, retries: int = 2, headers: dict[str, str] | None = None) -> requests.Response | None:
    r = None
    kw = {"headers": headers} if headers else {}
    for attempt in range(retries + 1):
        try:
            r = session.get(url, timeout=30, **kw)
        except requests.RequestException as e:
            if attempt == retries:
                print(f"  ! {url}: {short_error(e)}")
                return None
            time.sleep(1.5 ** attempt)
            continue
        if r.status_code in TRANSIENT_STATUSES and attempt < retries:
            wait = min(retry_after(r) or 1.5 ** attempt, 30)
            time.sleep(wait)
            continue
        break
    if r is None:
        return None
    # without a charset in the header requests assumes Latin-1 for HTML, which garbles Polish
    # letters: the page's own <meta charset> decides, else UTF-8
    if r.status_code != 304:
        apply_charset(r)
    return r


def reachable(base: str) -> str:
    """Fails with a plain reason when the site cannot be reached at all - before the crawl tries
    robots.txt and every sitemap location and prints an error for each. If the bare host fails
    (e.g. TLS cert or DNS only on www.), falls back to https://www.<host> and returns it."""
    try:
        session.get(base, timeout=30)
        return base
    except requests.RequestException as e:
        if base.startswith("https://") and not base.startswith("https://www."):
            alt = "https://www." + base[len("https://"):]
            try:
                session.get(alt, timeout=30)
                print(f"  ! {base} unreachable ({short_error(e)}) - using {alt}")
                return alt
            except requests.RequestException:
                pass
        raise RuntimeError(f"cannot reach {base}: {short_error(e)} - check the domain "
                           "(the tool fetches sites over https)") from None


def load_robots(base: str) -> tuple[robotparser.RobotFileParser, list[str]]:
    """robots.txt rules and the sitemaps it declares; a missing robots.txt allows everything."""
    rp = robotparser.RobotFileParser()
    r = fetch(f"{base}/robots.txt")
    text = r.text if r is not None and r.ok else ""
    rp.parse(text.splitlines())
    sitemaps = [ln.split(":", 1)[1].strip() for ln in text.splitlines() if ln.lower().startswith("sitemap:")]
    return rp, sitemaps


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_sitemap(xml: bytes) -> ET.Element | None:
    if xml[:2] == b"\x1f\x8b":
        try:
            xml = gzip.decompress(xml)
        except (OSError, EOFError):
            return None
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return None
    return root if _local_tag(root.tag) in ("urlset", "sitemapindex") else None


def find_sitemap(base: str, declared: list[str]) -> str:
    candidates = declared + [f"{base}/sitemap.xml", f"{base}/sitemap_index.xml", f"{base}/wp-sitemap.xml"]
    for url in candidates:
        r = fetch(url)
        if r is not None and r.ok and parse_sitemap(r.content) is not None:
            return url
    raise RuntimeError(f"no sitemap found for {base} (tried: {', '.join(candidates)})")


def sitemap_entries(url: str, seen: set[str] | None = None) -> list[tuple[str, str]]:
    """Returns (loc, lastmod) pairs from a sitemap or sitemap index (lastmod is "" when absent)."""
    seen = seen if seen is not None else set()
    if url in seen:
        return []
    seen.add(url)
    r = fetch(url)
    root = parse_sitemap(r.content) if r is not None and r.ok else None
    if root is None:
        print(f"  ! skipped sitemap {url}")
        return []
    if _local_tag(root.tag) == "sitemapindex":
        locs = [el.text.strip() for el in root.iter() if _local_tag(el.tag) == "loc" and el.text]
        return [entry for sub in locs for entry in sitemap_entries(sub, seen)]
    entries = []
    for node in root:
        if _local_tag(node.tag) != "url":
            continue
        loc, lastmod = "", ""
        for child in node:
            tag = _local_tag(child.tag)
            if tag == "loc" and child.text:
                loc = child.text.strip()
            elif tag == "lastmod" and child.text:
                lastmod = child.text.strip()
        if loc:
            entries.append((loc, lastmod))
    return entries


def sitemap_urls(url: str, seen: set[str] | None = None) -> list[str]:
    return [u for u, _ in sitemap_entries(url, seen)]


def clean_text(tag) -> str:
    return " ".join(tag.get_text(" ", strip=True).split())


def meta(soup: BeautifulSoup, name: str) -> str:
    tag = soup.find("meta", attrs={"name": name})
    return (tag.get("content") or "").strip() if tag else ""


def main_content(soup: BeautifulSoup):
    """<main> (or <body>), unless a single <article> holds most of its text - then that <article>.
    On a listing with several post cards (<article> each) no card dominates, so the whole
    container is the content."""
    body = soup.body or soup
    main = soup.find("main")
    # some themes render an empty <main> with the article next to it
    body_len = len(body.get_text(" ", strip=True))
    container = main if main and len(main.get_text(" ", strip=True)) >= 0.3 * body_len else body
    total = len(container.get_text(" ", strip=True)) or 1
    sizes = sorted(((len(a.get_text(" ", strip=True)), n) for n, a in enumerate(container.find_all("article"))),
                   reverse=True)
    if sizes and sizes[0][0] >= 0.5 * total and (len(sizes) == 1 or sizes[1][0] < 0.3 * sizes[0][0]):
        return container.find_all("article")[sizes[0][1]]
    return container


def is_breadcrumb(tag) -> bool:
    attrs = " ".join([tag.get("aria-label") or "", tag.get("id") or "", tag.get("itemtype") or "",
                      " ".join(tag.get("class") or [])]).lower()
    return any(h in attrs for h in BREADCRUMB_HINTS)


def internal_links(root, url: str, domain: str) -> set[str]:
    links = set()
    for a in root.find_all("a", href=True):
        href = urljoin(url, a["href"])
        if href.startswith("http") and is_internal(href, domain):
            links.add(norm_url(href))
    links.discard(norm_url(url))
    return links


def link_target(a, url: str, domain: str) -> str | None:
    """Normalised internal URL an <a> points to, or None."""
    href = urljoin(url, a.get("href") or "")
    return norm_url(href) if href.startswith("http") and is_internal(href, domain) else None


def full_url(a, url: str) -> str:
    """The absolute address an <a> points to, query included, without the #fragment."""
    return urldefrag(urljoin(url, a["href"].strip())).url


def extract(url: str, html: str, domain: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    canonical = soup.find("link", rel="canonical")
    title = soup.title.get_text(strip=True) if soup.title else ""
    h1 = soup.find("h1")
    h1 = h1.get_text(" ", strip=True) if h1 else ""  # read now - block separators are added below
    html_tag = soup.find("html")
    lang = (html_tag.get("lang") or "").split("-")[0].lower() if html_tag else ""

    # links outside the content are collected before navigation is stripped from the content
    all_links = internal_links(soup, url, domain)
    breadcrumb_links = set()
    for bc in soup.find_all(is_breadcrumb):
        breadcrumb_links |= internal_links(bc, url, domain)

    content = main_content(soup)
    for tag in content.find_all(BOILERPLATE):
        tag.decompose()
    content_links = internal_links(content, url, domain)
    text = clean_text(content)
    # leaf blocks (paragraph, list item, heading...) without nested blocks
    leaves = [b for b in content.find_all(BLOCKS) if not b.find(BLOCKS)]
    raw = [clean_text(b) for b in leaves]
    # a block inside a link (a whole post card wrapped in <a>) is link text itself
    wrapping = [b.find_parent("a", href=True) for b in leaves]
    # [normalised target, link text, the address as written] - the last one is what a visitor opens
    anchors = [[[t, clean_text(a), full_url(a, url)] for a in b.find_all("a", href=True) if (t := link_target(a, url, domain))]
               + ([[t, r, full_url(w, url)]] if w is not None and (t := link_target(w, url, domain)) else [])
               for b, w, r in zip(leaves, wrapping, raw)]
    leaf_links = [sorted({t for t, *_ in an} - {norm_url(url)}) for an in anchors]
    # existing link text and code become a separator so they are never proposed as a new anchor;
    # a separator at the end of each block keeps a phrase from spanning a heading and a paragraph
    for a in content.find_all(["a", "pre", "code"]):
        a.replace_with(f" {LINK_MARK} ")
    blocks = [{"tag": b.name, "text": LINK_MARK if w is not None else clean_text(b), "raw": r, "links": lk, "anchors": an}
              for b, w, r, lk, an in zip(leaves, wrapping, raw, leaf_links, anchors)]
    for block in content.find_all(BLOCKS):
        block.append(f" {LINK_MARK} ")
    text_free = clean_text(content)
    # text outside blocks (e.g. bare text in a <div>) becomes one "inne" (other) block
    for b in leaves:
        b.extract()
    rest = clean_text(content)
    if len(rest.replace(LINK_MARK, " ").split()) >= 5:
        in_leaves = {link for lk in leaf_links for link in lk}
        blocks.append({"tag": "inne", "text": rest, "raw": rest.replace(f" {LINK_MARK} ", " "),
                       "links": sorted(content_links - in_leaves)})
    blocks = [b for b in blocks if b["text"].replace(LINK_MARK, "").strip()]

    return {
        "url": url,
        "lang": lang,
        "title": title,
        "h1": h1,
        "meta": meta(soup, "description"),
        "robots": meta(soup, "robots").lower(),
        "canonical": urljoin(url, canonical["href"]) if canonical and canonical.get("href") else url,
        "text": text,
        "text_free": text_free,
        "blocks": blocks,
        "content_links": sorted(content_links),
        "breadcrumb_links": sorted(breadcrumb_links),
        "other_links": sorted(all_links - content_links),
    }


def block_key(block: dict) -> str:
    return " ".join(block["raw"].lower().split())


def strip_boilerplate(pages: list[dict], share: float = BOILERPLATE_SHARE) -> int:
    """Removes template blocks - text repeated on many pages of the same language (top bars with a
    phone number, footers, sidebars, "areas we cover" sections) - from each page's blocks, text and
    content links. Works on any theme, because it compares pages instead of guessing from tags.
    Returns the number of blocks removed."""
    by_lang: dict[str, list[dict]] = {}
    for p in pages:
        by_lang.setdefault(p.get("lang", ""), []).append(p)
    removed = 0
    for group in by_lang.values():
        if len(group) < 4:
            continue  # too few pages to tell a template from content
        seen = Counter(k for p in group for k in {block_key(b) for b in p["blocks"]})
        # an identical block on BOILERPLATE_PAGES pages is a template even if it sits in only one
        # section of the site (e.g. an author bio under every blog post)
        limit = max(3, min(share * len(group), BOILERPLATE_PAGES))
        for p in group:
            keep = [b for b in p["blocks"] if seen[block_key(b)] < limit]
            if len(keep) == len(p["blocks"]):
                continue
            removed += len(p["blocks"]) - len(keep)
            dropped_links = {lk for b in p["blocks"] if b not in keep for lk in b.get("links", [])}
            kept_links = {lk for b in keep for lk in b.get("links", [])}
            gone = dropped_links - kept_links
            p["blocks"] = keep
            p["text"] = " ".join(b["raw"] for b in keep)
            p["text_free"] = f" {LINK_MARK} ".join(b["text"] for b in keep)
            p["content_links"] = sorted(set(p["content_links"]) - gone)
            p["other_links"] = sorted(set(p["other_links"]) | gone)
    return removed


def excerpt_key(text: str) -> tuple[str, bool]:
    """Comparison form of a text - lower case, single spaces, no trailing "…" or "read more" - and
    whether such an ending was there (the text was cut short)."""
    key, cut = " ".join(text.lower().split()), False
    while m := TRUNCATED.search(key):
        key, cut = key[:m.start()], True
    return key.strip(" .,;:-–—"), cut


def first_words(key: str) -> str:
    return " ".join(key.split()[:EXCERPT_WORDS])


def strip_excerpts(pages: list[dict], min_words: int = 150) -> int:
    """Removes excerpts of other pages - the post previews on tag, category and blog index pages,
    "related posts" boxes - from each page's content: they belong to the page they preview, so a
    link added there would be added in the wrong place. A block is an excerpt of a page it links to
    when it repeats that page's description or the start of its text and is the description itself,
    is cut short ("…", "read more"), or sits among excerpts of other pages too; a single quote of a
    linked page stays. A page whose content is mostly excerpts is marked as a listing (never a link
    source). Idempotent. Returns the number of blocks removed."""
    keys = {norm_url(p["url"]): (excerpt_key(p.get("meta", ""))[0],
                                  " ".join(excerpt_key(b["raw"])[0] for b in p["blocks"])) for p in pages}
    starts: dict[str, set[str]] = {}  # first words of each description and block → pages
    for p in pages:
        u = norm_url(p["url"])
        for key in [keys[u][0]] + [excerpt_key(b["raw"])[0] for b in p["blocks"]]:
            if len(key.split()) >= EXCERPT_WORDS:
                starts.setdefault(first_words(key), set()).add(u)
    found = {}
    for p in pages:
        u = norm_url(p["url"])
        linked = set(p.get("content_links", [])) | set(p.get("other_links", [])) | set(p.get("breadcrumb_links", []))
        hits = []  # (block, page it previews, previews it on its own)
        for n, b in enumerate(p["blocks"]):
            key, cut = excerpt_key(b["raw"])
            if len(key.split()) < EXCERPT_WORDS:
                continue
            previews = []  # sorted: a set's order changes from run to run, and with it the content left
            for q in sorted((starts.get(first_words(key), set()) & linked) - {u}):
                meta, text = keys[q]
                if key == meta or (cut and (meta.startswith(key) or key in text)):
                    previews.append((n, q, True))
                elif key in text or key in meta:
                    previews.append((n, q, False))
            if previews:  # one page per block, a certain excerpt before a possible quote
                hits.append(next((h for h in previews if h[2]), previews[0]))
        if len({q for _, q, _ in hits}) >= 2:
            found[u] = {n for n, _, _ in hits}
        elif any(strong for _, _, strong in hits):
            found[u] = {n for n, _, strong in hits if strong}
    removed = 0
    for p in pages:
        drop = found.get(norm_url(p["url"]))
        if not drop:
            continue
        total = sum(len(b["raw"].split()) for b in p["blocks"]) or 1
        cut_words = sum(len(p["blocks"][n]["raw"].split()) for n in drop)
        p["blocks"] = [b for n, b in enumerate(p["blocks"]) if n not in drop]
        p["text"] = " ".join(b["raw"] for b in p["blocks"])
        p["text_free"] = f" {LINK_MARK} ".join(b["text"] for b in p["blocks"])
        if cut_words >= 0.5 * total or (len(drop) >= 3 and total - cut_words < min_words):
            p["listing"] = True
        removed += len(drop)
    return removed


def discover_links(html: str, url: str, domain: str) -> list[str]:
    """Internal HTML-page URLs linked from a page (no fragments, no query traps, no binary files)."""
    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()
    for a in soup.find_all("a", href=True):
        href = urldefrag(urljoin(url, a["href"].strip())).url
        if not href.startswith(("http://", "https://")) or not is_internal(href, domain):
            continue
        p = urlsplit(href)
        if p.query or NON_HTML_EXT.search(p.path.rstrip("/")):
            continue
        key = norm_url(href)
        if key not in seen and key != norm_url(url):
            seen.add(key)
            out.append(href)
    return out


def _links_from_page(page: dict, base: str) -> list[str]:
    """Reconstructs absolute URLs from a saved page's internal links so BFS can traverse cached pages."""
    out = []
    for lk in (*page.get("content_links", []), *page.get("breadcrumb_links", []), *page.get("other_links", [])):
        path = lk.partition("/")[2]
        if not NON_HTML_EXT.search(path.rstrip("/")):
            out.append(f"{base}/{path}")
    return out


def _conditional_headers(prev: dict | None) -> dict[str, str]:
    if not prev:
        return {}
    headers = {}
    if prev.get("etag"):
        headers["If-None-Match"] = prev["etag"]
    if prev.get("last_modified"):
        headers["If-Modified-Since"] = prev["last_modified"]
    return headers


def _attach_cache_meta(page: dict, r, lastmod: str = "") -> None:
    headers = getattr(r, "headers", None) or {}
    etag = (headers.get("etag") or "").strip()
    last_mod = (headers.get("last-modified") or "").strip()
    if etag:
        page["etag"] = etag
    if last_mod:
        page["last_modified"] = last_mod
    if lastmod:
        page["lastmod"] = lastmod


def _fetch_conditional(url: str, cond_headers: dict[str, str]):
    return fetch(url, headers=cond_headers) if cond_headers else fetch(url)


def _load_previous(ddir) -> dict[str, dict]:
    out = {}
    for p in read_jsonl(ddir / "pages.jsonl"):
        if "url" in p and "blocks" in p:
            out[norm_url(p["url"])] = p
    return out


def _load_partial(partial_path) -> tuple[list[dict], dict[str, str], set[str]]:
    pages, skipped, seen = [], {}, set()
    for entry in read_jsonl(partial_path):
        if "_skip" in entry:
            skipped[entry["_skip"]] = entry.get("reason", "skipped")
            seen.add(norm_url(entry["_skip"]))
        elif "url" in entry:
            pages.append(entry)
            seen.add(norm_url(entry["url"]))
    return pages, skipped, seen


def _resolve_html(url: str, r, render_js: str, renderer: render.Renderer) -> tuple[str, bool]:
    """Returns (html, rendered_with_js), invoking Playwright when requested or on a JS shell."""
    html = r.text
    if render_js == "off":
        return html, False
    if render_js == "always" or (render_js == "auto" and render.looks_like_js_shell(html)):
        rendered, _, _ = renderer.render(url)
        return rendered, True
    return html, False


def _crawl_from_links(domain: str, base: str, robots: robotparser.RobotFileParser, delay: float,
                      max_pages: int | None, max_depth: int, resume: bool, incremental: bool,
                      ddir, previous: dict[str, dict], render_js: str = "off",
                      renderer: render.Renderer | None = None) -> tuple[list[dict], dict[str, str], dict[str, int]]:
    partial_path = ddir / PARTIAL_FILE
    limit = max_pages or DEFAULT_LINK_CRAWL_MAX_PAGES
    pages, skipped, seen = ([], {}, set())
    if resume and partial_path.exists():
        pages, skipped, seen = _load_partial(partial_path)
        if seen:
            print(f"resuming link crawl: {len(pages)} pages and {len(skipped)} skipped loaded from {partial_path.name}")
    else:
        partial_path.unlink(missing_ok=True)

    queue: deque[tuple[str, int]] = deque()
    queued: set[str] = set()

    def enqueue(u: str, depth: int) -> None:
        if depth > max_depth:
            return
        k = norm_url(u)
        if k not in queued and k not in seen:
            queued.add(k)
            queue.append((u, depth))

    start = f"{base}/"
    if norm_url(start) not in seen:
        enqueue(start, 0)
    for p in pages:
        for nxt in _links_from_page(p, base):
            enqueue(nxt, 1)

    print(f"crawling links from {start} (limit: {limit} pages, max depth {max_depth})...")
    stats = {"downloaded": 0, "reused_lastmod": 0, "reused_304": 0, "rendered": 0}
    while queue and len(pages) < limit:
        url, depth = queue.popleft()
        key = norm_url(url)
        if key in seen:
            continue
        seen.add(key)
        if not robots.can_fetch(ROBOTS_AGENT, url):
            skipped[url] = "disallowed by robots.txt"
            append_jsonl(partial_path, {"_skip": url, "reason": skipped[url]})
            continue
        prev = previous.get(key) if incremental else None
        r = _fetch_conditional(url, _conditional_headers(prev))
        if queue and len(pages) < limit:
            time.sleep(delay)
        if r is None:
            skipped[url] = "status error"
            append_jsonl(partial_path, {"_skip": url, "reason": skipped[url]})
            continue
        if r.status_code == 304 and prev is not None:
            pages.append(prev)
            append_jsonl(partial_path, prev)
            stats["reused_304"] += 1
            for nxt in _links_from_page(prev, base):
                enqueue(nxt, depth + 1)
            print(f"[{len(pages)}/{limit}] {url}  (304 Not Modified - reused)")
            continue
        if r.status_code != 200:
            skipped[url] = f"status {r.status_code}"
            append_jsonl(partial_path, {"_skip": url, "reason": skipped[url]})
            continue
        kind = r.headers.get("content-type", "").split(";")[0].strip().lower()
        if kind and "html" not in kind:
            skipped[url] = f"not a web page ({kind})"
            append_jsonl(partial_path, {"_skip": url, "reason": skipped[url]})
            continue
        x_robots = r.headers.get("x-robots-tag", "").lower()
        if norm_url(r.url) != key:
            skipped[url] = f"redirects to {r.url}"
            append_jsonl(partial_path, {"_skip": url, "reason": skipped[url]})
            if is_internal(r.url, domain):
                enqueue(urldefrag(r.url).url, depth)
            continue
        html, used_js = _resolve_html(url, r, render_js, renderer)
        if used_js:
            stats["rendered"] += 1
        page = extract(url, html, domain)
        nofollow = "nofollow" in x_robots or "nofollow" in page["robots"]
        if not nofollow:
            for nxt in discover_links(html, url, domain):
                enqueue(nxt, depth + 1)
        if "noindex" in x_robots:
            skipped[url] = "noindex (X-Robots-Tag)"
            append_jsonl(partial_path, {"_skip": url, "reason": skipped[url]})
        elif "noindex" in page["robots"]:
            skipped[url] = "noindex"
            append_jsonl(partial_path, {"_skip": url, "reason": skipped[url]})
        elif norm_url(page["canonical"]) != key:
            skipped[url] = f"canonical → {page['canonical']}"
            append_jsonl(partial_path, {"_skip": url, "reason": skipped[url]})
            if is_internal(page["canonical"], domain):
                enqueue(urldefrag(page["canonical"]).url, depth)
        else:
            _attach_cache_meta(page, r)
            pages.append(page)
            append_jsonl(partial_path, page)
            stats["downloaded"] += 1
            print(f"[{len(pages)}/{limit}] {url}  ({len(page['text'].split())} words, links: "
                  f"{len(page['content_links'])} in content, {len(page['breadcrumb_links'])} in breadcrumbs, "
                  f"{len(page['other_links'])} elsewhere)")
    if queue and len(pages) >= limit:
        print(f"reached page limit ({limit}) - stopping link crawl ({len(queue)} more URLs queued)")
    return pages, skipped, stats


def crawl(domain: str, sitemap: str | None = None, delay: float = 0.5,
          max_pages: int | None = None, resume: bool = False,
          incremental: bool = False, follow_links: bool = False,
          max_depth: int = DEFAULT_MAX_DEPTH, render_js: str = "off") -> list[dict]:
    """Downloads the sitemap pages (or crawls internal links) and writes data/<domain>/pages.jsonl."""
    if render_js not in render.RENDER_MODES:
        raise RuntimeError(f"--render-js must be one of: {', '.join(render.RENDER_MODES)}")
    if render_js != "off":
        render.check_available()
    base = f"https://{domain.removeprefix('https://').removeprefix('http://').strip('/')}"
    base = reachable(base) or base
    robots, declared = load_robots(base)
    delay = max(delay, float(robots.crawl_delay(ROBOTS_AGENT) or 0))
    ddir = data_dir(domain)
    previous = _load_previous(ddir) if incremental else {}

    use_links = follow_links
    if not use_links and not sitemap:
        try:
            sitemap = find_sitemap(base, declared)
        except RuntimeError as e:
            print(f"  ! {e} - falling back to crawling internal links")
            use_links = True

    with render.Renderer(user_agent=UA) as renderer:
        if use_links:
            pages, skipped, stats = _crawl_from_links(domain, base, robots, delay, max_pages, max_depth,
                                                      resume, incremental, ddir, previous,
                                                      render_js=render_js, renderer=renderer)
            total_seen = len(pages) + len(skipped)
        else:
            print(f"sitemap: {sitemap}")
            raw_entries = sitemap_entries(sitemap)
            entries: list[tuple[str, str]] = []
            seen_locs: set[str] = set()
            for loc, lastmod in raw_entries:
                if loc not in seen_locs:
                    seen_locs.add(loc)
                    entries.append((loc, lastmod))
            print(f"URLs in sitemap: {len(entries)}")
            if not entries:
                raise RuntimeError(f"the sitemap {sitemap} lists no pages - give another one with --sitemap")

            partial_path = ddir / PARTIAL_FILE
            pages, skipped, seen = [], {}, set()
            if resume and partial_path.exists():
                pages, skipped, seen = _load_partial(partial_path)
                if seen:
                    print(f"resuming crawl: {len(pages)} pages and {len(skipped)} skipped loaded from {partial_path.name}")
            else:
                partial_path.unlink(missing_ok=True)

            remaining = [u for u, _ in entries if norm_url(u) not in seen]
            todo_est = min(len(remaining), max(0, max_pages - len(pages))) if max_pages else len(remaining)
            print(f"downloading {todo_est} pages (about {todo_est * (delay + 0.3) / 60:.0f} min)...")
            stats = {"downloaded": 0, "reused_lastmod": 0, "reused_304": 0, "rendered": 0}
            for i, (url, lastmod) in enumerate(entries, 1):
                if max_pages and len(pages) >= max_pages:
                    print(f"reached --max-pages limit ({max_pages}) - stopping crawl")
                    break
                key = norm_url(url)
                if key in seen:
                    continue
                if not robots.can_fetch(ROBOTS_AGENT, url):
                    skipped[url] = "disallowed by robots.txt"
                    append_jsonl(partial_path, {"_skip": url, "reason": skipped[url]})
                    continue
                prev = previous.get(key) if incremental else None
                if prev is not None and lastmod and prev.get("lastmod") == lastmod:
                    pages.append(prev)
                    append_jsonl(partial_path, prev)
                    stats["reused_lastmod"] += 1
                    print(f"[{i}/{len(entries)}] {url}  (unchanged lastmod {lastmod} - reused)")
                    continue
                r = _fetch_conditional(url, _conditional_headers(prev))
                if i < len(entries):
                    time.sleep(delay)
                if r is None:
                    skipped[url] = "status error"
                    append_jsonl(partial_path, {"_skip": url, "reason": skipped[url]})
                    continue
                if r.status_code == 304 and prev is not None:
                    if lastmod:
                        prev["lastmod"] = lastmod
                    pages.append(prev)
                    append_jsonl(partial_path, prev)
                    stats["reused_304"] += 1
                    print(f"[{i}/{len(entries)}] {url}  (304 Not Modified - reused)")
                    continue
                if r.status_code != 200:
                    skipped[url] = f"status {r.status_code}"
                    append_jsonl(partial_path, {"_skip": url, "reason": skipped[url]})
                    continue
                kind = r.headers.get("content-type", "").split(";")[0].strip().lower()
                if kind and "html" not in kind:
                    skipped[url] = f"not a web page ({kind})"
                    append_jsonl(partial_path, {"_skip": url, "reason": skipped[url]})
                    continue
                if "noindex" in r.headers.get("x-robots-tag", "").lower():
                    skipped[url] = "noindex (X-Robots-Tag)"
                    append_jsonl(partial_path, {"_skip": url, "reason": skipped[url]})
                    continue
                if norm_url(r.url) != key:
                    skipped[url] = f"redirects to {r.url}"
                    append_jsonl(partial_path, {"_skip": url, "reason": skipped[url]})
                    continue
                html, used_js = _resolve_html(url, r, render_js, renderer)
                if used_js:
                    stats["rendered"] += 1
                page = extract(url, html, domain)
                if "noindex" in page["robots"]:
                    skipped[url] = "noindex"
                    append_jsonl(partial_path, {"_skip": url, "reason": skipped[url]})
                elif norm_url(page["canonical"]) != key:
                    skipped[url] = f"canonical → {page['canonical']}"
                    append_jsonl(partial_path, {"_skip": url, "reason": skipped[url]})
                else:
                    _attach_cache_meta(page, r, lastmod)
                    pages.append(page)
                    append_jsonl(partial_path, page)
                    stats["downloaded"] += 1
                    print(f"[{i}/{len(entries)}] {url}  ({len(page['text'].split())} words, links: "
                          f"{len(page['content_links'])} in content, {len(page['breadcrumb_links'])} in breadcrumbs, "
                          f"{len(page['other_links'])} elsewhere)")
            total_seen = len(entries)

    partial_path = ddir / PARTIAL_FILE
    if not pages:
        partial_path.unlink(missing_ok=True)
        reasons = Counter(re.sub(r" → .*| https?://\S+", "", why) for why in skipped.values())
        source_label = "the crawl" if use_links else "the sitemap"
        raise RuntimeError(f"none of the {total_seen} pages in {source_label} could be used: "
                           + ", ".join(f"{why} ({n})" for why, n in reasons.most_common(4)))
    if incremental and (stats["reused_lastmod"] or stats["reused_304"]):
        print(f"\nincremental crawl: {stats['reused_lastmod']} reused by lastmod, "
              f"{stats['reused_304']} reused by 304 Not Modified, {stats['downloaded']} downloaded")
    if stats.get("rendered"):
        print(f"JS rendered: {stats['rendered']} pages with Chromium")
    removed = strip_boilerplate(pages)
    if removed:
        print(f"\ntemplate blocks removed from content (repeated across pages): {removed}")
    excerpts = strip_excerpts(pages)
    if excerpts:
        print(f"excerpts of other pages removed from content (listings, related posts): {excerpts}, "
              f"listing pages: {sum(bool(p.get('listing')) for p in pages)}")
    out = ddir / "pages.jsonl"
    write_jsonl(out, pages)
    partial_path.unlink(missing_ok=True)
    print(f"\nsaved {len(pages)} pages → {out}")
    if skipped:
        print(f"skipped {len(skipped)}:")
        for url, why in skipped.items():
            print(f"  - {url}: {why}")
    return pages


def add_parser(sub) -> None:
    p = sub.add_parser("crawl", help="download the sitemap pages only (run does this too)")
    p.add_argument("--domain", required=True, help="e.g. example.com")
    p.add_argument("--sitemap", help="sitemap URL, if robots.txt does not declare one")
    p.add_argument("--delay", type=float, default=0.5, help="seconds between requests")
    p.add_argument("--max-pages", type=int, help="stop after downloading this many usable pages")
    p.add_argument("--resume", action="store_true", help="continue an interrupted crawl from pages.partial.jsonl")
    p.add_argument("--incremental", action="store_true",
                   help="reuse unchanged pages from pages.jsonl via sitemap lastmod and ETag / Last-Modified")
    p.add_argument("--follow-links", action="store_true",
                   help="crawl by following internal links from the homepage instead of using a sitemap")
    p.add_argument("--max-depth", type=int, default=DEFAULT_MAX_DEPTH,
                   help=f"maximum link depth when crawling by links (default {DEFAULT_MAX_DEPTH})")
    p.add_argument("--render-js", nargs="?", const="always", default="off", choices=render.RENDER_MODES,
                   help="render JS/SPA pages with Playwright: off (default), auto (JS shells only), or always")
    p.set_defaults(func=lambda args: crawl(args.domain, args.sitemap, args.delay,
                                           max_pages=args.max_pages, resume=args.resume,
                                           incremental=args.incremental, follow_links=args.follow_links,
                                           max_depth=args.max_depth, render_js=args.render_js))
