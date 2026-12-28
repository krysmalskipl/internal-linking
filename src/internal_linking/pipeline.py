"""The unattended run for one or more domains.

crawl the sitemap → exact/partial phrases in paragraphs and lists (anchors.py) → deterministic
rules → page embeddings (embeddings.py, cached) → Jev judges every pair (jev/pairs.py, cached) →
thresholds from config.json → at most N links per page → data/<domain>/links.csv,
recommendations.csv and report.html (with the link graph).

Two modes: automatic (targets and phrases come from the pages' titles) and keyword mode
(--keywords: only the phrases you list, see keywords.py). --fanout and --semantic add pairs found
by meaning instead of by name (fanout.py, passages.py), judged the same way.
"""
import json
import re
import shutil
import time
from collections import Counter
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from . import agent, broken, embeddings, fanout, render, verify
from . import keywords as kw
from .anchors import NO_LINK_BLOCKS, AnchorFinder, content_words, detect_lang, text_keys, word_key
from .common import (Progress, append_jsonl, atomic_write_text, clean_title, data_dir, is_archive, norm_url, now, parallel, read_jsonl,
                     shown, site_suffixes, write_csv)
from .config import load_config
from .crawl import BOILERPLATE_SHARE, DEFAULT_MAX_DEPTH, crawl, strip_boilerplate, strip_excerpts
from .jev import pairs
from .jev.client import FatalApiError, JevError, cost_per_pair, jev_endpoint, jev_provider, jev_version
from .report import write_report

COST_PER_PAIR = 0.00008    # estimate for --dry-run (about 1,900 input tokens per pair)
FIELDS = ["decision", "decision_reason", "lang", "source_url", "source_title", "placement", "anchor", "anchor_type",
          "target_url", "target_title", "in_menu", "score", "similarity", "jev_context", "jev_anchor", "jev_value",
          "jev_cannibalisation", "jev_verdict", "context", "passage_similarity", "subquery"]
POSITION = "position"      # recommendations.csv only: where the phrase stands (pairs.position), for the report


def sitewide_links(pages: list[dict]) -> dict[str, set[str]]:
    """Per language version: links outside the content repeated on many of its pages - menu, footer,
    sidebars and other template blocks (same share as the crawler's template detection)."""
    by_lang: dict[str, list[dict]] = {}
    for p in pages:
        by_lang.setdefault(p.get("lang", ""), []).append(p)
    out = {}
    for lang, group in by_lang.items():
        c = Counter(link for p in group for link in set(p.get("other_links", [])))
        out[lang] = {link for link, n in c.items() if n >= max(2, BOILERPLATE_SHARE * len(group))}
    return out


def already_linked(src: dict, sitewide: dict[str, set[str]]) -> set[str]:
    """Targets the page already links to: in content, in breadcrumbs and in blocks specific to this
    page (e.g. related posts). Template links (menu, footer, sidebars) don't count - a content link
    is worth more."""
    local = set(src.get("other_links", [])) - sitewide.get(src.get("lang", ""), set())
    return set(src["content_links"]) | set(src.get("breadcrumb_links", [])) | local


def check_regex(name: str, pattern: str | None) -> None:
    if pattern:
        try:
            re.compile(pattern)
        except re.error as e:
            raise RuntimeError(f"{name}: not a valid regular expression ({e}): {pattern}") from None


def url_matches(url: str, pattern: str | None, allowed: set[str] | None = None) -> bool:
    """URL passes the regex on its path (if any) and is on the allowed list (if any)."""
    return ((not pattern or re.search(pattern, urlsplit(url).path) is not None)
            and (allowed is None or norm_url(url) in allowed))


def load_url_list(path: str | None, domain: str) -> set[str] | None:
    """URLs from a file, one per line - full URLs or paths ("/blog/post/"); # starts a comment."""
    if not path:
        return None
    base = f"https://{domain.removeprefix('https://').removeprefix('http://').strip('/')}"
    urls = set()
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            urls.add(norm_url(line if "://" in line else base + "/" + line.lstrip("/")))
    if not urls:
        raise RuntimeError(f"{path}: no URLs found")
    return urls


