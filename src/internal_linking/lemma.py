"""Dictionary-backed lemmatisation for Polish and English (via simplemma, with prefix fallback).

Solves what the 4-letter prefix heuristic alone cannot:
- Polish stem alternations (pies/psa, dzień/dnia, ręka/ręce, błąd/błędy, światło/świetle,
  węgiel/węgla, las/lesie, okno/oknem, Praga/Pradze)
- Short inflected words in Polish and English (dom/domu/domach, bot/boty/botów, kod/kodu,
  cena/ceny/cenach, kara/kary/karą, city/cities, child/children, tax/taxes, car/cars, knife/knives)
- Separating unrelated words that only share a stem (wyszukiwanie vs wyszukiwarka, blokuje vs blokad,
  konto vs kontra, kontakt vs kontrola)

Polish verbs (infinitives ending in -ć, excluding nouns in -ość / PL_NOUNS_C) are NOT collapsed
onto gerunds or nouns, while Polish gerunds (-anie/-enie/-cie) normalise to their nominative noun
form so "indeksowania" matches "indeksowanie" without matching "indeksuje".
"""
import re
import threading
import unicodedata
from functools import lru_cache

PL_NOUNS_C = {
    "treść", "część", "sieć", "pamięć", "płeć", "nić", "kość", "maść", "kiść",
    "pięść", "wieść", "cześć", "złość", "miłość", "radość", "ćwierć", "żółć", "rtęć",
}
_GERUND_RE = re.compile(r"^([a-ząćęłńóśźż]{2,})(ani|eni|ci)(?:e|a|u|em|ach|ami|om)$")
_GERUND_GEN_PL_RE = re.compile(r"^([a-ząćęłńóśźż]{2,})([ae])ń$")

_lock = threading.Lock()
_dicts: dict[str, dict[str, str] | None] = {}
_known: dict[str, set[str]] = {"pl": set(), "en": set()}
_known_pl_verbs: set[str] = set()


@lru_cache(maxsize=500_000)
def fold(word: str) -> str:
    word = word.replace("ł", "l").replace("ß", "ss")
    return "".join(c for c in unicodedata.normalize("NFKD", word) if not unicodedata.combining(c))


def is_pl_verb_lemma(lemma: str) -> bool:
    return lemma.endswith("ć") and not (lemma.endswith("ość") or lemma in PL_NOUNS_C)


def _dictionary(lang: str) -> dict[str, str] | None:
    if lang not in ("pl", "en"):
        return None
    if lang in _dicts:
        return _dicts[lang]
    with _lock:
        if lang in _dicts:
            return _dicts[lang]
        try:
            from simplemma.strategies.dictionaries import DefaultDictionaryFactory
            _dicts[lang] = DefaultDictionaryFactory().get_dictionary(lang)
        except Exception:  # noqa: BLE001 - graceful fallback when simplemma is absent
            _dicts[lang] = None
        return _dicts[lang]


@lru_cache(maxsize=300_000)
def lemmatize(word: str, lang: str = "pl") -> str:
    """Folded canonical lemma of a lower-cased word in `lang` (pl/en), or folded word if OOV."""
    d = _dictionary(lang)
    if d and len(word) >= 3 and word.isalpha():
        lem = d.get(word) or d.get(word.capitalize())
        if lem is not None:
            low = lem.lower()
            if lang == "pl" and is_pl_verb_lemma(low):
                m = _GERUND_RE.match(word)
                if m:
                    base = fold(m.group(1) + m.group(2) + "e")
                    _known["pl"].add(base)
                    return base
                m2 = _GERUND_GEN_PL_RE.match(word)
                if m2:
                    base = fold(m2.group(1) + m2.group(2) + "nie")
                    _known["pl"].add(base)
                    return base
                base = fold(word)
                _known_pl_verbs.add(base)
                return base
            base = fold(low)
            _known[lang].add(base)
            return base
    return fold(word)


@lru_cache(maxsize=300_000)
def is_pl_verb_form(word: str) -> bool:
    """True when `word` is a Polish conjugated/infinitive verb form (not a gerund noun)."""
    if not word or _GERUND_RE.match(word) or _GERUND_GEN_PL_RE.match(word):
        return False
    d = _dictionary("pl")
    if not d:
        return False
    lem = d.get(word)
    return lem is not None and is_pl_verb_lemma(lem.lower())


def same_word(a: str, b: str, lang: str | None = None) -> bool:
    """Do two folded words / lemmas refer to the same word?

    - Exact match always succeeds.
    - When both are known dictionary lemmas in `lang`, only allow a 1-character ending difference
      on stems of >= 4 letters (Polish gender/homonym ambiguity like link/linka, wytyczna/wytyczny),
      preventing false conflation of distinct lemmas (wyszukiwanie vs wyszukiwarka).
    - When at least one word is out-of-vocabulary (ASCII-folded URL slugs, neologisms, direct calls),
      fall back to the inflection-aware prefix rule (shared prefix >= 4, ending <= 3).
    """
    if a == b:
        return True
    p = 0
    for x, y in zip(a, b):
        if x != y:
            break
        p += 1
    langs = (lang,) if lang in _known else tuple(_known)
    if any(a in _known[l] and b in _known[l] for l in langs):
        return p >= 4 and max(len(a), len(b)) - p <= 1
    if (lang in (None, "pl")) and (
        (a in _known["pl"] and b in _known_pl_verbs) or (b in _known["pl"] and a in _known_pl_verbs)
    ):
        return False
    return p >= 4 and p >= max(len(a), len(b)) - 3
