# Changelog

## 0.8.0 - 2026-12-28

- **Dictionary-backed Polish and English lemmatisation (`simplemma`):** matches Polish stem alternations (`pies`/`psa`, `błąd`/`błędy`, `dzień`/`dnia`, `ręka`/`ręce`, `światło`/`świetle`, `węgiel`/`węgla`, `las`/`lesie`, `okno`/`oknem`, `Praga`/`Pradze`, gerund genitive plurals `-ań`/`-eń`) and short inflected words in Polish and English (`dom`/`domach`, `bot`/`botów`, `cena`/`cenach`, `city`/`cities`, `child`/`children`, `tax`/`taxes`, `knife`/`knives`). Separates unrelated dictionary lemmas (`wyszukiwanie` vs `wyszukiwarka`, `blokuje` vs `blokad`, `konto` vs `kontra`) and prevents partial Polish anchors from starting or ending on conjugated verbs. On the hand-labelled `krysmalski.pl` benchmark, candidate pairs sent to the decision model drop from **236 to 204 (-14% API cost)** and bad pairs dropped before calling the model jump from **45 to 85** with zero good links lost.
- **Smart crawl (`--incremental`, `--follow-links`, `--max-depth`, `--max-pages`, `--resume`):**
  - Incremental re-crawls (`--incremental`) skip unchanged pages using sitemap `<lastmod>` and HTTP `ETag` / `Last-Modified` (`304 Not Modified`).
  - Link-following BFS crawler (`--follow-links`, and automatic fallback when no sitemap exists) discovers internal pages from the homepage, respects `robots.txt` and `noindex, follow`, and stops at `--max-depth` (default `5`) and `--max-pages` (default `500` in link-crawl mode).
  - Crawls checkpoint progress to `pages.partial.jsonl` so an interrupted crawl can continue with `--resume`. Also honours `X-Robots-Tag: noindex`, falls back to `https://www.` when the bare host is unreachable, and tolerates invalid `<meta charset>` values.
- **Optional Playwright rendering for JS/SPA pages (`--render-js`):** install with `pip install "internal-linking[js]" && playwright install chromium` and pass `--render-js auto` (renders only JS shells) or `--render-js always` to `crawl`, `run`, or `verify` (also exposed in the panel UI).
- **Large-site scalability:**
  - Embeddings and passage caches now use a compact binary SQLite store (`embeddings.db`, `passages.db`, `float32` BLOBs with WAL and key-scoped queries), automatically migrating any legacy `.jsonl` cache once without losing paid vectors.
  - `broken.py` checks links outside the crawl concurrently with a shared rate limiter.
  - `topic_map()` uses fast `PCA(2)` above 2,000 pages (`max_iter=500` above 800), and `report.html` caps embedded rows at 10,000 (keeping all accepted links and highest-scoring rejected rows while leaving every pair in `recommendations.csv`).
- **Hardening, security & cross-platform polish:**
  - Atomic writes (`tempfile` + `os.replace`) for JSONL, CSV, `config.json`, `run.json`, `links-for-agent.md`, `report.html`, and `.env` (`0600` on POSIX); `read_jsonl()` skips corrupt/truncated lines instead of crashing; stat-cached `.env` loading; thread locks and memory bounds in `ui/server.py`, `quality/label.py`, and `fanout.py`.
  - Sandbox `Content-Security-Policy` on served HTML reports, fixed `?download` `Content-Disposition` header, `Content-Length` / `from` validation, `safeHref()` blocking `javascript:` URLs, escaped HTML copy with clipboard fallback, and `refused` parity in `report.html`.
  - IDN domain support (Punycode normalisation), non-Polish Unicode letters preserved in `words()`, Windows `SHGetKnownFolderPath` Downloads detection in `verify --links latest`, and graceful job stop (`CTRL_BREAK_EVENT` / `SIGINT` with `terminate()` fallback).