def prepare(pages: list[dict], cfg: dict, sources_re: str | None = None, targets_re: str | None = None,
            sources_list: set[str] | None = None, targets_list: set[str] | None = None) -> dict:
    """Shared per-site data for both modes. Pages in unsupported languages are left out.
    sources_re / targets_re: optional regexes on the URL path limiting which pages get links and
    which pages links point to (e.g. only categories as targets in a large shop)."""
    strip_boilerplate(pages)  # idempotent; also cleans pages.jsonl saved by an older version
    strip_excerpts(pages, cfg["min_words"])  # post previews on listings belong to the posts
    for p in pages:
        p["lang"] = detect_lang(p)
    skipped_lang = sum(not p["lang"] for p in pages)
    pages = [p for p in pages if p["lang"]]
    suffixes = site_suffixes(pages)
    titles = [clean_title(p["title"], suffixes) for p in pages]
    archives = {j for j, p in enumerate(pages) if is_archive(p["url"], cfg)}
    finder = AnchorFinder(pages, archives)
    # candidate pre-filter: key of every target keyword → targets, and keys of every source's text
    # (headings excluded); the exact phrase search then runs only where enough target words occur
    profiles = [finder.profile(titles[j], p["h1"], p["url"], p["lang"]) for j, p in enumerate(pages)]
    vocab = [profile[0] for profile in profiles]
    index: dict[str, list[int]] = {}
    for j, words_j in enumerate(vocab):
        if j not in archives and url_matches(pages[j]["url"], targets_re, targets_list):
            for w in words_j:
                index.setdefault(word_key(w), []).append(j)
    return {
        "pages": pages,
        "titles": titles,
        "sitewide": sitewide_links(pages),
        "finder": finder,
        # listings (tag, category, blog index) show other pages' excerpts - never link sources
        "sources": [i for i, p in enumerate(pages)
                    if len(p["text"].split()) >= cfg["min_words"] and not p.get("listing") and i not in archives
                    and url_matches(p["url"], sources_re, sources_list)],
        "archives": archives,
        "listings": sum(bool(p.get("listing")) for p in pages),
        "vocab": vocab,
        # keys of the words that name a page alone (an acronym like E-E-A-T)
        "alone": [{word_key(profile[0][k]) for k in profile[4]} for profile in profiles],
        "index": index,
        "source_keys": [text_keys(" ".join(b["text"] for b in p.get("blocks", []) if b["tag"] not in NO_LINK_BLOCKS),
                                  p["lang"]) for p in pages],
        "skipped_lang": skipped_lang,
    }


def likely_targets(site: dict, keys: set[str], min_hits: int = 2) -> list[int]:
    """Targets with at least min_hits keywords (min. 1 when the name has one word) among the keys, or
    with a keyword that names the page alone."""
    hits = Counter(j for k in keys for j in site["index"].get(k, ()))
    return sorted(j for j, n in hits.items() if n >= min(min_hits, len(site["vocab"][j])) or site["alone"][j] & keys)


def drop_template_phrases(anchors: dict, cfg: dict, n_sources: int) -> int:
    """The same phrase to the same target on many pages is a template element (author byline, post
    footer, repeated promo block), not content - not a link candidate. Returns how many were dropped."""
    repeats = Counter((found[0].lower(), j) for (i, j), found in anchors.items())
    limit = max(3, cfg["template_share"] * n_sources)
    template = [k for k, found in anchors.items() if repeats[(found[0].lower(), k[1])] > limit]
    for k in template:
        del anchors[k]
    return len(template)


def make_rows(site: dict, anchors: dict, keyword_of: dict | None = None) -> list[dict]:
    pages, titles = site["pages"], site["titles"]
    rows = []
    for (i, j), (phrase, kind, b) in anchors.items():
        blocks, lang = pages[i]["blocks"], pages[i]["lang"]
        row = {
            "lang": lang,
            "source_url": pages[i]["url"], "source_title": titles[i],
            "target_url": pages[j]["url"], "target_title": titles[j],
            "anchor": phrase, "anchor_type": kind, "placement": pairs.PLACEMENT.get(blocks[b]["tag"], "other"),
            "context": pairs.context(blocks[b], phrase),
            POSITION: pairs.position(blocks[b], b, phrase),
            "in_menu": int(norm_url(pages[j]["url"]) in site["sitewide"].get(lang, set())),
            "_state": pairs.build_state(pages[i], titles[i], blocks, b, pages[j], titles[j], phrase, lang),
        }
        if keyword_of is not None:
            row["keyword"] = keyword_of[(i, j)]
        rows.append(row)
    return rows


