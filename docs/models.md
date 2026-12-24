# Decision models and benchmark

[← README](../README.md)

*prec* - the share of picked links that are good; *rec* - the share of all good links that get picked. The table shows the test of 2026-12-21; the current code finds more phrases, and with it Gemini has 20 good links of 23 rated ones (`87.0%` / `48.8%`), Jev the same as below.

All three models below were evaluated side-by-side on 2026-12-21 via OpenRouter Decisions API v1 (`/api/v1/decisions`) on `tests/benchmark/krysmalski.pl` (48 Polish pages; **Track A**: 230 phrase-matched pairs, 224 labelled / 41 good; **Track B**: 55 fan-out/semantic candidates, 29 labelled / 4 good; 0 refusals and 0 errors):

| Model | `score` AUC | `cannib` AUC | Brier ↓ | At 0.90 / 0.50 prec / rec | Own defaults prec / rec | Track B phrases (`4/4` good) | p50 ms | Avg in tok | Cost / 1k pairs |
|---|---|---|---|---|---|---|---|---|---|
| `typesafe/jev-1.13` (default) | `0.942` | `0.753` | `0.1468` | `81.8%` / `43.9%` | the same | `19/55` (`1/1` @ `0.93`) | `173.9` | `1,908` | `$0.080` |
| `typesafe/jev-1.16` | `0.909` | `0.735` | `0.1361` | `79.0%` / `36.6%` | the same - retune on your labels | `26/55` (`1/2` @ `0.93`) | `185.4` | `1,908` | `$0.040` promo / `$0.080` reg. |
| `google/gemini-decision-2` | **`0.947`** | **`0.832`** | **`0.1022`** | **`90.9%`** / `24.4%` | **`90.9%` / `48.8%`** (`0.75` / `0.70`) | **`12/55`** (`1/1` @ `0.93`) | `196.2` | **`1,407`** | `$0.141` |

*How to choose:*
- **`typesafe/jev-1.13`** stays the default for backwards compatibility with existing caches and thresholds.
- **`google/gemini-decision-2`** is recommended for new runs needing the best ranking (especially cannibalisation detection: `+0.079` AUC) and probability calibration. Because it does not inflate scores into `0.95-0.99`, its built-in defaults are lower: `score_min: 0.75, context_min: 0.70` (`90.9%` prec / `48.8%` rec). It uses 26% fewer Polish input tokens, so real cost is only `1.76×` Jev's regular rate (`~$0.032` vs `~$0.018` for 230 pairs).
- **`typesafe/jev-1.16`** is TypeSafe's LTS release (supported through Dec 2028) with a 50% promo through Dec 31, 2026 (`$0.021/1M` → `$0.042/1M` from Jan 1, 2027), but it scored lower than `1.13` across all five signals on this Polish dataset - recalibrate before switching.

**Live run on the full `krysmalski.pl` blog (2026-12-21, 109 pages, 947 pairs, OpenRouter `workers=12`, 0 errors / 0 refusals):** `google/gemini-decision-2` finished in `18.0 s` (`$0.131`, avg `1,379` input / `0` output tokens, `p50 202.7 ms`), `typesafe/jev-1.13` in `16.3 s` (`$0.074`, avg `1,859` input / `157` output tokens), and `typesafe/jev-1.16` in `16.9 s` (`$0.037` Dec promo). Comparing OpenRouter vs direct Google AI Studio free tier on the exact same 947 pairs: `18.0 s` vs `1,352 s` (**75× faster**), Pearson `r = 0.984`, median `|Δ| = 0.005`, and **`99.5%`** decision agreement at the `0.90` threshold (`942/947`).

Reproduce offline for `$0` using the cached responses in `tests/benchmark/krysmalski.pl/compare/`:

```bash
PYTHONPATH=src python tests/compare_models.py tests/benchmark/krysmalski.pl --offline
```

Full Polish write-ups with calibration buckets, real-life examples, caveats, and ready configs: [model-comparison.md](model-comparison.md) and the live blog post [Gemini Decision 2 vs Jev 1.13 i 1.16 w linkowaniu wewnętrznym](https://krysmalski.pl/blog/gemini-decision-2-vs-jev-linkowanie-wewnetrzne).
