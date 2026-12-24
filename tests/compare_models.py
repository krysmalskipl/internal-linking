"""Compare decision models side-by-side on a labelled benchmark folder via OpenRouter Decisions API v1.

Runs two tracks per model using cached gzipped JSONL responses under <folder>/compare/:
  - Track A: phrase-matched pairs (same candidates as tests/bench.py, labelled in labels.csv)
  - Track B: fan-out and semantic candidates (meaning_candidates.jsonl.gz, anchor pick + pair judgement,
             labelled in labels_meaning.csv)

All OpenRouter calls go directly to https://openrouter.ai/api/v1/decisions with OPENROUTER_API_KEY so
GEMINI_API_KEY / TYPESAFE_API_KEY do not hijack routing.

    PYTHONPATH=src python tests/compare_models.py tests/benchmark/krysmalski.pl \\
        --models typesafe/jev-1.13 typesafe/jev-1.16 google/gemini-decision-2 \\
        [--offline] [--json benchmark_results.json]
"""
import argparse
import csv
import gzip
import itertools
import json
import re
import sys
import time
from contextlib import closing
from pathlib import Path

import numpy as np

from internal_linking import fanout, passages, pipeline
from internal_linking.common import norm_url, parallel
from internal_linking.config import load_config
from internal_linking.jev import client, pairs
from internal_linking.quality import evaluate

DEFAULT_MODELS = ["typesafe/jev-1.13", "typesafe/jev-1.16", "google/gemini-decision-2"]
SCORE_GRID = [0.50, 0.60, 0.70, 0.75, 0.80, 0.85, 0.90, 0.93, 0.95, 0.97]
CONTEXT_GRID = [0.3, 0.5, 0.6, 0.7, 0.8]
ANCHOR_GRID = [0.3, 0.5, 0.6, 0.7, 0.8]
SIGNALS = ["score", "jev_context", "jev_anchor", "jev_value", "jev_cannibalisation"]


def canonical_version(model_slug: str) -> str:
    m = model_slug.removeprefix("typesafe/").removeprefix("google/")
    return re.sub(r"(\.0)+$", "", m)


def cache_slug(model_slug: str) -> str:
    return model_slug.replace("/", "__").replace(":", "_")


def read_jsonl_any(path: Path) -> list[dict]:
    if path.exists():
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]
    gz = path.with_name(path.name + ".gz")
    if gz.exists():
        with gzip.open(gz, "rt", encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]
    return []