- **Default thresholds follow the decision model.** Gemini Decision 2 scores more carefully than Jev, so Jev's 0.90 threw away half of its good links. With Gemini a run now uses `score_min` 0.75 and `context_min` 0.70: 20 good links of 23 rated ones on the hand-labelled blog instead of 10 of 11. Values in your own `config.json` still win. `run` prints the thresholds it uses, *Settings* shows the defaults of the chosen model, `report` uses those of the model that gave the scores, and `evaluate` may go down to that model's default score (`--score-floor` still sets it by hand).
- **The report shows exactly the links of `links.csv`.** It ignored the link value and `orphan_boost` when choosing between equal scores, rounded thresholds to whole percent, and could open with sliders saved under older thresholds. A test now runs the report's own code next to the Python rules.
- **The same data gives the same links.** Removing post excerpts depended on the order of a Python set, so on some sites a second run picked slightly different links and paid for 21-33 pairs again.
- **Overlapping phrases carry one link.** "Google Search Console" and "Search Console" in the same sentence are no longer both proposed. `recommendations.csv` has a new last column, `position`, for this.
- **Broken links are checked at the address as written** - with `www`, the query and without an added trailing slash, which some servers answer with a 404. An article about 404 errors is no longer taken for a missing page. Pages saved by an older version get the address form of their site; crawl again for the exact ones.
- **Hyphenated words and two-letter topics are found:** "e-mail marketing", "pozycjonowanie e-commerce", "on-page", "AI", "UX". On a site that writes about AI all the time, "AI" alone does not turn a generic phrase into a link. Expect some new pairs to be judged on the next run (about 35 of 1,180 on krysmalski.pl, half a cent).
- **An acronym spelled letter by letter is one word:** "E-E-A-T" was read as four letters and ignored. When only one page has it in its title or H1, the acronym alone is a link to that page - on krysmalski.pl 4 good links to the E-E-A-T guide that were not proposed before.
- **Fan-out and semantic links can start and end on a hyphenated word** ("e-mail marketing", "On-Page SEO", "12-yard skip"), and "e-commerce" no longer counts as sharing a word with "e-mail" because of the "e".
- **Benchmark:** every pair now has an answer from every model, the 13 new ones included.
- **Docs:** a short README with a one-command start (`uvx`); the details moved to `docs/`.

## 0.7.0 - 2026-12-21

- **OpenRouter Decisions API v1 & multi-provider models:** migrated default endpoint from `/api/alpha/decisions` to `https://openrouter.ai/api/v1/decisions`; added `google/gemini-decision-2` and `typesafe/jev-1.16` support, direct Google AI Studio support (`GEMINI_API_KEY`, `generativelanguage.googleapis.com/v1beta/decisions`), `DECISION_MODEL` / `DECISION_PROVIDER` env vars (legacy `JEV_MODEL` / `JEV_API_URL` still work), thread-local HTTP connection pooling, and graceful refusal handling (`decision_reason = "refused"`, not cached or counted against the 20% failure abort).
- **Updated label `"Decision cost"`:** renamed `"Jev cost"` to `"Decision cost"` in `pipeline.py`, `report.py`, and the panel (`ui/app.js`), with backwards-compatible fallback for existing `run.json` files that still store `"Jev cost"`.
- **Updated `--dry-run` cost estimates:** calibrated `cost_per_pair()` from measured Polish SEO token counts (~1,407 input tokens for Gemini Decision 2 → `$0.00014`, ~1,908 for Jev → `$0.00008`).
- **New config knobs & ranking:** added `value_min`, `orphan_boost`, and `anchor_pick_min` (all `0` by default), plus `jev_value` as a tie-breaker in `select()`; `run.json` records `model`; `report.py` shows the model in the subtitle, maps `refused`, and includes `meaning_score_min` + broken links in `agentMarkdown()`.
- **Polish NLP & fan-out:** allowed Polish nouns ending in `-ć`/`-ość` (`treść`, `część`, `jakość`, `widoczność`, …) at phrase edges in `passages.edge_word()`, added `Instruct:` query prefix only for Qwen/instruct embedding models, vectorized `fanout.coverage()` matrix multiplication, and reused the prepared `site` dict across `pipeline.py`.
- **Crawler & broken links:** added gzip decompression and namespace-agnostic XML tag matching for sitemaps, retries on `429`/`5xx`/network errors in `fetch()`, `<meta charset>` decoding for soft-404 checks, and naive ISO timestamp handling in `broken.py`.
- **Panel & `label` security:** added `GEMINI_API_KEY` and model configuration (`DECISION_MODEL`, `DECISION_PROVIDER`, `EMBEDDING_MODEL`, `FANOUT_MODEL`) to Panel *Settings*, plus `Host` validation, `X-Token` CSRF protection, URL escaping, and fan-out/semantic context display in `quality/label.py`.
- **Model comparison benchmark:** added `tests/compare_models.py` and cached OpenRouter responses under `tests/benchmark/krysmalski.pl/compare/` comparing `typesafe/jev-1.13`, `typesafe/jev-1.16`, and `google/gemini-decision-2` (see [docs/models.md](docs/models.md) and [docs/model-comparison.md](docs/model-comparison.md)).