def find_candidates(pages: list[dict], cfg: dict, sources_re: str | None = None, targets_re: str | None = None,
                    sources_list: set[str] | None = None, targets_list: set[str] | None = None,
                    site: dict | None = None) -> tuple[list[dict], dict]:
    """Automatic mode: targets and phrases come from the pages' own titles, H1s and slugs."""
    site = site if site is not None else prepare(pages, cfg, sources_re, targets_re, sources_list, targets_list)
    pages, titles, finder, sources = site["pages"], site["titles"], site["finder"], site["sources"]

    anchors = {}  # (source, target) -> (phrase, exact/partial, block index)
    progress = Progress("searching phrases", len(sources), "pages")
    for i in sources:
        progress.step()
        linked = already_linked(pages[i], site["sitewide"])
        for j in likely_targets(site, site["source_keys"][i]):
            t = pages[j]
            # links only within one language (/en/ versions etc. are separate)
            if j != i and norm_url(t["url"]) not in linked and t["lang"] == pages[i]["lang"]:
                found = finder.find_in_blocks(pages[i].get("blocks", []), titles[i], titles[j], t["h1"], t["url"],
                                              pages[i]["lang"])
                if found:
                    anchors[(i, j)] = found

    template = drop_template_phrases(anchors, cfg, len(sources))
    # a phrase that is the exact name of another page is reserved for that page
    reserved = 0
    all_targets = {**site, "index": {}}
    for j, words_j in enumerate(site["vocab"]):
        if j in site["archives"]:
            continue  # an archive's name (a tag) reserves nothing
        for w in words_j:
            all_targets["index"].setdefault(word_key(w), []).append(j)
    for (i, j), (phrase, kind, _) in list(anchors.items()):
        if kind == "partial" and any(
                k != j and pages[k]["lang"] == pages[i]["lang"]
                and (m := finder.find(phrase, "", titles[k], pages[k]["h1"], pages[k]["url"], pages[k]["lang"]))
                and m[1] == "exact"
                for k in likely_targets(all_targets, text_keys(phrase, pages[i]["lang"]))):
            del anchors[(i, j)]
            reserved += 1

    info = {"languages": dict(Counter(p["lang"] for p in pages)), "sources": len(sources),
            "listing pages (not sources)": site["listings"], "archives (not targets)": len(site["archives"]),
            "template phrases": template, "reserved phrases": reserved}
    if site["skipped_lang"]:
        info["pages in unsupported languages"] = site["skipped_lang"]
    return make_rows(site, anchors), info


def keyword_candidates(pages: list[dict], cfg: dict, keywords: list[dict], sources_re: str | None = None,
                       sources_list: set[str] | None = None,
                       site: dict | None = None) -> tuple[list[dict], dict, list[dict]]:
    """Keyword mode: only the given phrases, each linked to its (given or auto-picked) target."""
    site = site if site is not None else prepare(pages, cfg, sources_re, sources_list=sources_list)
    pages, titles, finder, sources = site["pages"], site["titles"], site["finder"], site["sources"]
    resolved, warnings = kw.resolve(keywords, pages, titles, skip=site["archives"])
    for w in warnings:
        print(f"  ! {w}")

    anchors, keyword_of = {}, {}
    progress = Progress("searching keywords", len(resolved), "keywords")
    for k in resolved:
        progress.step()
        j, target = k["target"], pages[k["target"]]
        n_words = len(content_words(k["keyword"], target["lang"]))
        kw_keys = [word_key(w) for w in content_words(k["keyword"], target["lang"])]
        for i in sources:
            if i == j or pages[i]["lang"] != target["lang"] or (i, j) in anchors:
                continue
            if sum(key in site["source_keys"][i] for key in kw_keys) < min(2, n_words):
                continue  # not enough keyword words on the page
            if norm_url(target["url"]) in already_linked(pages[i], site["sitewide"]):
                continue
            found = finder.find_in_blocks(pages[i].get("blocks", []), titles[i], k["keyword"], "", "",
                                          target["lang"], min_hits=min(2, n_words))
            if found and (k["match"] == "partial" or found[1] == "exact"):
                anchors[(i, j)] = found
                keyword_of[(i, j)] = k["keyword"]
    # no template-phrase rule here: the keywords are chosen on purpose, and template blocks are
    # already stripped by the crawler, so a keyword repeated across many pages is a real use
    info = {"keywords": len(keywords), "resolved": len(resolved), "sources": len(sources)}
    return make_rows(site, anchors, keyword_of), info, resolved


