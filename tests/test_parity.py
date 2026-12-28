"""The report picks links in the browser with its own copy of the rules (evaluate() in report.py).
Opened with the run's thresholds it must show exactly the links of links.csv - so the report's own
code runs here in node, on random rows, next to pipeline.select()."""
import json
import random
import re
import shutil
import subprocess

import pytest

from internal_linking import pipeline, report
from internal_linking.config import default_config
from internal_linking.fanout import inbound_counts

from conftest import page

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")

PAGES = [f"https://example.pl/{name}/" for name in "abcdefghijkl"]
CONFIGS = [
    {}, {"score_min": 0.57, "context_min": 0.57, "anchor_min": 0.29},   # 0.57 * 100 = 56.99999999999999
    {"score_min": 0.895}, {"score_min": 0.7, "cannibalisation_max": 0.55, "value_min": 0.35},
    {"score_min": 0.6, "similarity_min": 0.415, "meaning_score_min": 0.815}, {"score_min": 0.6, "orphan_boost": 0.05, "max_links_per_page": 1},
    {"score_min": 0.6, "max_links_per_page": 1}, {"score_min": 0.6, "max_links_per_target": 2, "max_links_per_page": 9},
    {"score_min": 0.6, "max_links_per_target": 0, "max_links_per_page": 9}]


def site() -> list[dict]:
    """Pages with 0, 1, 2, 3... links to them, for the orphan boost."""
    return [page(u, f"Strona {n}", f"Treść strony numer {n}.",
                 content_links=[f"example.pl/{name}/" for name in "abcdefghijkl"[:max(0, 8 - n)] if f"/{name}/" not in u])
            for n, u in enumerate(PAGES)]


def random_rows(rng: random.Random) -> list[dict]:
    """Few distinct values, so many rows tie and every tie-breaker decides somewhere."""
    rows = []
    for s in PAGES:
        for t in PAGES:
            if s == t or rng.random() < 0.2:
                continue
            start = rng.randrange(0, 60, 5)
            rows.append({
                "source_url": s, "target_url": t, "anchor": rng.choice(["opony", "Opony zimowe", "geometria kół", f"fraza {t[-2]}"]),
                "anchor_type": rng.choice(["exact", "partial", "fanout"]), "score": rng.choice([0.57, 0.7, 0.815, 0.895, 0.9, 0.95]),
                "jev_context": rng.choice([0.5, 0.57, 0.8, 0.8]), "jev_anchor": rng.choice([0.29, 0.5, 0.8, 0.8]),
                "jev_value": rng.choice([0.35, 0.75]), "jev_cannibalisation": rng.choice([0.1, 0.1, 0.55, 0.7]),
                "jev_verdict": rng.choice(["ok", "ok", "too_generic"]), "similarity": rng.choice([None, 0.415, 0.6]),
                "position": rng.choice(["", f"{rng.randrange(2)}:{start}:{start + 12}"])})
    rng.shuffle(rows)
    return rows


def data_of(html: str) -> str:
    return re.search(r'<script[^>]* id="data">(.*?)</script>', html, re.S).group(1)


def in_browser(html: str) -> list[list[str]]:
    """The links the report opens with: its data and its own selection code, run by node."""
    script, data = html[html.rindex("<script>"):], data_of(html)
    rules = script[script.index("// the same rules, order and limits"):script.index("function bar(")]
    program = (f"const D = {data};\nconst rows = D.rows, NO_LIMIT = D.no_limit;\n"
               'const S = { ...D.defaults, type:"all", lang:"all", kw:"all", q:"" };\n'
               f"{rules}\nconsole.log(JSON.stringify(evaluate().map(r => [r.s, r.t])));")
    run = subprocess.run(["node", "-"], input=program, capture_output=True, text=True, encoding="utf-8")
    assert run.returncode == 0, run.stderr
    return sorted(json.loads(run.stdout))


