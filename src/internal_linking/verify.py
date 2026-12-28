"""After the links are inserted - by hand or by a coding agent - check that each one is really on the
page: in the content, with the expected link text, in the passage it was proposed for, pointing to a
page that loads. Works on the live site or on a local preview (--base-url, e.g. `astro dev`), so it
can run before a deploy and in CI (exit code 1 when anything is not ok).

The links come from links-for-agent.md (its CSV block) or a CSV with source_url, anchor and
target_url (links.csv, the report's CSV export). Only the pages that should get links are fetched.
Results go to data/<domain>/verify.csv and the report's Verification tab. Every `run` that crawls
again also checks the list it handed out last time, against the fresh pages, with no extra requests.
"""
import os
import re
import sys
import time
import types
from collections import Counter
from datetime import datetime
from pathlib import Path

from . import agent, render
from .common import bare_host, data_dir, norm_url, read_csv, write_csv
from .crawl import ROBOTS_AGENT, UA, extract, fetch, load_robots

FIELDS = ["status", "source_url", "anchor", "target_url", "found_text", "note", "checked", "where"]
PROBLEMS = ["missing", "other_text", "other_place", "outside_content", "target_error", "page_error"]
LABELS = {"ok": "inserted as proposed", "other_text": "linked, but with another link text",
          "other_place": "the link text is linked, but in another passage",
          "outside_content": "linked only from the menu, footer or sidebar", "missing": "not linked yet",
          "page_error": "the page did not load", "target_error": "the target page does not load"}
WINDOW = 4  # words on each side of the link text that place it in its passage


def words(text: str) -> list[str]:
    return re.findall(r"\w+", str(text).lower())


def in_passage(block_text: str, anchor: str, context: str) -> bool:
    """The block is the proposed passage: it holds the link text with the words around it there."""
    ctx, a = words(context), words(anchor)
    if not ctx or not a:
        return True  # nothing to compare with
    starts = [i for i in range(len(ctx)) if ctx[i:i + len(a)] == a]
    if not starts:
        return True
    i = starts[0]
    window = " ".join(ctx[max(0, i - WINDOW): i + len(a) + WINDOW])
    return window in " ".join(words(block_text))


def check(page: dict | None, link: dict) -> tuple[str, str, str]:
    """(status, link text found, note) for one link on a page as crawl.extract returns it; None for
    a page that did not load."""
    if page is None:
        return "page_error", "", ""
    target = norm_url(link["target_url"])
    found = [(b, text) for b in page.get("blocks", []) for t, text, *_ in b.get("anchors", []) if t == target]
    note = f"linked {len(found)} times on the page" if len(found) > 1 else ""
    if not found:
        if target in page.get("content_links", []):
            if not any("anchors" in b for b in page.get("blocks", [])):
                return "ok", "", "crawled before 0.3.0 - link text not checked"
            return "other_place", "", "in the content, outside the text blocks"
        if target in page.get("other_links", []) or target in page.get("breadcrumb_links", []):
            return "outside_content", "", ""
        return "missing", "", ""
    expected = " ".join(words(link["anchor"]))
    same_text = [(b, t) for b, t in found if " ".join(words(t)) == expected]
    if not same_text:
        return "other_text", found[0][1], note
    if any(in_passage(b["raw"], link["anchor"], link.get("context", "")) for b, _ in same_text):
        return "ok", same_text[0][1], note
    return "other_place", same_text[0][1], note


def check_pages(links: list[dict], pages: dict[str, dict], where: str) -> list[dict]:
    """Checks every link against already extracted pages (norm_url → page)."""
    checked = datetime.now().isoformat(timespec="minutes")
    out = []
    for link in links:
        status, text, note = check(pages.get(norm_url(link["source_url"])), link)
        out.append({**{k: link.get(k, "") for k in ("source_url", "anchor", "target_url")},
                    "status": status, "found_text": text, "note": note, "checked": checked, "where": where})
    return out


def summary(results: list[dict]) -> str:
    counts = Counter(r["status"] for r in results)
    return ", ".join(f"{s} {counts[s]}" for s in ["ok"] + PROBLEMS if counts[s])


def default_links(ddir: Path) -> Path:
    for name in ("links-for-agent.md", "links.csv"):
        if (ddir / name).exists():
            return ddir / name
    raise RuntimeError(f"no links to check in {ddir} - run `internal-linking run` first or give --links")