def keyword_summary(resolved: list[dict], rows: list[dict], pages: list[dict]) -> list[dict]:
    out = []
    for k in resolved:
        mine = [r for r in rows if r.get("keyword") == k["keyword"]]
        reasons = Counter(r["decision_reason"] for r in mine if r["decision"] == "reject")
        out.append({
            "keyword": k["keyword"], "match": k["match"], "target_url": k["target_url"],
            "target_auto_picked": int(k["auto_target"]), "pages_with_phrase": len(mine),
            "links_to_insert": sum(r["decision"] == "accept" for r in mine),
            "top_reject_reasons": ", ".join(f"{r} {n}" for r, n in reasons.most_common(3)),
        })
    return out


def judge(rows: list[dict], ddir: Path, workers: int) -> float:
    """Judges every pair with its own decision call, cached in jev_pairs.jsonl."""
    cache_path = ddir / "jev_pairs.jsonl"
    cache = {r["key"]: r["response"] for r in read_jsonl(cache_path)}
    version = jev_version()
    keys = [pairs.cache_key(r["_state"], r["lang"], version) for r in rows]
    # a malformed answer cached by an older version is asked again
    todo = {k: (r["_state"], r["lang"]) for k, r in zip(keys, rows)
            if k not in cache or not pairs.well_formed(cache[k], r["lang"])}
    cost, failed, refused_keys = 0.0, 0, set()
    if todo:
        jev_endpoint()  # fail fast with a clear message when no key is set
        print(f"judging {len(todo)} pairs with {version} via {jev_provider()} ({len(rows) - len(todo)} cached)...")
    progress = Progress("judged", len(todo), "pairs")
    with closing(parallel(lambda k: pairs.judge(*todo[k]), list(todo), workers)) as answers:
        for k, resp, err in answers:
            if err is None and pairs.is_refusal(resp):
                refused_keys.add(k)
                print("  ! Decision model refused pair (safety filter)")
                progress.step()
                continue
            if err is None and not pairs.well_formed(resp, todo[k][1]):
                err = JevError(f"unexpected answer format: {json.dumps(resp)[:200]}")
            if isinstance(err, JevError) and err.fatal:
                raise FatalApiError(f"Decision API: {err}\nstopped before sending the remaining pairs; "
                                    f"{progress.done} answers are cached and will not be paid for again")
            if err is not None:
                if not isinstance(err, JevError):
                    raise err
                failed += 1
                print(f"  ! Decision API: {str(err)[:200]}")
                continue
            append_jsonl(cache_path, {"key": k, "response": resp})
            cache[k] = resp
            cost += resp.get("usage", {}).get("cost", 0) or 0
            progress.step()
    if todo and failed > 0.2 * len(todo):
        raise RuntimeError(f"Decision API failed on {failed} of {len(todo)} pairs - stopping this domain")
    for r, k in zip(rows, keys):
        if k in refused_keys:
            r["decision_reason"] = "refused"
        elif k in cache and pairs.well_formed(cache[k], r["lang"]):  # a bad answer asked again without luck stays unjudged
            r.update(pairs.summarize(cache[k], r["lang"]))
    refused_note = f", {len(refused_keys)} refused" if refused_keys else ""
    print(f"{version}: {len(todo) - failed - len(refused_keys)} new pairs, {len(rows) - len(todo)} cached{refused_note}, "
          f"cost {jev_cost(cost, 4)}")
    return cost


