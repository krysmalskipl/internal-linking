# Jev 1.13 vs Jev 1.16 vs Gemini Decision 2 — benchmark w polskim linkowaniu wewnętrznym

[← README](../README.md)

Czy `google/gemini-decision-2` może zastąpić `typesafe/jev-1.13` jako sędzia propozycji linków wewnętrznych? I jak wypada na tle nowszego `typesafe/jev-1.16` LTS? Zmierzyłem wszystkie trzy modele 1:1 na tych samych danych z `krysmalski.pl` (48 polskich stron z treścią, ręcznie etykietowane pary) przez OpenRouter Decisions API v1.

## TL;DR

**Tak — `google/gemini-decision-2` jest wyraźnie lepszym modelem decyzyjnym dla polskiego SEO, ale nie wolno bezmyślnie przełączać go na progi skalibrowane pod Jev 1.13.**

- **Najlepsza separacja jakości (ROC AUC) w każdym z 5 sygnałów** — największy skok w wykrywaniu kanibalizacji (`0.832` vs `0.753` dla `jev-1.13` i `0.735` dla `jev-1.16`).
- **Znacznie lepsza kalibracja prawdopodobieństw:** Brier score `0.1022` wobec `0.1361` (`jev-1.16`) i `0.1468` (`jev-1.13`). Krzywa empiryczna jest ściśle monotoniczna.
- **26,3% mniej tokenów wejściowych na polskim tekście** (`1 406.8` vs `1 908.3` na parę) i `0` tokenów wyjściowych — przez co realny koszt jest tylko `1,76×` wyższy od regularnej stawki Jev (`$0.141` vs `$0.080` za 1 000 par, czyli `$0.032` vs `$0.018` za cały audyt bloga), mimo że cennikowo `$0.10/1M` wygląda na `2,38×` droższe od `$0.042/1M`.
- **Znacznie ostrzejszy wybór anchora w `--fanout`/`--semantic`:** Gemini zaakceptował do dalszej oceny tylko `12/55` kandydatów (`4/4` dobrych zachowane!), `jev-1.13` — `19/55`, a `jev-1.16` — aż `26/55`.
- **Zaskoczenie:** `typesafe/jev-1.16` wypadł na tym zbiorze słabiej od `jev-1.13` (spadek AUC `score` z `0.942` do `0.909`, niemonotoniczna kalibracja w przedziale `0.8–0.9` i precyzja `50%` na domyślnych progach w Track B).
- **Ważne zastrzeżenie:** `google/gemini-decision-2` nie zawyża ocen w okolicach `0.95–0.99`. Na domyślnym progu `score_min: 0.90` daje wysoką precyzję (`90.9%`), ale niski recall (`24.4%`). Po obniżeniu progu do `score_min: 0.80` (lub `score_min: 0.75` + `context_min: 0.70`) łączy `90%+` precyzji z dwukrotnie większą liczbą dobrych linków.

---

## Metodologia i zbiór testowy

- **Data testu:** 21 grudnia 2026 r.
- **Endpoint:** OpenRouter Decisions API v1 (`https://openrouter.ai/api/v1/decisions`) — identyczny payload i prompty dla wszystkich trzech modeli.
- **Dokładne wersje modeli zwrócone przez API:**
  - `typesafe/jev-1.13-20260917`
  - `typesafe/jev-1.16-20261216`
  - `google/gemini-decision-2-20261215`
- **Niezawodność:** `0` odmów (`refused = 0`) i `0` błędów na wszystkich trzech modelach.
- **Zbiór danych:** `tests/benchmark/krysmalski.pl` (48 stron po polsku z rzeczywistego crawla):
  - **Track A (dopasowanie frazowe):** 230 par kandydackich, 224 ręcznie oznaczone w `labels.csv` (`41` dobrych, `183` złe).
  - **Track B (`--fanout` i `--semantic`):** 55 kandydatów z `meaning_candidates.jsonl.gz` (`29` oznaczonych w `labels_meaning.csv`, `4` dobre). Proces dwuetapowy: najpierw wybór anchora (`choice`), potem ocena pary.

### Zastrzeżenia metodologiczne

1. To test na **jednej polskiej domenie SEO** (`n = 224` / `41` pozytywów w Track A i `n = 29` / `4` pozytywy w Track B). Przedziały ufności dla AUC wynoszą ok. `±0.03–0.06`, a wieloparametrowy grid search łatwo przeuczyć.
2. Porównanie 1:1 wykonano przez OpenRouter. Bezpośredni endpoint Google AI Studio (`generativelanguage.googleapis.com/v1beta/decisions`) jest zaimplementowany w kliencie pod `GEMINI_API_KEY`, ale nie był objęty live benchmarkiem.
3. W grudniu 2026 r. `typesafe/jev-1.16` ma na OpenRouter promocję `-50%` (`$0.021/1M` zamiast `$0.042/1M`), która wygasa z końcem roku — w tabelach podaję obie stawki.

