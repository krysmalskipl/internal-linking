# internal-linking

Finds internal links worth adding to a website. It looks for phrases that **already exist** in your content and name another page, asks a decision model whether each link makes sense, and gives you a report with links ready to insert: the paragraph, the phrase and the target.

![Interactive report: filters in % on the left, each link shown as where (the paragraph with the highlighted phrase), what (the link text) and where to (the target page)](examples/report.png)

## Start

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) and an [OpenRouter key](https://openrouter.ai/settings/keys) with a few dollars of credit. In the folder where the results should land:

```bash
uvx --from git+https://github.com/krysmalskipl/internal-linking internal-linking ui
```

The panel opens in the browser. Paste the key in *Settings*, add your domain and start a run. A 50-page site takes about a minute and costs about a cent.

Prefer the terminal? Put `OPENROUTER_API_KEY=sk-or-...` in a file named `.env` and run:

```bash
uvx --from git+https://github.com/krysmalskipl/internal-linking internal-linking run --domain example.com
```

Other ways to install (a permanent command, pip, Windows): [guide](docs/guide.md#install).

## What you get

Everything lands in `data/<domain>/`:

- `report.html` - every link with its paragraph, link text and target, sliders for the thresholds, and a graph of the whole site
- `links.csv` - the same links as a table
- `links-for-agent.md` - the same links with instructions for a coding agent (Claude Code, Cursor...) that inserts them in the site's repository
- `broken_links.csv` - links in your content that lead nowhere, with the page each was meant for

Example: [a report of a real run](examples/report-krysmalski.pl.html) - download it and open it in a browser (made with 0.1.0, so without the graph).

## How good are the links

Measured on one Polish SEO blog, 224 suggestions labelled by hand, 41 of them good:

| Decision model | Good among the rated picks | Good links it finds |
|---|---|---|
| Jev 1.13 (default) | 18 of 22 (82%) | 18 of 41 (44%) |
| Gemini Decision 2 | 20 of 23 (87%) | 20 of 41 (49%) |

Each model also picks 3 links with a phrase that nobody has rated yet; they are not counted.

So **read the links before you insert them** - one or two in ten are wrong - and expect the tool to miss about half of the good ones: it prefers a few safe links to many doubtful ones. English pages and online stores were not measured.

Gemini Decision 2 picks better and costs under twice as much ($0.14 instead of $0.08 per 1,000 suggestions). To use it, set `DECISION_MODEL=google/gemini-decision-2` in *Settings* or `.env`; its thresholds are set for you. More: [models and benchmark](docs/models.md).

## Useful commands

`internal-linking` stands for the `uvx` command above, or for the installed one.

```bash
internal-linking run --domain example.com --dry-run      # count the suggestions and the cost first
internal-linking run --domain example.com --no-crawl     # use the pages already downloaded
internal-linking run --domain example.com --sources '^/blog/'          # only blog posts get new links
internal-linking run --domain example.com --keywords keywords.csv      # only your own phrases
internal-linking run --domain example.com --fanout       # also questions your pages should answer
internal-linking verify --domain example.com             # are the links on the site?
```

Repeated runs pay only for what changed. All commands and options: [guide](docs/guide.md#commands).

## Limitations

- **Polish and English only.** The language is detected per page; other pages are skipped.
- **A sitemap is required**, and only the HTML the server sends is read - text added by JavaScript is not seen.
- **Only text that is already there.** A page nobody mentions gets no links; [`--fanout`](docs/fanout.md) finds some of them and lists what is missing on the site.
- **Downloading is slow on purpose** - 0.5 s between pages. On your own site, `--delay 0.1` is faster.
- Only run it on sites you own or may analyse. It respects robots.txt.

## More

- [Guide](docs/guide.md) - installing, keys, commands, results, inserting and verifying, keyword mode, thresholds
- [Query fan-out](docs/fanout.md) - links and content gaps found from questions
- [How it works](docs/how-it-works.md) - the steps, the rules, the code
- [Models and benchmark](docs/models.md) · [Embeddings](docs/embeddings.md) · [Changelog](CHANGELOG.md)

When something goes wrong, the command says what happened and what to do; add `--debug` for the details and report it in [issues](https://github.com/krysmalskipl/internal-linking/issues).

## License

MIT