def jev_cost(cost: float, digits: int = 3) -> str:
    """Direct TypeSafe / Google APIs may not report a cost per call."""
    if not cost and jev_provider() == "TypeSafe":
        return "billed by TypeSafe"
    if not cost and jev_provider() == "Google":
        return "free tier / billed by Google"
    return f"${cost:.{digits}f}"


def select(rows: list[dict], cfg: dict, max_links: int, inbound: Counter | None = None) -> None:
    """Sets decision (accept/reject) and decision_reason on every pair. The report applies the same
    rules in the browser (evaluate() in report.py) - change both; tests/test_parity.py compares them."""
    for r in rows:
        if "score" in r:
            r["decision_reason"] = pairs.reject_reason(r, cfg)
        elif r.get("decision_reason") != "refused":
            r["decision_reason"] = "not_judged"
    orphan_boost = cfg.get("orphan_boost") or 0

    def sort_key(r: dict) -> tuple:
        boost = 0.0
        if orphan_boost and inbound is not None:
            n_in = inbound.get(norm_url(r["target_url"]), 0)
            boost = orphan_boost if n_in == 0 else (orphan_boost / 2 if n_in <= 2 else 0.0)
        return (-(r["score"] + boost), -r["jev_context"], -r.get("jev_value", 0), -(r.get("similarity") or 0),
                r["source_url"], r["target_url"])  # the last two: equal scores never depend on the order of rows

    passing = sorted((r for r in rows if not r["decision_reason"]), key=sort_key)
    # one phrase in the text carries one link, and so do two phrases that overlap ("Google Search
    # Console" and "Search Console" in the same sentence); then the per-page and per-target limits - a page
    # named in many texts (a guide to a tool every post mentions) gets its best links, not one from each;
    # keyword mode has none: the phrases and targets are the user's own list
    used_phrases, places, per_page, per_target = set(), {}, Counter(), Counter()
    target_max = cfg.get("max_links_per_target") or 0
    for r in passing:
        key = (r["source_url"], r["anchor"].lower())
        taken = places.setdefault(r["source_url"], [])
        if key in used_phrases or any(pairs.same_place(r.get(POSITION, ""), p) for p in taken):
            r["decision_reason"] = "duplicate_phrase"
        elif per_page[r["source_url"]] >= max_links:
            r["decision_reason"] = "limit"
        elif target_max and not r.get("keyword") and per_target[r["target_url"]] >= target_max:
            r["decision_reason"] = "target_limit"
        else:
            used_phrases.add(key)
            taken.append(r.get(POSITION, ""))
            per_page[r["source_url"]] += 1
            per_target[r["target_url"]] += 1
    for r in rows:
        r["decision"] = "reject" if r["decision_reason"] else "accept"