---

## Track A — siła sygnałów (ROC AUC) i Brier score

ROC AUC mierzy zdolność rankingu niezależnie od progu (prawdopodobieństwo, że dobry link dostanie wyższą ocenę niż zły; dla kanibalizacji im niżej, tym lepiej). Brier score mierzy jakość kalibracji `score` względem etykiety `0/1` (im niżej, tym lepiej).

| Model | `score` | `context` | `anchor` | `value` | `cannibalisation` | Brier ↓ |
|---|---|---|---|---|---|---|
| `typesafe/jev-1.13` | `0.942` (0.91–0.97) | `0.911` (0.87–0.94) | `0.913` (0.88–0.94) | `0.925` (0.89–0.95) | `0.753` (0.69–0.81) | `0.1468` |
| `typesafe/jev-1.16` | `0.909` (0.88–0.94) | `0.900` (0.86–0.93) | `0.909` (0.88–0.94) | `0.896` (0.85–0.94) | `0.735` (0.68–0.79) | `0.1361` |
| `google/gemini-decision-2` | **`0.947`** (0.92–0.97) | **`0.925`** (0.89–0.95) | **`0.930`** (0.90–0.95) | **`0.943`** (0.91–0.97) | **`0.832`** (0.77–0.88) | **`0.1022`** |

*W nawiasach 90% przedziały bootstrapowe.*

Najbardziej praktyczny wniosek to skok **`+0.079` AUC na wykrywaniu kanibalizacji** (`0.832` vs `0.753`) i **`-30%` niższy błąd Briera** (`0.1022` vs `0.1468`). Co ciekawe, nowszy `typesafe/jev-1.16` (wydanie LTS ze wsparciem do grudnia 2028 r.) wypadł słabiej od `jev-1.13` na każdym z 5 sygnałów — warto więc przetestować go na własnych etykietach przed migracją z 1.13.

---

## Kalibracja prawdopodobieństw i pułapka progu `0.90`

Idealnie skalibrowany model w koszyku ocen `[0.7, 0.8]` powinien mieć ok. `70–80%` faktycznie dobrych linków, a w `[0.9, 1.0]` — ok. `90–100%`.

| Koszyk `score` | `typesafe/jev-1.13` | `typesafe/jev-1.16` | `google/gemini-decision-2` |
|---|---|---|---|
| `[0.0, 0.2]` | `0.0%` (0/92, śr. 0.048) | `0.9%` (1/113, śr. 0.031) | `0.8%` (1/125, śr. 0.046) |
| `[0.2, 0.5]` | `6.5%` (3/46, śr. 0.354) | `12.5%` (4/32, śr. 0.328) | `3.8%` (1/26, śr. 0.345) |
| `[0.5, 0.7]` | `4.0%` (1/25, śr. 0.582) | `18.5%` (5/27, śr. 0.598) | `28.0%` (7/25, śr. 0.602) |
| `[0.7, 0.8]` | `8.3%` (1/12, śr. 0.740) | `58.3%` (7/12, śr. 0.743) | `50.0%` (9/18, śr. 0.747) |
| `[0.8, 0.9]` | `66.7%` (12/18, śr. 0.852) | **`46.2%` (6/13, śr. 0.836)** | `72.2%` (13/18, śr. 0.850) |
| `[0.9, 1.0]` | `77.4%` (24/31, śr. 0.956) | **`66.7%` (18/27, śr. 0.953)** | **`83.3%` (10/12, śr. 0.929)** |

Średnie wartości `score`:
- `typesafe/jev-1.13`: dobre `0.869`, złe `0.292` (p90 złych: `0.748`)
- `typesafe/jev-1.16`: dobre `0.787`, złe `0.237` (p90 złych: `0.720`)
- `google/gemini-decision-2`: dobre `0.787`, złe `0.204` (p90 złych: `0.655`)

Widać wyraźnie, dlaczego ten sam próg działa inaczej:
- `jev-1.16` ma wyraźny **niemonotoniczny dołek** w przedziale `[0.8, 0.9]` (`46.2%` dobrych mimo wyższej oceny niż w `[0.7, 0.8]`) oraz dużą nadpewność w `[0.9, 1.0]` (średnia `0.953`, faktycznie tylko `66.7%` dobrych).
- `google/gemini-decision-2` rośnie **ściśle monotonicznie** od `0.8%` do `83.3%`, a jego górny ogon jest wyraźnie ostrożniejszy (tylko 12 par ≥ `0.90`, średnia `0.929`).