def write_jsonl_gz(path: Path, records: dict[str, dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".gz.tmp")
    with gzip.open(tmp, "wt", encoding="utf-8") as f:
        for rec in records.values():
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    tmp.replace(path)


def load_labels_a(folder: Path) -> dict[tuple[str, str, str], tuple[bool, str]]:
    with open(folder / "labels.csv", encoding="utf-8") as f:
        return {
            (r["source_url"], r["target_url"], r["anchor"]): (r["ok"] == "1", r.get("why", ""))
            for r in csv.DictReader(f)
        }


def load_labels_b(folder: Path) -> dict[tuple[str, str], dict]:
    with open(folder / "labels_meaning.csv", encoding="utf-8") as f:
        return {
            (r["source_url"], r["target_url"]): {
                "ok": r["ok"] == "1",
                "why": r.get("why", ""),
                "ref_anchor": r.get("anchor", ""),
                "anchor_type": r.get("anchor_type", ""),
            }
            for r in csv.DictReader(f)
        }


def call_openrouter(model_slug: str, state: dict, questions: dict, key: str) -> tuple[dict, float]:
    t0 = time.perf_counter()
    resp = client.post(
        client.API_URL_DEFAULT,
        {"model": model_slug, "state": state, "questions": questions},
        key=key,
        retries=4,
        timeout=90,
    )
    return resp, round((time.perf_counter() - t0) * 1000, 1)


def fetch_missing(
    model_slug: str,
    cache_path: Path,
    todo: dict[str, tuple[dict, dict, object]],
    validator,
    offline: bool,
    workers: int,
    label: str,
) -> tuple[dict[str, dict], dict[str, str]]:
    """Loads gzipped per-model cache, fetches missing entries via OpenRouter (unless --offline), returns (cache, errors)."""
    rows = read_jsonl_any(cache_path)
    cache = {r["key"]: r for r in rows}
    missing = {k: v for k, v in todo.items() if k not in cache}
    errors: dict[str, str] = {}
    if missing and not offline:
        api_key = client.api_key()
        print(f"  [{model_slug}] {label}: fetching {len(missing)} ({len(todo) - len(missing)} cached)...")
        with closing(parallel(lambda k: call_openrouter(model_slug, missing[k][0], missing[k][1], api_key),
                              list(missing), workers)) as results:
            for k, res, err in results:
                if err is not None:
                    if isinstance(err, client.JevError) and err.fatal:
                        write_jsonl_gz(cache_path, cache)
                        raise err
                    errors[k] = f"error: {str(err)[:160]}"
                    print(f"    ! {label} {k[:8]}: {errors[k]}")
                    continue
                resp, latency_ms = res
                if pairs.is_refusal(resp):
                    errors[k] = "refused"
                    cache[k] = {"key": k, "model": model_slug, "latency_ms": latency_ms, "refused": True, "response": resp}
                    continue
                if not validator(resp, missing[k][2]):
                    errors[k] = f"malformed: {json.dumps(resp, ensure_ascii=False)[:160]}"
                    print(f"    ! {label} {k[:8]}: {errors[k]}")
                    continue
                cache[k] = {"key": k, "model": model_slug, "latency_ms": latency_ms, "response": resp}
        write_jsonl_gz(cache_path, cache)
    elif missing and offline:
        for k in missing:
            errors[k] = "missing_offline"
    for k in todo:
        rec = cache.get(k)
        if rec and rec.get("refused"):
            errors[k] = "refused"
    return cache, errors


def usage_stats(records: list[dict], errors: dict[str, str]) -> dict:
    latencies = [float(r["latency_ms"]) for r in records if r.get("latency_ms") is not None]
    prompt_tokens, completion_tokens, total_cost, upstream_cost = [], [], 0.0, 0.0
    has_upstream = False
    resolved_models = set()
    for r in records:
        resp = r.get("response") or {}
        if resp.get("model"):
            resolved_models.add(resp["model"])
        u = resp.get("usage") or {}
        itok = u.get("input_tokens") if u.get("input_tokens") is not None else u.get("prompt_tokens")
        otok = u.get("output_tokens") if u.get("output_tokens") is not None else u.get("completion_tokens")
        if itok is not None:
            prompt_tokens.append(int(itok))
        if otok is not None:
            completion_tokens.append(int(otok))
        total_cost += float(u.get("cost") or 0.0)
        cd = u.get("cost_details") or {}
        if cd.get("upstream_inference_cost") is not None:
            has_upstream = True
            upstream_cost += float(cd["upstream_inference_cost"])
    refused = sum(1 for v in errors.values() if v == "refused")
    other_err = sum(1 for v in errors.values() if v != "refused" and v != "missing_offline")
    missing_off = sum(1 for v in errors.values() if v == "missing_offline")
    return {
        "calls": len(records),
        "resolved_models": sorted(resolved_models),
        "latency_p50_ms": round(float(np.percentile(latencies, 50)), 1) if latencies else None,
        "latency_p95_ms": round(float(np.percentile(latencies, 95)), 1) if latencies else None,
        "latency_mean_ms": round(float(np.mean(latencies)), 1) if latencies else None,
        "input_tokens_total": sum(prompt_tokens),
        "input_tokens_avg": round(float(np.mean(prompt_tokens)), 1) if prompt_tokens else None,
        "output_tokens_total": sum(completion_tokens),
        "output_tokens_avg": round(float(np.mean(completion_tokens)), 1) if completion_tokens else None,
        "cost_usd": round(total_cost, 6),
        "upstream_cost_usd": round(upstream_cost, 6) if has_upstream else None,
        "refused": refused,
        "errors": other_err,
        "missing_offline": missing_off,
    }


def prf(accepted_n: int, good: int, total_good: int) -> dict:
    bad = accepted_n - good
    prec = good / accepted_n if accepted_n else None
    rec = good / total_good if total_good else None
    f1 = (2 * prec * rec / (prec + rec)) if (prec and rec and (prec + rec) > 0) else 0.0
    return {
        "accepted": accepted_n,
        "good": good,
        "bad": bad,
        "precision": round(prec, 4) if prec is not None else None,
        "recall": round(rec, 4) if rec is not None else None,
        "f1": round(f1, 4),
    }


def brier_score(y: np.ndarray, p: np.ndarray) -> float | None:
    if len(y) == 0:
        return None
    return round(float(np.mean((p - y) ** 2)), 4)


def run_selection_eval(rows: list[dict], cfg: dict, labelled_map: dict, total_good: int, inbound=None) -> tuple[dict, set]:
    sim_rows = [{k: v for k, v in r.items() if k != "_state"} for r in rows]
    pipeline.select(sim_rows, cfg, cfg["max_links_per_page"], inbound=inbound)
    accepted_all = [r for r in sim_rows if r["decision"] == "accept"]
    accepted_lab = [r for r in accepted_all if (r["source_url"], r["target_url"], r["anchor"]) in labelled_map]
    good = sum(1 for r in accepted_lab if labelled_map[(r["source_url"], r["target_url"], r["anchor"])][0])
    keys = {(r["source_url"], r["target_url"], r["anchor"]) for r in accepted_lab}
    stats = prf(len(accepted_lab), good, total_good)
    stats["accepted_all"] = len(accepted_all)
    stats["accepted_unlabelled"] = len(accepted_all) - len(accepted_lab)
    return stats, keys


def run_raw_eval(labelled_rows: list[tuple[dict, bool]], cfg: dict, total_good: int) -> dict:
    acc = [ok for r, ok in labelled_rows if not pairs.reject_reason(r, cfg)]
    return prf(len(acc), sum(acc), total_good)


def tune_track_a(base_cfg: dict, rows: list[dict], labelled_rows: list[tuple[dict, bool]],
                 labelled_map: dict, total_good: int, inbound=None, target_precision: float = 0.90) -> dict:
    best = None
    for s_min, c_min, a_min in itertools.product(SCORE_GRID, CONTEXT_GRID, ANCHOR_GRID):
        cfg = {**base_cfg, "score_min": s_min, "context_min": c_min, "anchor_min": a_min}
        acc = [ok for r, ok in labelled_rows if "score" in r and not pairs.reject_reason(r, cfg)]
        if not acc:
            continue
        good = sum(acc)
        prec = good / len(acc)
        met = prec >= target_precision
        key = (met, good if met else prec, prec, round(s_min + c_min + a_min, 4))
        if best is None or key > best[0]:
            best = (key, cfg, prec, good, len(acc))
    if best is None:
        return {"thresholds": None, "target_met": False, "raw": None, "post_select": None, "accepted_keys": set()}
    _, cfg, prec, _, _ = best
    raw_stats = run_raw_eval([item for item in labelled_rows if "score" in item[0]], cfg, total_good)
    sel_stats, sel_keys = run_selection_eval(rows, cfg, labelled_map, total_good, inbound=inbound)
    return {
        "thresholds": {
            "score_min": cfg["score_min"],
            "context_min": cfg["context_min"],
            "anchor_min": cfg["anchor_min"],
            "cannibalisation_max": cfg["cannibalisation_max"],
        },
        "target_met": prec >= target_precision,
        "raw": raw_stats,
        "post_select": sel_stats,
        "accepted_keys": sel_keys,
    }


def eval_track_a(folder: Path, pages: list[dict], base_cfg: dict, model_slug: str,
                 offline: bool, workers: int) -> tuple[dict, dict, dict]:
    version = canonical_version(model_slug)
    rows, _ = pipeline.find_candidates(pages, base_cfg)
    inbound = fanout.inbound_counts(pages)
    labelled_map = load_labels_a(folder)
    total_good = sum(1 for ok, _ in labelled_map.values() if ok)
    todo = {}
    keys_for_rows = []
    for r in rows:
        k = pairs.cache_key(r["_state"], r["lang"], version)
        keys_for_rows.append(k)
        todo[k] = (r["_state"], pairs.questions(r["lang"]), r["lang"])
    cache_path = folder / "compare" / f"{cache_slug(model_slug)}_pairs.jsonl.gz"
    cache, errors = fetch_missing(model_slug, cache_path, todo, pairs.well_formed, offline, workers, "Track A")
    used_records = []
    seen_keys = set()
    for r, k in zip(rows, keys_for_rows):
        rec = cache.get(k)
        if k not in seen_keys and rec:
            used_records.append(rec)
            seen_keys.add(k)
        if rec and rec.get("refused"):
            r["decision_reason"] = "refused"
        elif rec and pairs.well_formed(rec.get("response", {}), r["lang"]):
            r.update(pairs.summarize(rec["response"], r["lang"]))
    labelled_rows = [
        (r, labelled_map[(r["source_url"], r["target_url"], r["anchor"])][0])
        for r in rows
        if (r["source_url"], r["target_url"], r["anchor"]) in labelled_map
    ]
    judged_labelled = [(r, ok) for r, ok in labelled_rows if "score" in r]
    aucs = {}
    for sig in SIGNALS:
        ys = np.array([ok for _, ok in judged_labelled], dtype=int)
        vals = np.array([r[sig] for r, _ in judged_labelled], dtype=float) * (-1 if sig in evaluate.LOWER_IS_BETTER else 1)
        res = evaluate.auc_interval(ys, vals)
        aucs[sig] = ({"auc": round(res[0], 4), "lo": round(res[1], 4), "hi": round(res[2], 4)} if res else None)
    brier = brier_score(
        np.array([ok for _, ok in judged_labelled], dtype=float),
        np.array([r["score"] for r, _ in judged_labelled], dtype=float),
    )
    default_raw = run_raw_eval(judged_labelled, base_cfg, total_good)
    default_sel, default_keys = run_selection_eval(rows, base_cfg, labelled_map, total_good, inbound=inbound)
    tuned = tune_track_a(base_cfg, rows, labelled_rows, labelled_map, total_good, inbound=inbound)
    tuned_keys = tuned.pop("accepted_keys")
    row_by_key = {(r["source_url"], r["target_url"], r["anchor"]): r for r, _ in labelled_rows}
    result = {
        "pairs_total": len(rows),
        "labelled_found": len(labelled_rows),
        "labelled_judged": len(judged_labelled),
        "labelled_total": len(labelled_map),
        "good_total": total_good,
        "usage": usage_stats(used_records, errors),
        "aucs": aucs,
        "brier_score": brier,
        "score_stats": {
            "good_mean": round(float(np.mean([r["score"] for r, ok in judged_labelled if ok])), 3) if judged_labelled else None,
            "bad_mean": round(float(np.mean([r["score"] for r, ok in judged_labelled if not ok])), 3) if judged_labelled else None,
            "bad_p90": round(float(np.percentile([r["score"] for r, ok in judged_labelled if not ok], 90)), 3) if judged_labelled else None,
        },
        "default_thresholds": {
            "thresholds": {
                "score_min": base_cfg["score_min"],
                "context_min": base_cfg["context_min"],
                "anchor_min": base_cfg["anchor_min"],
                "cannibalisation_max": base_cfg["cannibalisation_max"],
            },
            "raw": default_raw,
            "post_select": default_sel,
        },
        "tuned_thresholds": tuned,
    }
    return result, {"default": default_keys, "tuned": tuned_keys, "rows": row_by_key}, labelled_map


def eval_track_b(folder: Path, pages: list[dict], base_cfg: dict, tuned_a_thresholds: dict | None,
                 model_slug: str, offline: bool, workers: int) -> dict | None:
    if not (folder / "meaning_candidates.jsonl.gz").exists():
        return None
    version = canonical_version(model_slug)
    site = pipeline.prepare(pages, base_cfg)
    index = {p["url"]: i for i, p in enumerate(site["pages"])}
    cands_raw = read_jsonl_any(folder / "meaning_candidates.jsonl")
    cands = [{
        "i": index[c["source_url"]], "j": index[c["target_url"]], "b": c["block"],
        "query": c["query"], "sim": c["sim"], "kind": c["kind"],
    } for c in cands_raw]
    pages_s, titles = site["pages"], site["titles"]
    anchor_todo = {}
    for c in cands:
        src, tgt = pages_s[c["i"]], pages_s[c["j"]]
        c["phrases"] = passages.phrase_candidates(
            src["blocks"][c["b"]]["text"], src["lang"], " ".join((c["query"], titles[c["j"]], tgt["h1"]))
        )
        c["phrase"], c["phrase_p"], c["anchor_key"] = None, None, None
        if c["phrases"]:
            state = pairs.anchor_state(src, titles[c["i"]], src["blocks"], c["b"], tgt, titles[c["j"]],
                                       c["query"] or titles[c["j"]], src["lang"])
            qs = pairs.anchor_questions(c["phrases"], src["lang"])
            k = pairs.anchor_cache_key(state, qs, version)
            c["anchor_key"] = k
            anchor_todo[k] = (state, qs, c["phrases"])
    anchor_cache_path = folder / "compare" / f"{cache_slug(model_slug)}_anchors.jsonl.gz"
    anchor_cache, anchor_errors = fetch_missing(
        model_slug, anchor_cache_path, anchor_todo, pairs.anchor_well_formed, offline, workers, "Track B anchors"
    )
    anchor_records = [anchor_cache[k] for k in anchor_todo if k in anchor_cache]
    picked_phrase, picked_none = 0, 0
    for c in cands:
        k = c["anchor_key"]
        if k and k in anchor_cache and not anchor_cache[k].get("refused"):
            resp = anchor_cache[k]["response"]
            if pairs.anchor_well_formed(resp, c["phrases"]):
                c["phrase"], c["phrase_p"] = pairs.chosen_anchor(resp, c["phrases"])
                if c["phrase"]:
                    picked_phrase += 1
                else:
                    picked_none += 1
    rows = fanout.to_rows(cands, site)
    pair_todo = {}
    pair_keys = []
    for r in rows:
        k = pairs.cache_key(r["_state"], r["lang"], version)
        pair_keys.append(k)
        pair_todo[k] = (r["_state"], pairs.questions(r["lang"]), r["lang"])
    pair_cache_path = folder / "compare" / f"{cache_slug(model_slug)}_meaning_pairs.jsonl.gz"
    pair_cache, pair_errors = fetch_missing(
        model_slug, pair_cache_path, pair_todo, pairs.well_formed, offline, workers, "Track B pairs"
    )
    pair_records = [pair_cache[k] for k in pair_todo if k in pair_cache]
    for r, k in zip(rows, pair_keys):
        rec = pair_cache.get(k)
        if rec and rec.get("refused"):
            r["decision_reason"] = "refused"
        elif rec and pairs.well_formed(rec.get("response", {}), r["lang"]):
            r.update(pairs.summarize(rec["response"], r["lang"]))

    labelled_b = load_labels_b(folder)
    total_good = sum(1 for v in labelled_b.values() if v["ok"])
    inbound = fanout.inbound_counts(pages)

    def eval_cfg(cfg: dict) -> tuple[dict, list[dict]]:
        sim_rows = [{k: v for k, v in r.items() if k != "_state"} for r in rows]
        pipeline.select(sim_rows, cfg, cfg["max_links_per_page"], inbound=inbound)
        accepted = [r for r in sim_rows if r["decision"] == "accept"]
        judged_acc = [r for r in accepted if (r["source_url"], r["target_url"]) in labelled_b]
        good = sum(1 for r in judged_acc if labelled_b[(r["source_url"], r["target_url"])]["ok"])
        stats = prf(len(judged_acc), good, total_good)
        stats["accepted_all"] = len(accepted)
        stats["unlabelled_accepted"] = len(accepted) - len(judged_acc)
        details = []
        for r in accepted:
            meta = labelled_b.get((r["source_url"], r["target_url"]))
            details.append({
                "source_url": r["source_url"],
                "target_url": r["target_url"],
                "anchor": r["anchor"],
                "anchor_type": r["anchor_type"],
                "score": r.get("score"),
                "jev_context": r.get("jev_context"),
                "jev_anchor": r.get("jev_anchor"),
                "ok": meta["ok"] if meta else None,
                "why": meta["why"] if meta else "unlabelled",
                "ref_anchor": meta["ref_anchor"] if meta else None,
            })
        return stats, details

    default_stats, default_details = eval_cfg(base_cfg)
    tuned_a_stats, tuned_a_details = (None, [])
    best_meaning = None
    if tuned_a_thresholds:
        cfg_ta = {**base_cfg, **tuned_a_thresholds}
        tuned_a_stats, tuned_a_details = eval_cfg(cfg_ta)
        for ms in SCORE_GRID:
            cfg_m = {**cfg_ta, "meaning_score_min": ms}
            st, det = eval_cfg(cfg_m)
            prec = st["precision"] if st["precision"] is not None else 0.0
            met = st["accepted"] > 0 and prec >= 0.90
            key = (met, st["good"] if met else prec, prec, ms)
            if best_meaning is None or key > best_meaning[0]:
                best_meaning = (key, ms, st, det)
    # Track B judged rows snapshot
    row_details = []
    for r in rows:
        meta = labelled_b.get((r["source_url"], r["target_url"]))
        row_details.append({
            "source_url": r["source_url"],
            "target_url": r["target_url"],
            "anchor": r["anchor"],
            "anchor_type": r["anchor_type"],
            "score": r.get("score"),
            "jev_context": r.get("jev_context"),
            "jev_anchor": r.get("jev_anchor"),
            "jev_verdict": r.get("jev_verdict"),
            "ok": meta["ok"] if meta else None,
            "why": meta["why"] if meta else "unlabelled",
            "ref_anchor": meta["ref_anchor"] if meta else None,
        })
    return {
        "candidates": len(cands),
        "with_phrases": sum(1 for c in cands if c["phrases"]),
        "picked_phrase": picked_phrase,
        "picked_none": picked_none,
        "pairs_to_judge": len(rows),
        "labelled_total": len(labelled_b),
        "good_total": total_good,
        "anchor_usage": usage_stats(anchor_records, anchor_errors),
        "pair_usage": usage_stats(pair_records, pair_errors),
        "default_eval": {"stats": default_stats, "accepted": default_details},
        "tuned_a_eval": {"stats": tuned_a_stats, "accepted": tuned_a_details} if tuned_a_stats else None,
        "tuned_meaning_eval": (
            {"meaning_score_min": best_meaning[1], "stats": best_meaning[2], "accepted": best_meaning[3]}
            if best_meaning else None
        ),
        "all_rows": row_details,
    }


def short_url(u: str) -> str:
    return u.removeprefix("https://").removeprefix("http://").split("/", 1)[-1] or "/"


def disagreements(base_keys: set, other_keys: set, base_rows: dict, other_rows: dict,
                  labelled_map: dict, limit: int = 8) -> dict:
    def fmt(k: tuple) -> dict:
        ok, why = labelled_map[k]
        br, orr = base_rows.get(k, {}), other_rows.get(k, {})
        return {
            "source": short_url(k[0]),
            "target": short_url(k[1]),
            "anchor": k[2],
            "ok": ok,
            "why": why,
            "base_score": br.get("score"),
            "other_score": orr.get("score"),
            "other_ctx": orr.get("jev_context"),
            "other_anc": orr.get("jev_anchor"),
        }

    added = sorted(other_keys - base_keys)
    removed = sorted(base_keys - other_keys)
    return {
        "good_gained": [fmt(k) for k in added if labelled_map[k][0]][:limit],
        "bad_added": [fmt(k) for k in added if not labelled_map[k][0]][:limit],
        "bad_eliminated": [fmt(k) for k in removed if not labelled_map[k][0]][:limit],
        "good_lost": [fmt(k) for k in removed if labelled_map[k][0]][:limit],
    }


def fmt_pct(v: float | None) -> str:
    return f"{v:.1%}" if v is not None else "-"


def fmt_auc(d: dict | None) -> str:
    return f"{d['auc']:.3f} ({d['lo']:.2f}-{d['hi']:.2f})" if d else "n/a"


def print_report(results: dict) -> None:
    models = list(results["models"].keys())
    print("\n=== TRACK A: Phrase-matched pairs ===")
    hdr = f"{'model':28} {'p50ms':>6} {'p95ms':>6} {'inTok':>6} {'cost$':>9} {'ref':>3} {'err':>3} {'brier':>6}"
    print(hdr)
    for m in models:
        a = results["models"][m]["track_a"]
        u = a["usage"]
        print(f"{m:28} {str(u['latency_p50_ms'] or '-'):>6} {str(u['latency_p95_ms'] or '-'):>6} "
              f"{str(u['input_tokens_avg'] or '-'):>6} {u['cost_usd']:>9.5f} {u['refused']:>3} {u['errors']:>3} "
              f"{str(a['brier_score'] or '-'):>6}")
    print("\nROC AUC (90% bootstrap CI):")
    print(f"{'model':28} {'score':>18} {'context':>18} {'anchor':>18} {'value':>18} {'cannib':>18}")
    for m in models:
        aucs = results["models"][m]["track_a"]["aucs"]
        print(f"{m:28} {fmt_auc(aucs['score']):>18} {fmt_auc(aucs['jev_context']):>18} "
              f"{fmt_auc(aucs['jev_anchor']):>18} {fmt_auc(aucs['jev_value']):>18} "
              f"{fmt_auc(aucs['jev_cannibalisation']):>18}")
    print("\nTrack A at each model's own DEFAULT thresholds (post pipeline.select):")
    print(f"{'model':28} {'acc':>4} {'good':>4} {'bad':>4} {'prec':>7} {'rec':>7} {'f1':>6}")
    for m in models:
        s = results["models"][m]["track_a"]["default_thresholds"]["post_select"]
        print(f"{m:28} {s['accepted']:>4} {s['good']:>4} {s['bad']:>4} {fmt_pct(s['precision']):>7} "
              f"{fmt_pct(s['recall']):>7} {s['f1']:>6.3f}")
    print("\nTrack A at TUNED thresholds (target precision >= 90%, raw & post-select):")
    for m in models:
        t = results["models"][m]["track_a"]["tuned_thresholds"]
        th = t["thresholds"]
        r, s = t["raw"], t["post_select"]
        print(f"  {m}: {th} (met={t['target_met']})")
        if r and s:
            print(f"    raw:         acc={r['accepted']} good={r['good']} bad={r['bad']} prec={fmt_pct(r['precision'])} rec={fmt_pct(r['recall'])} f1={r['f1']:.3f}")
            print(f"    post-select: acc={s['accepted']} good={s['good']} bad={s['bad']} prec={fmt_pct(s['precision'])} rec={fmt_pct(s['recall'])} f1={s['f1']:.3f}")

    if any(results["models"][m]["track_b"] for m in models):
        print("\n=== TRACK B: Fan-out & semantic candidates ===")
        print(f"{'model':28} {'phr':>4} {'none':>4} {'a_ms':>6} {'p_ms':>6} {'tot$':>9} {'def_acc':>7} {'def_g':>5} {'def_p':>7}")
        for m in models:
            b = results["models"][m]["track_b"]
            if not b:
                continue
            tot_cost = b["anchor_usage"]["cost_usd"] + b["pair_usage"]["cost_usd"]
            ds = b["default_eval"]["stats"]
            print(f"{m:28} {b['picked_phrase']:>4} {b['picked_none']:>4} "
                  f"{str(b['anchor_usage']['latency_p50_ms'] or '-'):>6} "
                  f"{str(b['pair_usage']['latency_p50_ms'] or '-'):>6} {tot_cost:>9.5f} "
                  f"{ds['accepted']:>7} {ds['good']:>5} {fmt_pct(ds['precision']):>7}")
        for m in models:
            b = results["models"][m]["track_b"]
            if not b:
                continue
            print(f"\n  {m} Track B accepted (default):")
            for d in b["default_eval"]["accepted"]:
                print(f"    [{ 'GOOD' if d['ok'] else ('BAD ' if d['ok'] is False else 'UNLB') }] "
                      f"{short_url(d['source_url'])} -> {short_url(d['target_url'])} | "
                      f"anchor={d['anchor']!r} (ref={d['ref_anchor']!r}) score={d['score']}")
            if b["tuned_meaning_eval"]:
                tm = b["tuned_meaning_eval"]
                print(f"  {m} Track B tuned (with Track A tuned + meaning_score_min={tm['meaning_score_min']}): "
                      f"acc={tm['stats']['accepted']} good={tm['stats']['good']} prec={fmt_pct(tm['stats']['precision'])} rec={fmt_pct(tm['stats']['recall'])}")

    if results.get("disagreements"):
        print("\n=== Disagreements vs baseline (Track A post-select) ===")
        for m, modes in results["disagreements"].items():
            for mode, diff in modes.items():
                print(f"  {m} ({mode}): +{len(diff['good_gained'])} good, +{len(diff['bad_added'])} bad, "
                      f"-{len(diff['bad_eliminated'])} bad, -{len(diff['good_lost'])} good")
                for cat in ("good_gained", "bad_eliminated", "good_lost", "bad_added"):
                    for ex in diff[cat][:3]:
                        print(f"    [{cat}] {ex['source']} -> {ex['target']} | {ex['anchor']!r} "
                              f"(base={ex['base_score']}, new={ex['other_score']}, why={ex['why']})")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", help="benchmark folder, e.g. tests/benchmark/krysmalski.pl")
    ap.add_argument("--models", nargs="+", default=DEFAULT_MODELS)
    ap.add_argument("--offline", action="store_true", help="read only from compare/ caches")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--json", dest="json_out", help="write full JSON report to this path")
    args = ap.parse_args(argv)

    folder = Path(args.folder)
    pages = read_jsonl_any(folder / "pages.jsonl")

    out = {"folder": str(folder), "baseline_model": args.models[0], "models": {}, "disagreements": {}}
    track_a_state = {}
    labelled_map = None
    for m in args.models:
        print(f"Evaluating {m}...")
        base_cfg = load_config(model=canonical_version(m))  # what a run with this model uses
        res_a, st_a, labelled_map = eval_track_a(folder, pages, base_cfg, m, args.offline, args.workers)
        res_b = eval_track_b(folder, pages, base_cfg, res_a["tuned_thresholds"]["thresholds"], m, args.offline, args.workers)
        out["models"][m] = {"track_a": res_a, "track_b": res_b}
        track_a_state[m] = st_a

    base_m = args.models[0]
    for m in args.models[1:]:
        out["disagreements"][m] = {
            "default": disagreements(
                track_a_state[base_m]["default"], track_a_state[m]["default"],
                track_a_state[base_m]["rows"], track_a_state[m]["rows"], labelled_map,
            ),
            "tuned": disagreements(
                track_a_state[base_m]["tuned"], track_a_state[m]["tuned"],
                track_a_state[base_m]["rows"], track_a_state[m]["rows"], labelled_map,
            ),
        }

    print_report(out)
    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\nSaved JSON report -> {out_path}")


if __name__ == "__main__":
    sys.exit(main())
