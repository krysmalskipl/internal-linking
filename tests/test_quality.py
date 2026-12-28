import json
import types

import numpy as np

from internal_linking.common import read_csv, set_data_root, write_csv
from internal_linking.quality import evaluate, sample

FIELDS = ["decision", "source_url", "source_title", "target_url", "target_title", "anchor", "anchor_type",
          "placement", "context", "in_menu", "score", "similarity", "jev_context", "jev_anchor", "jev_value",
          "jev_cannibalisation", "jev_verdict"]


def rec(i: int, good: bool, similarity: float | str, kind: str = "exact") -> dict:
    return {"decision": "accept", "source_url": f"https://example.pl/s{i}/", "source_title": f"S{i}",
            "target_url": f"https://example.pl/t{i}/", "target_title": f"T{i}", "anchor": f"fraza {i}",
            "anchor_type": kind, "placement": "paragraph", "context": f"Akapit numer {i} z frazą fraza {i}.",
            "in_menu": 0, "score": 0.96, "similarity": similarity, "jev_context": 0.9, "jev_anchor": 0.9,
            "jev_value": 0.75, "jev_cannibalisation": 0.1, "jev_verdict": "ok", "_good": good}


def setup(tmp_path, rows: list[dict], labelled: bool = True):
    set_data_root(tmp_path / "data")
    ddir = tmp_path / "data" / "example.pl"
    ddir.mkdir(parents=True, exist_ok=True)
    write_csv(ddir / "recommendations.csv", rows, FIELDS)
    if labelled:
        write_csv(ddir / "sample_to_label.csv", [{**r, "ok": int(r["_good"])} for r in rows],
                  ["ok", "source_url", "target_url"])
    return ddir


def test_sample_keeps_the_judged_passage_and_fills_it_in_for_old_samples(tmp_path):
    rows = [rec(i, True, 0.5, "exact" if i % 2 else "partial") for i in range(20)]
    ddir = setup(tmp_path, rows, labelled=False)
    # a sample drawn by 0.2.0: Polish column names, no passage
    write_csv(ddir / "sample_to_label.csv", [{"ok": "1", "kontekst": "", "source_url": rows[0]["source_url"],
                                             "target_url": rows[0]["target_url"]}], ["ok", "kontekst", "source_url", "target_url"])
    sample.sample("example.pl", n=6)
    out = read_csv(ddir / "sample_to_label.csv")
    assert len(out) == 7 and out[0]["ok"] == "1"
    assert all(r["context"].startswith("Akapit numer") and r["placement"] == "paragraph" for r in out)
    assert {r["anchor_type"] for r in out[1:]} == {"exact", "partial"}  # both match types drawn


def run_evaluate(tmp_path, rows) -> tuple[str, dict]:
    setup(tmp_path, rows)
    return evaluate_with(tmp_path)


def evaluate_with(tmp_path) -> dict:
    cfg_path = tmp_path / "cfg.json"
    evaluate.evaluate(types.SimpleNamespace(domain=["example.pl"], config=str(cfg_path), target_precision=0.9,
                                            score_floor=0.9, write_config=True))
    return json.loads(cfg_path.read_text(encoding="utf-8"))


def test_similarity_threshold_is_set_when_it_separates_good_links(tmp_path, capsys):
    rng = np.random.default_rng(1)
    rows = [rec(i, True, round(float(rng.uniform(0.6, 0.9)), 3)) for i in range(30)]
    rows += [rec(30 + i, False, round(float(rng.uniform(0.2, 0.45)), 3)) for i in range(10)]
    cfg = run_evaluate(tmp_path, rows)
    out = capsys.readouterr().out
    line = next(ln for ln in out.splitlines() if ln.startswith("similarity"))
    assert "1.00" in line and line.split()[-1] == "40"  # AUC with an interval, on 40 pairs
    assert 0.3 < cfg["similarity_min"] < 0.65  # bad links (≤ 0.45) cut, good ones (≥ 0.6) kept


def test_no_similarity_threshold_when_it_does_not_help(tmp_path, capsys):
    rng = np.random.default_rng(2)
    rows = [rec(i, i % 5 != 0, round(float(rng.uniform(0.3, 0.9)), 3)) for i in range(40)]
    rows += [rec(40 + i, True, "") for i in range(5)]  # pairs without embeddings are fine too
    cfg = run_evaluate(tmp_path, rows)
    assert cfg["similarity_min"] == 0.0
    assert "similarity" in capsys.readouterr().out


def test_fanout_pairs_are_measured_on_their_own_and_stay_out_of_the_thresholds(tmp_path, capsys):
    rng = np.random.default_rng(3)
    rows = [rec(i, i % 5 != 0, round(float(rng.uniform(0.3, 0.9)), 3)) for i in range(40)]
    # fan-out pairs: good ones close to their sub-query, bad ones far - and all weak on page similarity
    fan = [{**rec(100 + i, i < 8, 0.1, "fanout"), "passage_similarity": 0.8 if i < 8 else 0.4} for i in range(12)]
    ddir = setup(tmp_path, rows + fan)
    write_csv(ddir / "recommendations.csv", rows + fan, FIELDS + ["passage_similarity", "subquery"])
    cfg = evaluate_with(tmp_path)
    out = capsys.readouterr().out
    assert "fan-out and semantic pairs (not part of the threshold search): 12 labelled, 8 good" in out
    assert "fanout   precision of the current thresholds: 8/12 good (67%)" in out
    line = next(ln for ln in out.splitlines() if ln.startswith("passage_similarity"))
    assert line.split()[1] == "1.00"
    # the thresholds come from the phrase-matched pairs alone
    assert cfg == run_evaluate(tmp_path / "phrases-only", rows)