### Wątek poboczny: wariancja live vs październikowy cache `jev-1.13`

Porównałem świeże grudniowe odpowiedzi `typesafe/jev-1.13` z październikowym cache z repozytorium (`jev_pairs.jsonl.gz`, który zawierał odpowiedzi z `jev-1.13.0` i `typesafe/jev-1.13-20260917`). Na **224 wspólnych parach**:
- aż **155 par** zmieniło `score` o więcej niż `0.001`,
- średnia zmiana `|Δ|` wyniosła **`0.0232`**, a maksymalna **`0.13`**,
- wystarczyło to, żeby na ostrym progu `0.90` precyzja przesunęła się z `19/21 (90.5%)` w starszym cache do `18/22 (81.8%)` w przebiegu live.

To przypomnienie, że nawet deterministycznie wyglądające API modeli decyzyjnych ma realny szum w okolicach granicy progu — i że **dobrze skalibrowany model + trochę zapasu w progach** jest ważniejszy niż dopasowanie jednej liczby co do `0.01`.

---

## Progi decyzyjne: domyślne (Jev 1.13) vs skalibrowane

> **Od następnej wersji** Gemini Decision 2 ma progi `score_min: 0.75` i `context_min: 0.70` wbudowane - nie trzeba ich wpisywać do `config.json`. Tabela 1 pokazuje wynik na progach Jev, z dnia testu.

### 1. Na domyślnych progach `config.json` (`score_min=0.90, context_min=0.5, anchor_min=0.5, cannibalisation_max=0.7`)

Wyniki po `pipeline.select()` (limit 3 linki/stronę, 5 linków/cel, brak duplikatów frazy):

| Model | Zaakceptowane | Dobre | Złe | Precyzja | Recall (z 41) | F1 |
|---|---|---|---|---|---|---|
| `typesafe/jev-1.13` (live) | 22 | 18 | 4 | `81.8%` | `43.9%` | `0.571` |
| `typesafe/jev-1.16` | 19 | 15 | 4 | `79.0%` | `36.6%` | `0.500` |
| `google/gemini-decision-2` | 11 | 10 | 1 | **`90.9%`** | `24.4%` | `0.385` |

### 2. Proste, nieprzeuczone progi dla `google/gemini-decision-2` (post-select)

Zamiast ślepo ufać wieloparametrowemu grid searchowi, sprawdziłem proste kombinacje 1–2 progów:

| Ustawienie | Zaakceptowane | Dobre | Złe | Precyzja | Recall |
|---|---|---|---|---|---|
| `score_min: 0.80` (reszta domyślna) | 20 | 18 | 2 | **`90.0%`** | `43.9%` |
| `score_min: 0.75, context_min: 0.70` | 22 | 20 | 2 | **`90.9%`** | **`48.8%`** |
| `score_min: 0.75, value_min: 0.75` | 19 | 18 | 1 | **`94.7%`** | `43.9%` |
| `score_min: 0.90, value_min: 0.75` | 9 | 9 | 0 | **`100.0%`** | `22.0%` |

### 3. Wyniki automatycznego grid search (`target precision >= 90%`)

| Model | Progi (`score / context / anchor`) | Raw (przed select) | Post-select |
|---|---|---|---|
| `typesafe/jev-1.13` | `0.97 / 0.6 / 0.8` | 11/12 (`91.7%`, rec `26.8%`) | 8/9 (`88.9%`, rec `19.5%`) |
| `typesafe/jev-1.16` | `0.50 / 0.8 / 0.7` | 22/23 (`95.7%`, rec `53.7%`) | 20/21 (`95.2%`, rec `48.8%`, F1 `0.645`) |
| `google/gemini-decision-2` | `0.70 / 0.8 / 0.5` | 19/21 (`90.5%`, rec `46.3%`) | 19/20 (**`95.0%`**, rec `46.3%`, F1 `0.623`) |

> **Uwaga na przeuczenie:** dla `typesafe/jev-1.16` automat wybrał `score_min: 0.50`, co praktycznie wyłącza główny sygnał `verdict` i przerzuca decyzję na `context`/`anchor` — na tak małym zbiorze (`n = 224`) nie traktowałbym takiej konfiguracji jako uniwersalnej bez testu na drugiej domenie. W przypadku Gemini `0.70 / 0.80 / 0.50` jest blisko prostego, stabilnego `0.75 / 0.70 / 0.50`.