def default_downloads() -> Path:
    """User's Downloads folder: honours redirected folders on Windows via SHGetKnownFolderPath."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            # FOLDERID_Downloads = {374DE290-123F-4565-9164-39C4925E467B}
            class _GUID(ctypes.Structure):
                _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                            ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

            guid = _GUID(0x374DE290, 0x123F, 0x4565,
                         (ctypes.c_ubyte * 8)(0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B))
            ptr = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(ptr)) == 0 and ptr.value:
                try:
                    return Path(ptr.value)
                finally:
                    ctypes.windll.ole32.CoTaskMemFree(ptr)
        except Exception:  # noqa: BLE001 - fall back to ~/Downloads
            pass
    return Path.home() / "Downloads"


DOWNLOADS = default_downloads()


def links_path(arg: str | None, domain: str, ddir: Path) -> Path:
    """--links: a file; "latest" - the newest list downloaded from this domain's report; none - the
    list from the last run (links-for-agent.md, else links.csv)."""
    if not arg:
        return default_links(ddir)
    if arg == "latest":
        host = bare_host(domain.removeprefix("https://").removeprefix("http://").strip("/"))
        found = agent.link_files(DOWNLOADS, host) or agent.link_files(Path.cwd(), host)
        if not found:
            raise RuntimeError(f"no links-for-agent-{host}-….md or links-{host}-….csv in {DOWNLOADS} or here - "
                               "download one from the report or give its path")
        return found[0]
    return Path(arg).expanduser()


def verify(domain: str, links_path_arg: str | None = None, base_url: str | None = None,
           delay: float = 0.5, render_js: str = "off") -> list[dict]:
    """Fetches the pages that should have links (live, or from base_url) and checks every link."""
    if render_js not in render.RENDER_MODES:
        raise RuntimeError(f"--render-js must be one of: {', '.join(render.RENDER_MODES)}")
    if render_js != "off":
        render.check_available()
    ddir = data_dir(domain)
    source = links_path(links_path_arg, domain, ddir)
    print(f"links from {source}")
    links = agent.read_links(source)
    live = f"https://{domain.removeprefix('https://').removeprefix('http://').strip('/')}"
    base = (base_url or "").rstrip("/")
    robots = None if base else load_robots(live)[0]

    def local(url: str) -> str:
        return base + agent.target_path(url) if base else url

    pages: dict[str, dict | None] = {}
    sources = list(dict.fromkeys(link["source_url"] for link in links))
    print(f"checking {len(links)} links on {len(sources)} pages ({base or live})...")
    with render.Renderer(user_agent=UA) as renderer:
        for url in sources:
            if robots and not robots.can_fetch(ROBOTS_AGENT, url):
                print(f"  ! {url}: disallowed by robots.txt")
                pages[norm_url(url)] = None
                continue
            target_fetch = local(url)
            r = fetch(target_fetch)
            time.sleep(delay)
            if r is None or r.status_code != 200:
                pages[norm_url(url)] = None
                continue
            raw_html = r.text
            if render_js == "always" or (render_js == "auto" and render.looks_like_js_shell(raw_html)):
                raw_html, _, _ = renderer.render(target_fetch)
            # a local preview may write absolute links with its own host: read them as the live site's
            html = raw_html.replace(base + "/", live + "/") if base else raw_html
            pages[norm_url(url)] = extract(url, html, domain)
    results = check_pages(links, pages, base or "live")

    targets: dict[str, str] = {}  # target → what is wrong with it ("" = loads)
    for res in results:
        if res["status"] in ("ok", "other_text", "other_place") and res["target_url"] not in targets:
            r = fetch(local(res["target_url"]))
            time.sleep(delay)
            if r is None or r.status_code != 200:
                targets[res["target_url"]] = f"target: status {getattr(r, 'status_code', 'error')}"
            elif norm_url(r.url) != norm_url(local(res["target_url"])):  # a trailing slash alone is no redirect
                targets[res["target_url"]] = f"target redirects to {agent.target_path(r.url)}"
            else:
                targets[res["target_url"]] = ""
        if targets.get(res["target_url"]) and res["status"] in ("ok", "other_text", "other_place"):
            res["status"], res["note"] = "target_error", targets[res["target_url"]]
    write_csv(ddir / "verify.csv", results, FIELDS)
    return results


def print_results(results: list[dict], path: Path) -> None:
    print(f"verified: {summary(results)} → {path}")
    for r in results:
        if r["status"] != "ok":
            found = f" (found “{r['found_text']}”)" if r["found_text"] else ""
            print(f"  {r['status']:15} {agent.target_path(r['source_url'])} “{r['anchor']}” → "
                  f"{agent.target_path(r['target_url'])}{found}{' - ' + r['note'] if r['note'] else ''}")


def verify_command(args) -> None:
    from . import report  # report reads verify.csv for its Verification tab

    try:
        results = verify(args.domain, args.links, args.base_url, args.delay,
                         render_js=getattr(args, "render_js", "off"))
    except RuntimeError as e:
        print(f"! {e}")
        sys.exit(2)
    ddir = data_dir(args.domain)
    print_results(results, ddir / "verify.csv")
    if (ddir / "recommendations.csv").exists():
        report.rebuild(types.SimpleNamespace(config=args.config, domain=[args.domain], max_links=None))
    if any(r["status"] != "ok" for r in results):
        sys.exit(1)


def load(ddir: Path) -> list[dict]:
    return read_csv(ddir / "verify.csv") if (ddir / "verify.csv").exists() else []


def add_parser(sub) -> None:
    p = sub.add_parser("verify", help="check that the proposed links are on the site (live or a local preview)")
    p.add_argument("--domain", required=True, help="e.g. example.com")
    p.add_argument("--links", help="links-for-agent.md or a CSV; 'latest' = the newest one downloaded from the "
                                   "report to ~/Downloads (default: data/<domain>/links-for-agent.md)")
    p.add_argument("--base-url", help="check a local preview instead of the live site, e.g. http://localhost:4321")
    p.add_argument("--delay", type=float, default=0.5, help="seconds between requests")
    p.add_argument("--render-js", nargs="?", const="always", default="off", choices=render.RENDER_MODES,
                   help="render JS/SPA pages with Playwright: off (default), auto (JS shells only), or always")
    p.set_defaults(func=verify_command)
