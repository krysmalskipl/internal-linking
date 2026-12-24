# Query fan-out

[← README](../README.md)

![Fan-out tab: coverage per hub - the hub answers, a linked page answers, a page without a link answers, nobody answers](../examples/fanout.png)

Phrase matching only links a page where its name appears in the text, so the pages that need links most - the ones nobody mentions - get none. Fan-out starts from questions instead:

1. **Hubs** - the content pages that are best linked today (not listings or archives, at least `min_words`), up to `--fanout-max` (100); or your choice: `--fanout-pages '^/blog/'` (a regex on the path) or `--fanout-pages-file hubs.txt` (URLs or paths).
2. **Sub-queries** - for each hub, the real queries of that page from a Search Console export (`--gsc`, top 30 by impressions; optional) and 10-15 sub-queries from a model - the searches a person interested in the topic also makes: related subtopics, comparisons, costs, how-to steps, who it is for, local intent. Search Console queries come first; a generated one that means the same is merged into it.
3. **Who answers** - every paragraph of the site gets an embedding (Qwen3 Embedding 8B, like the pages; the sub-queries are embedded as search queries). For each sub-query: *the hub answers it*, *a page the hub links to answers it*, *a page the hub does not link to answers it* → a link from the hub's paragraph closest to the question, or *nobody answers it* → a content gap.
4. **Links** - The decision model picks the link text among the phrases of 2-6 words in that paragraph (or none, when no phrase announces the target), then judges the pair like any other: same thresholds, one link per phrase, the per-page and per-target limits. They show as match type `fanout`, with the sub-query and the paragraph similarity.

**Gaps are ideas, not a page list.** A question nobody on the site answers may deserve a section in the hub, a new article, or nothing. Writing a page for every variant of a query is what Google's guidelines warn against; the gaps are there to decide which questions your readers actually need answered.

`--semantic` does the same without sub-queries: each page's name is matched to the paragraphs of other pages, so a page can get a link from text that is about it without naming it.

**Search Console data** - a CSV with a page and a query column; clicks and impressions are used when present. Column names in English or Polish (`Page`/`URL`/`Strona`, `Query`/`Zapytanie`, `Clicks`/`Kliknięcia`, `Impressions`/`Wyświetlenia`), comma or semicolon separated. The export from the Search Console interface does **not** pair pages with queries (the *Queries* and *Pages* tabs are separate tables), so get it from:
- [Search Analytics for Sheets](https://searchanalyticsforsheets.com/) - group by *Page* and *Query*, then *File → Download → CSV*,
- the Search Console **bulk export to BigQuery** - the `searchdata_url_impression` table (`url`, `query`, `clicks`, `impressions`; daily rows are summed),
- the Search Console API (`searchanalytics.query` with dimensions `page` and `query`).

Without `--gsc` everything works on the generated sub-queries alone.

**Cost** - one model call per hub (about $0.0003 with DeepSeek V4 Pro, $0.002 with Gemini 3.8 Flash; `FANOUT_MODEL` in `.env` picks any OpenRouter chat model with JSON output - the call goes to the cheapest provider that supports it, with reasoning off or at its minimum), the paragraph embeddings (about $0.002 per 1,000 paragraphs) and two decision calls per link found (at most 6 per hub). A 60-page blog with every content page as a hub is a few cents. Everything is cached - in `fanout.jsonl`, `passages.jsonl` and `jev_anchors.jsonl` - so a second run pays only for what changed; `--dry-run` shows the count first.

**Measured separately.** Fan-out and semantic links are new: they must also reach `meaning_score_min` (0.93) - a stricter decision score than phrase-matched links, set on 29 hand-labelled pairs. `sample --anchor-type fanout` draws only them for labelling and `evaluate` reports their precision and the AUC of the paragraph similarity on their own, outside the threshold search. The thresholds that decide whether a paragraph answers a question (`fanout_answer_min`), when a generated query is a Search Console one (`fanout_merge_min`) and how close a paragraph must be for a semantic link (`semantic_min`) are in `config.json`.
