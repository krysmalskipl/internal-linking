# Guide

[← README](../README.md)

[Install](#install) · [Keys and models](#keys-and-models) · [Commands](#commands) · [Results](#results) · [Insert and verify](#insert-and-verify) · [Panel](#panel) · [Keyword mode](#keyword-mode) · [Thresholds](#thresholds-and-quality-checks) · [Limitations](#limitations-in-detail)

## Install

The [README](../README.md#start) starts the tool with `uvx`, without installing it. To keep it as a command:

```bash
uv tool install git+https://github.com/krysmalskipl/internal-linking
```

`uv tool upgrade internal-linking` updates it; for `uvx`, add `--refresh`. Without uv you need Python 3.10 or newer:

```bash
python3 -m venv .venv && .venv/bin/pip install "git+https://github.com/krysmalskipl/internal-linking"
echo "OPENROUTER_API_KEY=sk-or-..." > .env   # your key, in the folder you run the tool from
.venv/bin/internal-linking ui                # the panel opens in the browser
```

To change the code, clone it instead:

```bash
git clone https://github.com/krysmalskipl/internal-linking && cd internal-linking
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
cp .env.example .env   # put your API keys in .env
```

On Windows (PowerShell):

```powershell
py -m venv .venv; .venv\Scripts\pip install "git+https://github.com/krysmalskipl/internal-linking"
Set-Content .env "OPENROUTER_API_KEY=sk-or-..."
.venv\Scripts\internal-linking ui
```

(`.venv\Scripts\Activate.ps1` may need `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once; calling `.venv\Scripts\internal-linking` directly does not.)

Open a report with `open data/example.com/report.html` (macOS), `xdg-open data/example.com/report.html` (Linux) or `start data\example.com\report.html` (Windows) - or from the panel.

## Keys and models

Keys in `.env`: `OPENROUTER_API_KEY` covers embeddings and any decision model routed through OpenRouter's Decisions API v1 (`typesafe/jev-1.13` by default; switch with `DECISION_MODEL=google/gemini-decision-2` or `DECISION_MODEL=typesafe/jev-1.16`). With `TYPESAFE_API_KEY` (from [console.typesafe.ai](https://console.typesafe.ai)), Jev is called on TypeSafe's own API (`jev-1.13.0` by default). With `GEMINI_API_KEY` (from [aistudio.google.com/apikey](https://aistudio.google.com/apikey)), Gemini Decision 2 can call Google's direct endpoint (`generativelanguage.googleapis.com/v1beta/decisions`) when `DECISION_MODEL=google/gemini-decision-2` or `DECISION_PROVIDER=google` is set. OpenRouter is still used for embeddings and fan-out sub-queries. Set `DECISION_PROVIDER` (`openrouter` | `google` | `typesafe`) if you want to override auto-detection.

> **Recommended for production audits:** set `DECISION_PROVIDER=openrouter` with `DECISION_MODEL=google/gemini-decision-2`. In a live 947-pair audit on `krysmalski.pl` (2026-12-21), OpenRouter finished in **18 s** (`$0.13`) vs **22 min 33 s** on Google AI Studio's free tier (75× faster, `99.5%` decision agreement at `0.90`, plus exact USD cost reporting). Direct Google AI Studio works well for small `$0` tests.

## Commands

```bash
internal-linking ui                                      # the panel in the browser (see Panel)
internal-linking run --domain example.com
internal-linking run --domain a.com --domain b.com       # several domains
internal-linking run --domains-file domains.txt          # one domain per line
internal-linking run --domain example.com --dry-run      # count pairs and estimate cost, no decision calls (pages are still downloaded)
internal-linking run --domain example.com --no-crawl     # reuse downloaded pages
internal-linking run --domain example.com --incremental  # reuse unchanged pages via sitemap lastmod and ETag / Last-Modified
internal-linking run --domain example.com --follow-links # crawl internal links from homepage (auto-fallback if no sitemap)
internal-linking run --domain example.com --render-js auto # render JS/SPA shells with Playwright (or --render-js always)
internal-linking run --domain example.com --resume       # continue an interrupted crawl from pages.partial.jsonl
internal-linking run --domain example.com --max-pages 500  # stop crawling after N usable pages
internal-linking run --domain example.com --max-links 5  # new links per page (default 3)
internal-linking run --domain shop.com --targets '/category/|/blog/'   # large shop: link only to categories and posts
internal-linking run --domain shop.com --sources '^/blog/'              # only blog posts get new links (to any page)
internal-linking run --domain example.com --sources-file urls.txt        # only these pages get new links (URLs or paths, one per line)
internal-linking run --domain example.com --sources '^/blog/' --keywords services.csv   # blog → service pages on your phrases
internal-linking run --domain example.com --keywords keywords.csv   # keyword mode, see below
internal-linking run --domain example.com --no-embeddings   # skip page embeddings (no similarity, no topic map)
internal-linking run --domain example.com --fanout --dry-run   # query fan-out: what it would cost (see fanout.md)
internal-linking run --domain example.com --fanout --gsc gsc.csv   # fan-out with your Search Console queries
internal-linking run --domain example.com --semantic        # also links from paragraphs close in meaning
internal-linking embed --domain example.com              # embed the saved pages and rebuild the report - no crawl, no decision calls
internal-linking report --domain example.com             # rebuild report.html from saved results - no crawl, no API calls
internal-linking verify --domain example.com             # are the links inserted? (see Insert and verify)
internal-linking questions --lang en                     # print the questions sent to the decision model (en / pl)
```

(Installed in a virtualenv that is not activated: `.venv/bin/internal-linking`. Without installing: `uvx --from git+https://github.com/krysmalskipl/internal-linking internal-linking ...`.)

## Results

Results land in `data/<domain>/` (change with `--data-dir`):
- `report.html` - an interactive, self-contained report: every link as *where* (the paragraph with the highlighted phrase), *what* (the link text) and *where to* (the target), with copy buttons for the text, the URL and ready HTML; sliders in % for every decision score, page similarity, links per page, links to one page, match type and search change the selection live; views: *Linking to* (the new links each page will get), *Linked from* (where each target's new links come from, with its links today - orphans - no internal link at all - and pages with no or few links in content flagged), *Pages* (every page with links in and out today, new links in and out, sortable by the weakest linked), *Graph* (the whole site as an interactive graph, see [embeddings](embeddings.md)), *Verification* (which links are inserted), *Keywords* and *Rejected* (with reasons); collapsible groups; light / dark switch; CSV export of the current selection
- `links.csv` - links to insert
- `links-for-agent.md` - the same links with instructions for a coding agent (see [Insert and verify](#insert-and-verify))
- `run.json` - when the run was made and what it cost
- `recommendations.csv` - every judged suggestion with its decision, reason and page similarity (`position` is where the phrase stands: block, first character, end)
- `embeddings.db` - binary SQLite cache of page vectors (automatically migrates any older `embeddings.jsonl`)
- `broken_links.csv` - links in the content to pages that no longer load, with the page each was meant for (also in the report and `links-for-agent.md`)
- with `--fanout`: `fanout.csv` (every sub-query of every hub, who answers it and what became of the link) and `fanout_gaps.csv` (the questions nobody on the site answers); `fanout.jsonl` and `passages.db` are caches

Decision answers (`jev_pairs.jsonl`) and page embeddings (`embeddings.db`) are cached, so re-runs only pay for new or changed pairs and pages. Rough numbers: a 50-page site takes about a minute and about $0.01; downloading is the slow part on large sites (about 0.5 s per page), the phrase search takes seconds thanks to a word index. `--sources` / `--targets` (regexes on the URL path) and `--sources-file` / `--targets-file` (lists of URLs or paths) choose which pages get links and which pages links may point to - the whole site is still crawled, so e.g. blog posts can link to service pages. On a shop with thousands of products they also keep the number of decision calls - and the cost - under control; check it first with `--dry-run`.

## Insert and verify

1. **Insert** - by hand from the report, or give `links-for-agent.md` (or the report's *For AI agent (.md)* download of your current selection) to a coding agent in the site's repository: *"Insert the links from links-for-agent.md"*. It finds each passage in the source - Markdown/MDX, `.astro`, HTML, JSX - links the exact phrase in the file's own syntax and reports what it inserted or skipped.
2. **Verify** - `internal-linking verify --domain example.com --base-url http://localhost:4321` on a local preview, or without `--base-url` after deploying. For every link: inserted as proposed, another link text, another passage, only in the menu, missing, or a target that does not load. Results go to `verify.csv` and the report's *Verification* tab; the exit code is 1 when anything is off, so it can run in CI. It checks `links-for-agent.md` from the last run; for a file downloaded from the report, add `--links latest` (the newest one in `~/Downloads`) or `--links <path>`.
3. **Broken links** - `run` also checks the links already in your content that point to pages of the site outside the crawl. A 404, 410 or a "not found" page served with 200 is listed with the page it was most likely meant for (the link text and the old slug usually still name it): repair the address rather than adding a second link - the agent file lists these repairs too, and the tool does not propose a new link for the same pair.
4. **Repeat** - the next `run` re-crawls the site, checks the previous list the same way and proposes only what is still missing.

## Panel

```bash
internal-linking ui                 # http://127.0.0.1:8770, opens in the browser
internal-linking ui --port 8800 --no-browser
```

Everything from the command line, by clicking: add a domain, start a run with its options, watch the output live and open the report; verify the links on a local preview or the live site and filter the results; draw a labelling sample, label it and evaluate the thresholds; download any file from `data/<domain>/` and read past runs. *Settings* saves the API keys to `.env` and the thresholds to `config.json` in the folder the panel was started from. The panel runs the same commands as the terminal, one at a time per domain, and keeps their output in `data/<domain>/logs/`.

It listens only on 127.0.0.1, accepts actions only from its own page, never sends a saved key back to the browser (only its last characters) and serves files only from `data/`. Stop it with Ctrl+C.

## Keyword mode

By default the tool works out targets on its own: every page's title, H1 and slug are its keywords. With `--keywords` it links **only the phrases you list** - a keyword → URL map like the ones used in SEO audits:

```csv
keyword,target_url,match
bathroom renovation,https://example.com/bathroom-renovation/,exact
kitchen renovation,,partial
```

- `target_url` is optional - without it the target is the page whose title, H1 or slug matches the keyword best (marked "auto" in the report)
- `match`: `exact` (the whole keyword, inflection-aware) or `partial` (at least 2 of its words; default); one-word keywords are allowed here
- a plain text file with one keyword per line works too
- the same safety rules and the decision model check apply; each keyword is linked at most once per page, with no site-wide limit
- `keywords_summary.csv` and the table at the top of the report show, per keyword, where it was found, how many links it got and why the rest were rejected

## Thresholds and quality checks

The defaults (`src/internal_linking/config.json`) were set on hand-labelled samples and depend on the decision model, because models score the same pair differently:

| | `score_min` | `context_min` | the rest |
|---|---|---|---|
| Jev | 0.90 | 0.50 | `anchor_min` 0.50, `cannibalisation_max` 0.70 |
| Gemini Decision 2 | 0.75 | 0.70 | the same |

`run` prints the ones it uses. A `config.json` in the working directory, or `--config`, overrides them for every model. To check or retune them on your own sites:

```bash
internal-linking sample --domain example.com      # random sample of suggestions
internal-linking label --domain example.com       # label Yes / No in the browser (localhost:8765)
internal-linking evaluate --domain example.com --write-config   # signal AUC and new thresholds → ./config.json
```

`evaluate` prints each signal's AUC with a 90% interval - also for page similarity - and the precision per match type; aim for 50+ labels, a wide interval means more are needed. The search never goes below the model's default `score_min`; `--score-floor` changes that. A similarity threshold is only set when it accepts more good links at the target precision.

## Limitations in detail

- **Only text that is already there.** By default a link needs a phrase naming the target. `--fanout` and `--semantic` also find paragraphs that are about a page without naming it - but the link text is still a phrase from that paragraph; nothing is written for you. A page nobody writes about gets no links - the fan-out gaps say what to write.
- **Sitemap or link crawl.** By default the tool reads the sitemap (from robots.txt, `/sitemap.xml`, `/sitemap_index.xml`, `/wp-sitemap.xml`, or `--sitemap`); if no sitemap is found (or with `--follow-links`), it falls back to crawling internal links from the homepage up to `--max-depth` (default 5) and `--max-pages` (default 500). Sites are fetched over https. Use `--incremental` to skip unchanged pages via sitemap `<lastmod>` and HTTP `ETag` / `Last-Modified` (`304 Not Modified`).
- **JavaScript-rendered pages (optional).** By default only the HTML the server sends is read. For client-rendered SPAs (React, Vue, Angular), install Playwright (`pip install "internal-linking[js]" && playwright install chromium`) and pass `--render-js auto` (renders only JS shells) or `--render-js` / `--render-js always` (renders every page) to `crawl`, `run`, or `verify`.
- **No default page limit.** Limit the crawl with `--max-pages` or restrict the analysis on a large site with `--sources` / `--targets` and check the cost with `--dry-run` first. An interrupted crawl saves its progress to `pages.partial.jsonl` and can be continued with `--resume`.
- **Measured on two Polish sites.** The numbers in the README come from an SEO blog, judged on one day (2026-12-21). With Jev's answers from October the same blog gave 19 good links of 21, and a 24-page beauty clinic 9 of 10: the model's answers move a little, and a few links near a threshold change sides. On a new kind of site, or on English pages, label a sample first.

## Notes

- The API client is `jev/client.py`: OpenRouter's Decisions API v1 (`https://openrouter.ai/api/v1/decisions`, default `typesafe/jev-1.13`) by default, TypeSafe's `/v1/systemone` (`jev-1.13.0`) when `TYPESAFE_API_KEY` is set (`TYPESAFE_MODEL` / `TYPESAFE_API_URL`), or Google AI Studio (`generativelanguage.googleapis.com/v1beta/decisions`, `gemini-decision-2`) when `GEMINI_API_KEY` is set with `DECISION_MODEL=google/gemini-decision-2` or `DECISION_PROVIDER=google` (legacy `JEV_MODEL` / `JEV_API_URL` still work). Direct TypeSafe and Google APIs may not report a cost per call - the report then says "billed by TypeSafe" or "free tier / billed by Google". Keep a pinned model version rather than a moving alias: answers are cached per canonical version and thresholds depend on the model's calibration.
- The crawler identifies itself as `internal-linking`, respects robots.txt and waits 0.5 s between requests by default (`--delay`). Only run it on sites you own or have permission to analyse.
- **When something goes wrong** the command prints `! what happened - what to do` and exits with code 1 (130 after Ctrl+C). Run it again with `--debug` for the full trace, and report anything unexpected at [GitHub issues](https://github.com/krysmalskipl/internal-linking/issues).