def process(domain: str, args, cfg: dict) -> dict:
    run_at = now()
    print(f"\n=== {domain} · {shown(run_at)}")
    ddir = data_dir(domain)
    started = time.monotonic()
    if not args.no_crawl:
        crawl_kw = {k: v for k, v in (
            ("max_pages", getattr(args, "max_pages", None)),
            ("resume", getattr(args, "resume", False)),
            ("incremental", getattr(args, "incremental", False)),
            ("follow_links", getattr(args, "follow_links", False)),
        ) if v}
        max_depth = getattr(args, "max_depth", DEFAULT_MAX_DEPTH)
        if max_depth != DEFAULT_MAX_DEPTH:
            crawl_kw["max_depth"] = max_depth
        render_js = getattr(args, "render_js", "off")
        if render_js != "off":
            crawl_kw["render_js"] = render_js
        crawl(domain, args.sitemap, args.delay, **crawl_kw)
    pages = read_jsonl(ddir / "pages.jsonl")
    if not pages or "blocks" not in pages[0]:
        raise RuntimeError("no up-to-date pages.jsonl - run without --no-crawl")
    if not args.no_crawl and not args.dry_run:
        verify_previous(ddir, pages)

    resolved = None
    sources_list = load_url_list(args.sources_file, domain)
    targets_list = load_url_list(args.targets_file, domain)
    crawled = {norm_url(p["url"]) for p in pages}
    for name, lst in (("--sources-file", sources_list), ("--targets-file", targets_list)):
        missing = sorted(lst - crawled) if lst else []
        if missing:
            print(f"  ! {name}: {len(missing)} URL(s) not in the crawl (not in the sitemap?): "
                  + ", ".join(missing[:5]) + (" ..." if len(missing) > 5 else ""))
    if args.keywords:
        site = prepare(pages, cfg, args.sources, sources_list=sources_list)
        rows, info, resolved = keyword_candidates(pages, cfg, kw.load_keywords(args.keywords), args.sources,
                                                  sources_list, site=site)
    else:
        site = prepare(pages, cfg, args.sources, args.targets, sources_list, targets_list)
        rows, info = find_candidates(pages, cfg, args.sources, args.targets, sources_list, targets_list, site=site)
    print(f"pages: {len(pages)}, " + ", ".join(f"{k}: {v}" for k, v in info.items())
          + f", pairs with a phrase: {len(rows)}")
    by_meaning = getattr(args, "fanout", False) or getattr(args, "semantic", False)
    broken_links = []
    if not args.dry_run and not getattr(args, "no_link_check", False):
        broken_links = broken.find(site, ddir, args.delay)
    # a broken link meant for a page is repaired, not doubled by a new link to it
    repair = {(b["source_url"], b["suggested_url"]) for b in broken_links if b["suggested_url"]}
    if repair:
        kept = [r for r in rows if (r["source_url"], r["target_url"]) not in repair]
        print(f"broken links: {len(broken_links)} (pairs left out - repair the link instead: {len(rows) - len(kept)})")
        rows = kept
    elif broken_links:
        print(f"broken links: {len(broken_links)}")
    if args.dry_run:
        cache = {r["key"] for r in read_jsonl(ddir / "jev_pairs.jsonl")}
        version = jev_version()
        new = sum(pairs.cache_key(r["_state"], r["lang"], version) not in cache for r in rows)
        print(f"to judge with {version}: {new} (the rest is cached), estimated cost ${new * cost_per_pair(version):.3f}")
        if not args.no_embeddings:
            print(f"pages to embed: {embeddings.count_new(pages, ddir)} (the rest is cached)")
        extra = fanout.dry_run(pages, cfg, args, ddir, domain) if by_meaning else {}
        return {"domain": domain, "pairs": len(rows), "to judge": new, **extra}

    vectors, emb_cost = {}, 0.0
    if not args.no_embeddings:
        try:
            vectors, emb_cost = embeddings.embed_pages(pages, ddir, min(args.workers, 4))
        except JevError as e:
            if e.status in (401, 402, 403):
                hint = "check OPENROUTER_API_KEY and the credits on openrouter.ai"
            elif e.status == 404:
                hint = "check EMBEDDING_MODEL in .env"
            else:
                hint = "the API may be down for a moment"
            print(f"  ! embeddings: {str(e)[:300]}\n    continuing without similarity and the topic map - {hint}, "
                  f"then run `internal-linking embed --domain {domain}`")
    fan, fan_cost = None, 0.0
    if by_meaning:
        extra, fan, fan_cost = fanout.run(pages, cfg, args, ddir, domain,
                                          {(r["source_url"], r["target_url"]) for r in rows} | repair,
                                          site=site)
        rows += extra
    embeddings.add_similarity(rows, vectors)
    cost = judge(rows, ddir, args.workers) if rows else 0.0
    select(rows, cfg, args.max_links or cfg["max_links_per_page"], inbound=fanout.inbound_counts(pages))
    accepted = [r for r in rows if r["decision"] == "accept"]
    rejected = [r for r in rows if r["decision"] == "reject"]

    rows.sort(key=lambda r: (r["decision"] != "accept", r["source_url"], -r.get("score", 0)))
    for name in ("fanout.json", "fanout.csv", "fanout_gaps.csv", "broken_links.csv"):  # no stale results
        (ddir / name).unlink(missing_ok=True)
    if broken_links:
        broken.write(ddir, broken_links)
    if fan and fan["items"]:
        fanout.write_results(ddir, fan, rows)
    fields = FIELDS + (["keyword"] if resolved is not None else [])
    write_csv(ddir / "recommendations.csv", rows, fields + [POSITION])
    write_csv(ddir / "links.csv", accepted, fields[2:])
    max_links = args.max_links or cfg["max_links_per_page"]
    atomic_write_text(ddir / "links-for-agent.md", agent.agent_markdown(domain, accepted, agent.thresholds(cfg, max_links),
                                                                        run_at, broken_links), encoding="utf-8")
    summary = None
    if resolved is not None:
        summary = keyword_summary(resolved, rows, pages)
        write_csv(ddir / "keywords_summary.csv", summary, list(summary[0].keys()) if summary else ["keyword"])
    pages_with = len({r["source_url"] for r in accepted})
    stats = {"Decision cost": jev_cost(cost)}
    if vectors:
        stats["Embeddings cost"] = f"${emb_cost:.3f}"
    if by_meaning:
        stats["Fan-out cost"] = f"${fan_cost:.3f}"
    # when the run was made and what it cost - `report`, `embed` and `verify` rebuild the report with it
    atomic_write_text(ddir / "run.json", json.dumps({"run_at": run_at, "version": agent.__version__, "model": jev_version(),
                                                     "stats": stats, "pages": len(pages), "links": len(accepted),
                                                     "broken": len(broken_links)}, indent=2) + "\n", encoding="utf-8")
    write_report(ddir / "report.html", domain, rows, cfg, max_links, stats, pages=pages, vectors=vectors)
    print(f"links to insert: {len(accepted)} on {pages_with} pages "
          f"(rejected: {dict(Counter(r['decision_reason'] for r in rejected))})")
    print(f"done in {time.monotonic() - started:.0f} s")
    print(f"→ {ddir / 'report.html'}\n→ {ddir / 'links.csv'}\n→ {ddir / 'links-for-agent.md'} (for a coding agent)")
    if broken_links:
        print(f"→ {ddir / 'broken_links.csv'} (links to repair - also in links-for-agent.md)")
    if fan and fan["items"]:
        print(f"→ {ddir / 'fanout.csv'} (every sub-query)\n→ {ddir / 'fanout_gaps.csv'} (content gaps)")
    return {"domain": domain, "links": len(accepted), "pages": pages_with, "cost": round(cost + emb_cost + fan_cost, 4)}