def test_sample_draws_one_match_type(tmp_path, capsys):
    rows = [rec(i, True, 0.5, "exact") for i in range(10)] + [rec(10 + i, True, 0.5, "fanout") for i in range(10)]
    ddir = setup(tmp_path, rows, labelled=False)
    sample.sample("example.pl", n=6, anchor_type="fanout")
    assert {r["anchor_type"] for r in read_csv(ddir / "sample_to_label.csv")} == {"fanout"}


def test_label_server_ui_and_security(tmp_path):
    import http.client
    import socket
    import threading
    from http.server import ThreadingHTTPServer
    from internal_linking.quality import label

    csv_path = tmp_path / "sample_to_label.csv"
    rows = [{"ok": "", "source_url": "https://ex.pl/a/", "target_url": "https://ex.pl/b/",
             "source_title": "A", "target_title": "B", "anchor": "foo", "anchor_type": "fanout",
             "subquery": "jak zrobić foo", "passage_similarity": "0.82", "snippet": "test <mark>foo</mark>"}]
    write_csv(csv_path, rows, list(rows[0].keys()))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    token = "lbl-token"
    httpd = ThreadingHTTPServer(("127.0.0.1", port), label.make_handler(csv_path, rows, list(rows[0].keys()), rows, port, token))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        def req(method, path, body=None, host=f"127.0.0.1:{port}", tok=token):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c.request(method, path, body=body, headers={"Host": host, "X-Token": tok, "Content-Type": "application/json"})
            r = c.getresponse()
            return r.status, r.read().decode("utf-8", "replace")

        st, html = req("GET", "/")
        assert st == 200 and "No (N)" in html and "Nie (N)" not in html
        assert 'fanout: "fan-out"' in html and 'safeHref(it.source_url)' in html and 'data-token="lbl-token"' in html
        assert req("GET", "/", host="evil.example:80")[0] == 403
        assert req("POST", "/label", json.dumps({"idx": 0, "ok": "1"}), tok="wrong")[0] == 403
        assert req("POST", "/label", json.dumps({"idx": 0, "ok": "1"}))[0] == 204
        assert read_csv(csv_path)[0]["ok"] == "1"
        assert req("POST", "/label", json.dumps({"idx": 99, "ok": "1"}))[0] == 400
    finally:
        httpd.shutdown()


def test_label_server_handles_concurrent_posts_without_corruption(tmp_path):
    import http.client
    import socket
    import threading
    from internal_linking.quality import label

    csv_path = tmp_path / "sample_to_label.csv"
    rows = [
        {"ok": "", "source_url": f"https://ex.pl/a{i}/", "target_url": f"https://ex.pl/b{i}/",
         "source_title": f"A{i}", "target_title": f"B{i}", "anchor": "foo", "snippet": "foo"}
        for i in range(12)
    ]
    fields = list(rows[0].keys())
    write_csv(csv_path, rows, fields)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    token = "conc-token"
    httpd = label.LocalHTTPServer(("127.0.0.1", port), label.make_handler(csv_path, rows, fields, rows, port, token))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    errors = []

    def send_label(idx: int):
        try:
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c.request(
                "POST", "/label",
                body=json.dumps({"idx": idx, "ok": "1" if idx % 2 == 0 else "0"}).encode(),
                headers={"Host": f"127.0.0.1:{port}", "X-Token": token, "Content-Type": "application/json"},
            )
            r = c.getresponse()
            r.read()
            assert r.status == 204
        except Exception as e:
            errors.append(e)

    try:
        threads = [threading.Thread(target=send_label, args=(i,)) for i in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors
        saved = read_csv(csv_path)
        assert [r["ok"] for r in saved] == ["1" if i % 2 == 0 else "0" for i in range(12)]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_the_score_floor_follows_the_model_behind_the_results(tmp_path):
    """Good links scored 0.76-0.85 and bad ones below 0.6: Gemini's thresholds may go down to 0.75,
    Jev's stay at 0.9."""
    rows = [{**rec(i, True, 0.7), "score": 0.95 if i < 3 else 0.76 + i / 500} for i in range(30)]
    rows += [{**rec(30 + i, False, 0.7), "score": 0.5} for i in range(10)]
    ddir = setup(tmp_path, rows)
    got = {}
    for model in ("gemini-decision-2", "jev-1.13"):
        (ddir / "run.json").write_text(json.dumps({"model": model}), encoding="utf-8")
        path = tmp_path / f"{model}.json"
        evaluate.evaluate(types.SimpleNamespace(domain=["example.pl"], config=str(path), target_precision=0.9,
                                                score_floor=None, write_config=True))
        got[model] = json.loads(path.read_text(encoding="utf-8"))["score_min"]
    assert got["gemini-decision-2"] == 0.75 and got["jev-1.13"] >= 0.9