## 0.6.1 - 2026-10-12
- **Broken internal links:** every `run` checks the links in the content that point to pages of the site outside the crawl - one request each, cached for a week, `--no-link-check` skips it. A 404, a 410 or a "soft 404" (a 200 page titled "not found", as many CMSs serve for a missing post) is listed with the page the link was meant for (by its text and the old address), in `broken_links.csv`, a *Broken links* tab in the report and a *Broken links to repair* section in `links-for-agent.md`. A new link for the same pair is not proposed - the old one is repaired.
- **Better link text for fan-out and semantic links:** a phrase starts and ends on a word that can name a topic - no Polish infinitive ("rozróżnić naturalne linki…"), no short lower-case word ("Zasięg vs"); words count as shared with the target only in an inflected form, not by a common stem ("Strategiczne" ≠ "Strategia"); Jev is asked for a phrase naming the target's topic, not an action.
- **A stricter bar for links found by meaning:** `meaning_score_min` (0.93, a slider in the report) on top of the usual thresholds.
- **Benchmark:** the fan-out and semantic pairs of the hand-labelled run are part of `tests/benchmark/` - the candidates found, the Jev answers and a label per pair; the test fails if a good pair stops reaching Jev or the picked links lose precision.

  On that run, against the hand labels: the 6 fan-out and semantic links went from 2 good (33%) to 2 links, both good; the other 4 are gone - 3 lost their bad link text, 1 is now the repair of a broken link. All 4 good pairs still reach Jev. The threshold was set on these 29 pairs, so treat it as a first guess.

## 0.6.0 - 2026-10-12
- **Query fan-out** (`run --fanout`, off by default): for the hub pages - the best linked content pages, or the ones you pick - the tool gets the searches each page and its neighbours should answer: real queries from a Search Console export (`--gsc`, optional) and 10-15 sub-queries from a model on OpenRouter (`FANOUT_MODEL`, `deepseek/deepseek-v4-pro` by default, about $0.0003 per hub, cached). Every sub-query is matched to the site's paragraphs: the hub answers it, a page it links to does, a page it does not link to does - a **link** - or nobody does - a **content gap**. See [Fan-out](README.md).
- **Semantic phrases** (`run --semantic`): links to pages from paragraphs close to them in meaning, also when the text never names them.
- Both find pages phrase matching cannot - nobody names them - and go through the same Jev judgement, thresholds and limits. Jev picks the link text among the paragraph's own phrases.
- New: `fanout.csv`, `fanout_gaps.csv`, a *Fan-out* tab in the report and the panel (coverage per hub, sub-queries with filters, the links found), match types `fanout` / `semantic`, `passage_similarity` and `subquery` columns (at the end of the CSV files), paragraph embeddings cached in `passages.jsonl`.
- `evaluate` measures fan-out and semantic pairs on their own (precision, AUC of `passage_similarity`) and keeps them out of the threshold search; `sample --anchor-type fanout` draws only them.
- Phrase matching is unchanged: the benchmark gives the same 230 pairs and 90% precision.

  First run on the hand-labelled 63-page blog (49 hubs, no Search Console data): 714 sub-queries - the hub answers 383, a page it links to 16, a page it does not link to 57, nobody 258; 29 new pairs judged, 6 more links (5 semantic, 1 fan-out), none of the phrase-matched links lost; $0.015 for the sub-queries and $0.003 for 1,558 paragraph embeddings. Not hand-labelled yet - check a sample before relying on them.

## 0.5.1 - 2026-10-11
- **Cleaner phrases, fewer paid calls:**
  - a phrase never runs into a bracket or a quote ("indexing (does Google" → "indexing");
  - a partial phrase never spans a conjunction ("ChatGPT or Gemini"); a full page name may;
  - the first and last word of a partial phrase must be the target's own word, not just a shared stem;
  - text outside any paragraph, list or table (FAQ toggles, copy buttons, tables built from divs) is no longer a link source.
  
  On a hand-labelled 63-page blog this sends 230 pairs to Jev instead of 268 (44 bad ones gone, no good one lost), precision 19/21 (was 19/22), and two good links lost to a badly cut phrase come back.
- **Benchmark:** `tests/benchmark/` holds that real run (pages, Jev answers, every judged pair labelled by hand); a test replays it without network and fails if a change loses a good pair, lowers precision below 90% or sends more pairs to Jev. `python tests/bench.py <folder>` prints the numbers.