def verify_previous(ddir: Path, pages: list[dict]) -> None:
    """The links handed out by the previous run (links-for-agent.md), checked on the fresh crawl
    before this run replaces them - inserted links drop out of the new suggestions as "already
    linked", and their check stays in verify.csv and the report's Verification tab."""
    previous = ddir / "links-for-agent.md"
    if not previous.exists():
        return
    try:
        links = agent.read_links(previous)
    except RuntimeError as e:
        print(f"  ! {e}")
        return
    if not links:
        return
    by_url = {norm_url(p["url"]): p for p in pages}
    results = verify.check_pages(links, by_url, "crawl")
    for r in results:
        if r["status"] in ("ok", "other_text", "other_place") and norm_url(r["target_url"]) not in by_url:
            r["note"] = (r["note"] + "; " if r["note"] else "") + "target not in this crawl (404, redirect or noindex?)"
    write_csv(ddir / "verify.csv", results, verify.FIELDS)
    shutil.copy(previous, ddir / "links-previous.md")
    print(f"links handed out last time: {verify.summary(results)} → {ddir / 'verify.csv'}")


def run(args) -> None:
    domains = list(args.domain)
    if args.domains_file:
        domains += [ln.strip() for ln in Path(args.domains_file).read_text(encoding="utf-8-sig").splitlines()
                    if ln.strip() and not ln.startswith("#")]
    if not domains:
        raise SystemExit("give --domain or --domains-file")
    if args.sitemap and len(domains) > 1:
        raise SystemExit("--sitemap works with a single domain only")
    for name in ("sources", "targets", "fanout_pages"):
        check_regex(f"--{name.replace('_', '-')}", getattr(args, name, None))
    if (getattr(args, "fanout", False) or getattr(args, "semantic", False)) and args.no_embeddings:
        raise RuntimeError("--fanout and --semantic match paragraphs by their embeddings - drop --no-embeddings")
    if getattr(args, "fanout", False) and args.keywords:
        raise RuntimeError("--fanout works in automatic mode - drop --keywords")

    cfg = load_config(args.config, jev_version())
    print(f"{jev_version()} · {agent.thresholds(cfg, args.max_links or cfg['max_links_per_page'])}")
    summary = []
    for d in dict.fromkeys(domains):
        try:
            summary.append(process(d, args, cfg))
        except FatalApiError:
            raise  # a key or credit problem: the next domains would fail the same way
        except RuntimeError as e:
            print(f"! {d}: {e}")
            summary.append({"domain": d, "error": str(e)[:120]})
    if len(summary) > 1:
        print("\n=== summary")
        for s in summary:
            print("  " + ", ".join(f"{k}: {v}" for k, v in s.items()))
    if any("error" in s for s in summary):
        raise SystemExit(1)  # a failed domain fails the command - scripts and the panel see it