---

## Track B — `--fanout` i `--semantic` (55 kandydatów)

W tym trybie model najpierw wybiera anchor spośród fraz kandydujących w akapicie (albo zwraca `none`), a dopiero potem ocenia wybrane pary.

| Model | Wybrane frazy | `none` | Dobre zachowane | Złe / nieetykiet. | Anchor p50 | Pair p50 | Koszt Track B | Domyślny próg (`0.93`) |
|---|---|---|---|---|---|---|---|---|
| `typesafe/jev-1.13` | 19 | 36 | `4/4` | 14 / 1 | `169.6 ms` | `225.1 ms` | `$0.00379` | 1/1 (`100%`) |
| `typesafe/jev-1.16` | 26 | 29 | `4/4` | 18 / 4 | `184.8 ms` | `207.9 ms` | `$0.00217` (`$0.00434` reg.) | 1/2 (`50%`) |
| `google/gemini-decision-2` | **12** | **43** | **`4/4`** | **7 / 1** | `184.1 ms` | `405.0 ms` | `$0.00486` | 1/1 (`100%`) |

Wszystkie trzy modele zachowały `4/4` dobrych par w etapie wyboru anchora i na domyślnym progu `meaning_score_min = 0.93` zaakceptowały dobry link `optymalizacja-grafik-pod-seo → lazy-loading-jeden-z-fundamentow-dobrego-seo` (`'leniwego ładowania'`: `jev-1.13` `0.98`, `jev-1.16` `0.98`, `gemini-decision-2` `0.932`).

Różnica wyszła na parze `faq-schema-i-dane-strukturalne-jak-zwiekszyc-cytowalnosc-przez-ai → ai-crawlability-ruch-botow-optymalizacja-ai-search`:
- `typesafe/jev-1.16` wybrał krótszy anchor `'częstotliwości wejść botów AI'` (w etykietach ref to `'weryfikacji częstotliwości wejść botów AI'`, oznaczone jako zły `weak anchor`) i dał mu **`score = 1.0`**, przez co zepsuł precyzję do `50%`.
- `google/gemini-decision-2` wybrał tę samą frazę, ale ocenił ją niżej (`score = 0.912 < 0.93`), dzięki czemu utrzymał `100%` precyzji.

Dodatkowo Gemini odrzucił w etapie anchora **2× więcej złych kandydatów** niż `jev-1.13` (zaledwie 7 złych par przeszło do drugiego wywołania API wobec 14 dla `jev-1.13` i 18 dla `jev-1.16`), co w większych audytach bezpośrednio oszczędza wywołania w drugim etapie.

---

## Konkretne różnice na `krysmalski.pl`

Przykłady z Track A (`post-select`), gdzie `google/gemini-decision-2` rozjechał się z `typesafe/jev-1.13`:

### Złe linki wyeliminowane przez Gemini Decision 2
- `dlaczego-google-i-ai-nie-widza-twojej-strony-10-powodow → co-to-jest-plik-robots-txt` (`'blokad dla robotów'`, `why=A`): Jev **`0.96`** → Gemini **`0.759`**
- `dlaczego-google-i-ai-nie-widza-twojej-strony-10-powodow → robots-txt-crawlery-ai-2026` (`'Plik robots.txt'`, `why=T`): Jev **`0.96`** → Gemini **`0.719`**
- `google-zapowiada-gemini-4-argon-okno-1m-tokenow → google-search-console-kompletny-przewodnik` (`'Google Search Console'`, `why=P`): Jev **`0.98`** → Gemini **`0.796`**

### Dobre linki wyłapane przez Gemini Decision 2
- `mobile-first-indexing-z-czym-to-sie-je → rich-snippets-w-praktyce-jak-wdrozyc-fragmenty-rozszerzone-w-2026-roku` (`'Rich Snippets'`): Jev `0.87` → Gemini **`0.938`** (przechodzi już na domyślnym `0.90`)
- `/ → jev-modele-decyzyjne-seo` (`'model Jev'`): Jev `0.84` → Gemini **`0.872`** (wchodzi po kalibracji progu)
- `3-filary-seo-on-page-off-page-i-techniczne-seo → strategia-linkowania-wewnetrznego-jak-budowac-topical-authority` (`'Linkowanie wewnętrzne'`): Jev `0.89` → Gemini `0.747` (wchodzi przy tuned `0.70/0.80`)