## 0.5.0 - 2026-10-11
- **Clear errors:** every command ends with `! what went wrong - what to do` and exit code 1 instead of a Python trace: no results yet ("run `internal-linking run` first"), a missing file, a bad `--sources` regex, a broken `config.json`, a domain that does not answer, no sitemap, a sitemap whose pages cannot be used (with the reason: robots.txt, noindex, redirects...). `--debug` shows the trace; anything unexpected asks to be reported.
- **No money spent on failing calls:** a bad key, no credits or a wrong model (401/402/403/404) stops the run after the first answer instead of sending every pair; Ctrl+C cancels the queued calls (answers already received stay cached); a 429 waits as long as the API asks (`Retry-After`); a malformed answer is not cached.
- `run` exits with code 1 when a domain fails, so scripts - and the panel - see it; failed commands show as "failed" in the panel.
- Files that are not web pages (PDF...) in the sitemap are skipped; the crawler's user agent carries the real version.
- Windows: config and domain files are read as UTF-8, uploads in the panel work.
- `scipy` is a declared dependency; tests run on Python 3.10-3.13 on Linux, macOS and Windows in CI.

## 0.4.1 - 2026-10-11
- **At most 5 new links to one page** (`max_links_per_target` in `config.json`, 0 = no limit; a slider in the report). A page named in many texts - say a Google Search Console guide on an SEO blog - got a link from nearly every post with the same anchor; now it gets the best ones (score, then how closely the passage is about it), and the rest are in *Rejected* as "per-target limit". Keyword mode is not limited.
- Panel: the *Run* form shows only the sitemap; page choice, options, limits and speed are under *Advanced*, which shows how many are changed and has *Back to defaults*. The same for the delay in *Verify* and the port in *Quality*.

## 0.4.0 - 2026-10-11
- **Panel:** `internal-linking ui` opens a local page in the browser to run everything by clicking, on the files in `data/`: domains with their last run and how many links are inserted, run / embed / report / verify / sample / evaluate / label with options and the output live, verification results with filters, files and past runs, API keys (saved to `.env`, never shown back) and thresholds. Nothing new to install.
- Every job started from the panel keeps its output in `data/<domain>/logs/`.
- `verify --links latest` takes the newest `links-for-agent-<domain>-….md` from `~/Downloads`; a missing file gives a message with the link lists in that folder instead of an error trace.

## 0.3.1 - 2026-10-11
- Timestamps: the report header shows when the run was made (and when the report was rebuilt, if later), `links-for-agent.md` when it was generated and from which run, and files downloaded from the report carry the date and time in their names (`links-for-agent-example.com-2026-10-11-1312.md`).
- `run.json` keeps each run's time and costs, so `report`, `embed` and `verify` rebuild the report without losing the Jev cost.

## 0.3.0 - 2026-10-11
- **Insert and verify:** `links-for-agent.md` - the links with instructions for a coding agent (Claude Code, Antigravity...) that inserts them in the site's source (Astro, MDX, HTML...); `internal-linking verify` checks the result on the live site or a local preview and fills the report's new Verification tab; each `run` checks the previous list on the fresh crawl.
- **Fixed:** excerpts of posts on tag, category and blog index pages are no longer link sources (a listing of `<article>` cards is read whole); the labelling sample now shows the passage Jev judged; pages without a charset header are decoded by their `<meta charset>`.
- **Changed:** tag, author and date archives are never link targets (`archive_patterns` in `config.json`; categories still are); the report tells true orphans (no internal link at all) from pages linked only from the menu; `evaluate` gives each signal's AUC with an interval, also for page similarity, and sets a similarity threshold only when it helps; the Jev version is part of the answer cache key.

## 0.2.0 - 2026-10-10
- Page embeddings with `qwen/qwen3-embedding-8b` through OpenRouter (768 dimensions, cached) and a `similarity` score on every link, with an optional `similarity_min` threshold.
- Graph view in the report: topic map, links today and new links, click-to-focus with similarity rings, closest unlinked pages, similarity histograms. Works offline (force-graph, MIT, inlined).
- Jev on TypeSafe's own API with `TYPESAFE_API_KEY` in `.env`; when it is empty, Jev goes through OpenRouter as before.
- New `embed` command and `run --no-embeddings`; `--dry-run` also counts the pages to embed.
- Pages view: links out today and a shortcut to the graph.
- **Breaking:** `recommendations.csv` and `links.csv` have a new `similarity` column after `score`.

## 0.1.0 - 2026-09-29
- First public version: sitemap crawl, exact / partial phrase matching (Polish, English), one Jev call per pair, keyword mode, page filters, interactive report, quality tools.