def add_parser(sub) -> None:
    p = sub.add_parser("run", help="crawl, judge and report internal links for one or more domains")
    p.add_argument("--domain", action="append", default=[], help="domain (repeatable)")
    p.add_argument("--domains-file", help="file with one domain per line (# for comments)")
    p.add_argument("--keywords", help="keyword mode: CSV/TXT with the phrases to link (see keywords.py)")
    p.add_argument("--max-links", type=int, help="max new links per page (default from config)")
    p.add_argument("--sources", help="regex on the URL path: only these pages get links (e.g. '/blog/')")
    p.add_argument("--targets", help="regex on the URL path: links only to these pages "
                                     "(e.g. '/kategoria-produktu/|/blog/' in a large shop)")
    p.add_argument("--sources-file", help="file with the URLs (or paths) that get links, one per line")
    p.add_argument("--targets-file", help="file with the URLs (or paths) links may point to, one per line")
    p.add_argument("--no-crawl", action="store_true", help="reuse the saved pages.jsonl")
    p.add_argument("--dry-run", action="store_true", help="count pairs and estimate cost without calling the decision model")
    p.add_argument("--no-embeddings", action="store_true",
                   help="skip page embeddings (no similarity, no topic map in the graph)")
    p.add_argument("--sitemap", help="sitemap URL (single domain only)")
    p.add_argument("--delay", type=float, default=0.5, help="seconds between page downloads")
    p.add_argument("--max-pages", type=int, help="stop crawling after this many usable pages")
    p.add_argument("--resume", action="store_true", help="continue an interrupted crawl from pages.partial.jsonl")
    p.add_argument("--incremental", action="store_true",
                   help="reuse unchanged pages from pages.jsonl via sitemap lastmod and ETag / Last-Modified")
    p.add_argument("--follow-links", action="store_true",
                   help="crawl by following internal links from the homepage instead of using a sitemap")
    p.add_argument("--max-depth", type=int, default=DEFAULT_MAX_DEPTH,
                   help=f"maximum link depth when crawling by links (default {DEFAULT_MAX_DEPTH})")
    p.add_argument("--render-js", nargs="?", const="always", default="off", choices=render.RENDER_MODES,
                   help="render JS/SPA pages with Playwright: off (default), auto (JS shells only), or always")
    p.add_argument("--no-link-check", action="store_true",
                   help="do not check links in the content to pages outside the crawl (broken links)")
    p.add_argument("--workers", type=int, default=12, help="parallel decision calls (lower it on 429 errors)")
    f = p.add_argument_group("fan-out and semantic phrases (see docs/fanout.md)")
    f.add_argument("--fanout", action="store_true",
                   help="query fan-out: the sub-queries of hub pages, who answers them, links to the pages that do")
    f.add_argument("--semantic", action="store_true",
                   help="also link pages from paragraphs close in meaning to them, without their name in the text")
    f.add_argument("--gsc", help="Search Console CSV with page + query (+ clicks, impressions) - optional")
    f.add_argument("--fanout-pages", help="regex on the URL path: only these pages are hubs")
    f.add_argument("--fanout-pages-file", help="file with the hub URLs (or paths), one per line")
    f.add_argument("--fanout-max", type=int, default=100, help="most hubs, the best linked first (default 100)")
    p.set_defaults(func=run)