### Uczciwe kontrprzykłady (próg `0.90` na Gemini był za surowy)
- `co-to-jest-plik-robots-txt → google-search-console-kompletny-przewodnik` (`'Google Search Console'`): Jev `0.98` → Gemini **`0.851`**
- `jak-pisac-opisy-kategorii-w-sklepie-seo-i-konwersja → google-search-console-kompletny-przewodnik` (`'Google Search Console'`): Jev `0.99` → Gemini **`0.875`**

Oba są dobrymi linkami i **oba wracają** natychmiast po obniżeniu `score_min` do `0.80`.

---

## Tokeny, szybkość i koszty

| Model | Track A p50 / p95 | Śr. in tok | Śr. out tok | Track A (230 par) | Na 1 000 par |
|---|---|---|---|---|---|
| `typesafe/jev-1.13` | `173.9 / 396.0 ms` | `1 908.3` (438 918) | `156.1` (35 903) | `$0.018435` | **`$0.080`** |
| `typesafe/jev-1.16` | `185.4 / 395.9 ms` | `1 908.3` (438 918) | `156.3` (35 945) | `$0.009217` promo / `$0.018435` reg. | **`$0.040`** promo / **`$0.080`** reg. |
| `google/gemini-decision-2` | `196.2 / 391.2 ms` | **`1 406.8`** (323 554) | **`0.0`** (0) | `$0.032355` | **`$0.141`** |

Kluczowy szczegół z rachunku:
- Cennikowo `google/gemini-decision-2` (`$0.10/1M` input, `$0` output) jest **`2,38×` droższy** niż Jev (`$0.042/1M` input).
- Przez inną tokenizację polskiego tekstu zużywa jednak **o `26,3%` mniej tokenów wejściowych** (`1 406.8` vs `1 908.3`). Realna różnica ceny spada więc do **`1,76×`** (`$0.141` vs `$0.080` na 1 000 par).
- Na 50-stronicowym blogu różnica między Gemini Decision 2 a Jev wynosi mniej niż **1,5 centa**. Przy 10 000 par — `$1.41` vs `$0.80`.
- Czas odpowiedzi na Track A jest praktycznie identyczny (różnica p50 to ok. `22 ms`, p95 praktycznie równe: `391–396 ms`).
- Jeśli masz klucz bezpośrednio z Google AI Studio (`GEMINI_API_KEY`), klient obsługuje natywny endpoint `generativelanguage.googleapis.com/v1beta/decisions` (darmowy tier lub bezpośrednie rozliczenie w Google).

---

## Rekomendowana konfiguracja

### Jeśli chcesz najwyższej jakości (polecane na start dla nowych projektów)

`.env`:
```env
OPENROUTER_API_KEY=sk-or-...
DECISION_MODEL=google/gemini-decision-2
```

Progi `0.75` / `0.70` są wbudowane, więc plik jest potrzebny tylko dla innych wartości. `config.json` (zbalansowany preset `90.9%` precyzji / `48.8%` recall — albo samo `"score_min": 0.80` dla `90.0%` / `43.9%`):
```json
{
  "score_min": 0.75,
  "context_min": 0.70,
  "anchor_min": 0.50,
  "meaning_score_min": 0.93
}
```

Dla maksymalnie konserwatywnego audytu (`94.7%` precyzji): `"score_min": 0.75, "value_min": 0.75`.

### Jeśli chcesz zostać w rodzinie TypeSafe (`jev-1.16` LTS do grudnia 2028)

`.env`:
```env
OPENROUTER_API_KEY=sk-or-...
DECISION_MODEL=typesafe/jev-1.16
```

Przed wdrożeniem produkcyjnym **koniecznie uruchom `sample` → `label` → `evaluate`** na własnej domenie — domyślne progi z `jev-1.13` dają na `jev-1.16` słabszą precyzję zarówno w Track A (`79.0%`), jak i Track B (`50.0%`).

---

## Jak powtórzyć benchmark

Odpowiedzi wszystkich trzech modeli są zapisane w `tests/benchmark/krysmalski.pl/compare/*.jsonl.gz`, więc pełne porównanie można odtworzyć lokalnie **bez sieci i za `$0`**:

```bash
PYTHONPATH=src python tests/compare_models.py tests/benchmark/krysmalski.pl --offline
```

A żeby uruchomić benchmark na żywo (lub dorzucić własny model z OpenRouter Decisions API v1):

```bash
PYTHONPATH=src python tests/compare_models.py tests/benchmark/krysmalski.pl \
  --models typesafe/jev-1.13 typesafe/jev-1.16 google/gemini-decision-2 \
  --json benchmark_results.json
```