@pytest.mark.parametrize("change", CONFIGS, ids=lambda c: ", ".join(f"{k} {v}" for k, v in c.items()) or "defaults")
def test_the_report_opens_with_the_links_of_links_csv(tmp_path, change):
    cfg = {**default_config(), **change}
    pages = site()
    for seed in range(6):
        rows = random_rows(random.Random(seed))
        pipeline.select(rows, cfg, cfg["max_links_per_page"], inbound=inbound_counts(pages))
        accepted = sorted([r["source_url"], r["target_url"]] for r in rows if r["decision"] == "accept")
        random.Random(seed + 100).shuffle(rows)  # the order of rows in the file decides nothing
        report.write_report(tmp_path / "report.html", "example.pl", rows, cfg, cfg["max_links_per_page"], pages=pages)
        assert accepted and in_browser((tmp_path / "report.html").read_text(encoding="utf-8")) == accepted, f"seed {seed}"


def test_filters_saved_under_other_thresholds_do_not_come_back(tmp_path):
    """A report of a run with new thresholds must not open with the sliders of the old one."""
    report.write_report(tmp_path / "report.html", "example.pl", [], default_config("gemini-decision-2"), 3, pages=site())
    html = (tmp_path / "report.html").read_text(encoding="utf-8")
    script = html[html.rindex("<script>"):]
    start = script[script.index("let S = {"):script.index('if (!["out", "in"')]
    defaults = json.dumps(json.loads(data_of(html))["defaults"])

    def opened_with(saved: dict) -> dict:
        program = (f"const D = {{defaults: {defaults}}}, KEY = 'k';\n"
                   f"const localStorage = {{getItem: () => {json.dumps(json.dumps(saved))}}};\n{start}\nconsole.log(JSON.stringify(S));")
        run = subprocess.run(["node", "-"], input=program, capture_output=True, text=True, encoding="utf-8")
        assert run.returncode == 0, run.stderr
        return json.loads(run.stdout)

    old = opened_with({"score": 90, "ctx": 50, "view": "graph"})             # saved by 0.7.0 or under other thresholds
    assert (old["score"], old["ctx"], old["view"]) == (75, 70, "graph")
    same = opened_with({"score": 82, "ctx": 70, "view": "in", "base": old["base"]})  # set by hand in this very report
    assert (same["score"], same["view"]) == (82, "in")


def test_report_preserves_refused_reason_safe_href_and_valid_js(tmp_path):
    rows = [
        {
            "source_url": "https://example.pl/a/",
            "source_title": "A",
            "target_url": "https://example.pl/b/",
            "target_title": "B",
            "anchor": 'foo "bar" <baz>',
            "anchor_type": "exact",
            "placement": "paragraph",
            "context": 'Tekst foo "bar" <baz>',
            "decision_reason": "refused",
        }
    ]
    pages = [page("https://example.pl/a/", "A", "Tekst"), page("https://example.pl/b/", "B", "Tekst")]
    out = tmp_path / "report.html"
    report.write_report(out, "example.pl", rows, default_config(), 3, pages=pages)
    html_text = out.read_text(encoding="utf-8")

    data = data_of(html_text)
    script = html_text[html_text.rindex("<script>") + len("<script>"): html_text.rindex("</script>")]

    chk = subprocess.run(["node", "--check"], input=script, capture_output=True, text=True, encoding="utf-8")
    assert chk.returncode == 0, chk.stderr

    rules = script[script.index("// the same rules, order and limits"):script.index("function bar(")]
    esc_block = script[script.index("const esc ="):script.index("const path =")]
    html_fn = re.search(r"const html = r => .*?;", script).group(0)
    program = (
        f"const D = {data};\nconst rows = D.rows, NO_LIMIT = D.no_limit;\n"
        'const S = { ...D.defaults, type:"all", lang:"all", kw:"all", q:"" };\n'
        f"{esc_block}\n{rules}\n{html_fn}\n"
        "evaluate();\n"
        "console.log(JSON.stringify({\n"
        "  why: rows[0]._why,\n"
        "  badHref: safeHref('javascript:alert(1)'),\n"
        "  goodHref: safeHref('https://example.pl/a/'),\n"
        "  copiedHtml: html(rows[0]),\n"
        "}));"
    )
    run = subprocess.run(["node", "-"], input=program, capture_output=True, text=True, encoding="utf-8")
    assert run.returncode == 0, run.stderr
    res = json.loads(run.stdout)
    assert res["why"] == "refused"
    assert res["badHref"] == "#"
    assert res["goodHref"] == "https://example.pl/a/"
    assert "&lt;baz&gt;" in res["copiedHtml"] and "&quot;bar&quot;" in res["copiedHtml"]
