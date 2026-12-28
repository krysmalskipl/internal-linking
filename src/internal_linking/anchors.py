"""Finds phrases in a source page that can carry a link to a given target page.

Supports Polish and English pages (language detected per page). Words are compared
inflection-aware: they match if they share a prefix of at least 4 letters followed by an ending of
at most 3 letters, so "wymianie opon zimowych" matches the target "Wymiana opon zimowych" and
"bathroom renovations" matches "Bathroom renovation".

- exact:   the phrase covers all keywords of the target (from its title, H1 or slug)
- partial: the phrase contains at least 2 target words, including a distinctive one
A hyphenated word counts by the part that means something ("e-mail" = "mail", "on-page" = "page"),
and a few two-letter words are topics in their own right (AI, UX - SHORT_TOPICS).
Single words ("usług", "contact") are never anchors, except an acronym spelled letter by letter
(E-E-A-T) that only one page has in its title or H1: it names that page. Existing link text is replaced by a separator
in the content blocks (see crawl.py), so a phrase never overlaps it. Headings are never used.
"""
import os
import re
from collections import Counter
from collections.abc import Collection
from functools import lru_cache
from urllib.parse import urlsplit

from .lemma import fold, is_pl_verb_form, lemmatize, same_word

# function words plus generic blog-title fillers per language - never keywords
STOPWORDS = {
    "pl": set("""a aby ale bez by być co czy dla do i ich jak jaki jest jej jego już
ku lub ma może na nad nie o od oraz po pod przez przy się są ta tak te ten tego tej ten tę tą tym tych to tu w we z za ze
że czym jakie która który które twoja twojej twoje twoim moje mój dlaczego warto nadal mam kiedy
gdzie ile jaka jakich twój czyli bardzo można jeden jedna jedno jednym jednej jedną
poradnik poradniku przewodnik przewodnika kompletny kompletna kompletne praktyczny praktyczna
praktyczne praktyce wdrożenie wdrożenia krok kroku roku sposób sposoby najlepsze lista powodów
powody""".split()),
    "en": set("""a an the and or but of to in on at for with by from as into onto about over under
is are was were be been being it its this that these those there here your you we our us they
their them he she his her i my me how what why when where which who whom whose can could should
would will do does did not no yes if than then so also just more most very all any some each
every our ours versus vs via per
guide complete ultimate definitive practical introduction overview tips tricks ways best top
step steps year years things everything need know""".split()),
}
SUPPORTED_LANGS = tuple(STOPWORDS)
# words of two letters are noise ("ok", "np", "e" + "mail") except these, which name a topic
SHORT_TOPICS = {"ai", "ux", "ui", "it", "hr", "pr", "vr", "ar", "ml", "tv", "3d", "2d", "5g", "h1"}
# frequent function words used to guess the language when <html lang> is missing or unsupported
LANG_MARKERS = {
    "pl": {"i", "w", "na", "z", "do", "się", "jest", "nie", "to", "że", "od", "dla", "jak", "oraz"},
    "en": {"the", "and", "of", "to", "in", "is", "for", "with", "that", "on", "are", "you", "your"},
}
MAX_WORDS = 6
MAX_GAP = 2                # max consecutive function words inside a phrase
COMMON_SHARE = 0.8         # words on more pages than this share distinguish nothing
TITLE_SHARE = 0.1          # words in this share of titles (min. 3) are not distinctive
SHARED_NAME_PAGES = 3      # a title/H1 used by this many pages is not a page name
SENTENCE_END = (".", "!", "?", ";", ":", "…")
PUNCT = ".,;:!?()[]\"'„”«»…"
# headings, table headers, and text outside any block (FAQ toggles, copy buttons, tables built from divs -
# joined into one run of words, so phrases span unrelated pieces; on two labelled sites it gave no good link)
NO_LINK_BLOCKS = {"h1", "h2", "h3", "h4", "h5", "h6", "th", "inne"}
OPENERS = ("(", "[", "„", "“", '"', "«", "‘")    # a phrase never runs into a bracket or a quote...
CLOSERS = (")", "]", "”", '"', "»", "’")         # ...nor past its end
# "ChatGPT or Gemini" names two things - a partial phrase never spans a conjunction (a full page name may)
CONJUNCTIONS = {"pl": {"i", "oraz", "lub", "albo", "czy", "ani", "a"}, "en": {"and", "or", "nor"}}
# an edge word of a partial phrase must be the target's own word: it shares 5 letters with it, or differs
# only in a short ending ("linków" = "linki"), not in a longer one ("blokuje" ≠ "blokad")
STRONG, SHORT_ENDING = 5, 2


# an acronym spelled letter by letter: E-E-A-T, also with typographic hyphens
SPELLED = re.compile(r"(?<![\w-])[^\W\d_](?:[-\u2010\u2011][^\W\d_]){2,}(?![\w-])")


def words(text: str) -> list[str]:
    """Lower-cased words; an acronym spelled letter by letter is one word (E-E-A-T → eeat)."""
    text = SPELLED.sub(lambda m: re.sub(r"\W", "", m.group()), text)
    return re.findall(r"[^\W_]+", text.lower())


_STOP_LEMMAS: dict[str, set[str]] = {}


def _stop_lemmas(lang: str) -> set[str]:
    if lang not in _STOP_LEMMAS:
        ws = STOPWORDS[lang]
        _STOP_LEMMAS[lang] = {lemmatize(w, lang) for w in ws} | {fold(w) for w in ws}
    return _STOP_LEMMAS[lang]


def is_filler(word: str, lang: str = "pl") -> bool:
    return word in STOPWORDS[lang] or word.isdigit() or lemmatize(word, lang) in _stop_lemmas(lang)


def is_long_enough(word: str) -> bool:
    return len(word) > 2 or word in SHORT_TOPICS


def other_parts(token_words: list[str]) -> tuple[str, ...]:
    """Parts of a token that can stand for it when its first part says nothing: "e-mail" →
    mail, "on-page" → page, "8-yard" → yard. None for "SEO-owych" - its first part is the word."""
    if len(token_words) < 2 or (is_long_enough(token_words[0]) and not token_words[0].isdigit()):
        return ()
    return tuple(w for w in token_words[1:] if is_long_enough(w) and not w.isdigit())


@lru_cache(maxsize=100_000)
def _content_words(text: str, lang: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(lemmatize(w, lang) for w in words(text) if not is_filler(w, lang) and is_long_enough(w)))


def content_words(text: str, lang: str = "pl") -> list[str]:
    return list(_content_words(text, lang))


def detect_lang(page: dict) -> str:
    """Language version of a page: <html lang> when supported, else a /xx/ prefix in the URL, else the
    language whose function words dominate the text; "" when none applies. The declared version
    wins over the text on purpose - a page in the /pl/ version that is still in English belongs to
    the Polish version of the site and must not get links from the English one."""
    if page.get("lang") in SUPPORTED_LANGS:
        return page["lang"]
    prefix = urlsplit(page.get("url", "")).path.strip("/").split("/")[0].lower()
    if prefix in SUPPORTED_LANGS:
        return prefix
    sample = words(page.get("text", "")[:5000])
    counts = {lang: sum(w in markers for w in sample) for lang, markers in LANG_MARKERS.items()}
    lang = max(counts, key=counts.get)
    return lang if counts[lang] >= max(3, 0.03 * len(sample)) else ""


def word_key(folded: str) -> str:
    """Index key of a folded lemma/word: its first 4 letters. same_word() needs a shared prefix of at
    least 4 letters (or equal words), so two words can only match when their keys are equal."""
    return folded[:4]


def text_keys(text: str, lang: str = "pl") -> set[str]:
    return {word_key(w) for w in content_words(text, lang)}


class AnchorFinder:
    def __init__(self, pages: list[dict], archives: Collection[int] = ()):
        """archives: indices of pages that are never targets (tags, authors, dates)."""
        # words (first 5 letters) present on almost every page (site name, author byline) do not
        # distinguish any target; service keywords may appear on half the pages and must stay
        c = Counter()
        for p in pages:
            lang = p.get("lang") if p.get("lang") in STOPWORDS else "pl"
            c.update({lemmatize(w, lang)[:5] for w in words(p["text"])})
        self.common = {s for s, n in c.items() if n > COMMON_SHARE * len(pages)}
        # words from many titles (e.g. "seo", "google") do not single out one target
        t = Counter()
        for p in pages:
            lang = p.get("lang") if p.get("lang") in STOPWORDS else "pl"
            t.update({w[:5] for w in content_words(f"{p['title']} {p['h1']}", lang)})
        self.common |= {s for s, n in t.items() if n >= max(3, TITLE_SHARE * len(pages))}
        # a title or H1 shared by several pages (e.g. the brand name as H1 on every gallery page)
        # identifies none of them, so it is never used as a target name
        names = Counter()
        for p in pages:
            lang = p.get("lang") if p.get("lang") in STOPWORDS else "pl"
            names.update({self.name_key(x, lang) for x in (p["title"], p["h1"]) if x})
        self.shared_names = {k for k, n in names.items() if n >= SHARED_NAME_PAGES}
        # (language, word) → pages with the word in their title or H1
        self.in_names = Counter()
        for n, p in enumerate(pages):
            if n not in archives:
                lang = p.get("lang") if p.get("lang") in STOPWORDS else "pl"
                self.in_names.update({(lang, w) for w in content_words(f"{p['title']} {p['h1']}", lang)})
        self._profiles: dict[tuple, tuple] = {}
        self._tokens: dict[str, tuple] = {}

    @staticmethod
    def name_key(text: str, lang: str) -> tuple:
        return tuple(sorted(content_words(text, lang)))

    def profile(self, target_title: str, target_h1: str, target_url: str, lang: str = "pl") -> tuple:
        """Target keywords (title, H1, slug) - computed once per target: (keywords, names as sets of
        keyword numbers, distinctive keywords, keywords by index key, keywords that name it alone)."""
        key = (target_title, target_h1, target_url, lang)
        if key not in self._profiles:
            slug = urlsplit(target_url).path.rstrip("/").rsplit("/", 1)[-1].replace("-", " ")
            vocab: list[str] = []            # target keywords
            keyphrases: list[set[int]] = []  # title / H1 / slug as sets of indices into vocab
            for text in (target_title, target_h1, slug):
                if text is not slug and self.name_key(text, lang) in self.shared_names:
                    continue
                idx = set()
                for w in content_words(text, lang):
                    k = next((n for n, v in enumerate(vocab) if same_word(v, w, lang)), None)
                    if k is None:
                        vocab.append(w)
                        k = len(vocab) - 1
                    idx.add(k)
                if idx:
                    keyphrases.append(idx)
            distinctive = {k for k, v in enumerate(vocab) if v[:5] not in self.common}
            by_key: dict[str, list[int]] = {}
            for k, v in enumerate(vocab):
                by_key.setdefault(word_key(v), []).append(k)
            # E-E-A-T in the name of this page only is a name of its own - for a page (it has a URL),
            # not for a keyword from the user's list, which asks for at least two of its words
            spelled = {fold(w) for m in SPELLED.finditer(f"{target_title} {target_h1}") for w in words(m.group())}
            alone = {k for k, v in enumerate(vocab) if target_url and v in spelled and self.in_names[(lang, v)] == 1}
            keyphrases += [{k} for k in alone]
            self._profiles[key] = (vocab, keyphrases, distinctive, by_key, alone)
        return self._profiles[key]

    def tokens(self, text: str, lang: str = "pl") -> tuple:
        """Tokenised text, computed once per distinct (text, lang): (tokens, first word of each token
        lower-cased, its lemmatised folded form, other_parts by token number, index keys present)."""
        key = (text, lang)
        cached = self._tokens.get(key)
        if cached is None:
            tokens = re.findall(r"\S+", text)
            split = [words(t) for t in tokens]
            norm = [w[0] if w else "" for w in split]
            folded = [lemmatize(w, lang) for w in norm]
            parts = {n: tuple(lemmatize(x, lang) for x in p) for n, w in enumerate(split) if (p := other_parts(w))}
            cached = (tokens, norm, folded, parts, {word_key(f) for f in folded if f}
                      | {word_key(f) for p in parts.values() for f in p})
            self._tokens[key] = cached
        return cached

    def find_in_blocks(self, blocks: list[dict], src_title: str, target_title: str, target_h1: str,
                       target_url: str, lang: str = "pl", min_hits: int = 2) -> tuple[str, str, int] | None:
        """Best phrase across content blocks (exact before partial, earlier block first):
        (phrase, 'exact' | 'partial', block index) or None. Headings are skipped."""
        best = None
        for n, b in enumerate(blocks):
            if b["tag"] in NO_LINK_BLOCKS:
                continue
            found = self.find(b["text"], src_title, target_title, target_h1, target_url, lang, min_hits)
            if found and (best is None or (found[1] == "exact" and best[1] != "exact")):
                best = (found[0], found[1], n)
                if found[1] == "exact":
                    break
        return best

    def find(self, src_text: str, src_title: str, target_title: str, target_h1: str,
             target_url: str, lang: str = "pl", min_hits: int = 2) -> tuple[str, str] | None:
        """(phrase, 'exact' | 'partial') or None when the text has no matching phrase.
        min_hits: target words the phrase needs (2 by default; 1 only for a user's one-word keyword)."""
        vocab, keyphrases, distinctive, by_key, alone = self.profile(target_title, target_h1, target_url, lang)
        if not vocab:
            return None
        tokens, norm, folded, parts, keys = self.tokens(src_text, lang)
        # a phrase needs min_hits target words, and each can only match a word with the same key
        if (sum(len(ks) for key, ks in by_key.items() if key in keys) < min_hits
                and not any(word_key(vocab[k]) in keys for k in alone)):
            return None
        own = content_words(src_title, lang)
        weak = {k for k, v in enumerate(vocab) if v in SHORT_TOPICS and k not in distinctive}

        def match(n: int) -> tuple[int, str] | None:
            """The target word a token stands for, and the part of the token that is that word."""
            for f in (folded[n], *parts.get(n, ())):
                for k in by_key.get(word_key(f), ()):
                    if same_word(vocab[k], f, lang):
                        return k, f
            return None

        def strong(n: int) -> bool:
            """The word is the target word or a close form of it, not a Polish verb or loose stem."""
            if lang == "pl" and is_pl_verb_form(norm[n]):
                return False
            k, f = match(n)
            v = vocab[k]
            p = len(os.path.commonprefix([f, v]))
            return p >= min(STRONG, len(f), len(v)) or max(len(f), len(v)) - p <= SHORT_ENDING

        best, best_score = None, None
        for i in range(len(tokens)):
            if (is_filler(norm[i], lang) and i not in parts) or match(i) is None:
                continue
            hits: set[int] = set()
            gap, conjunction = 0, False
            for j in range(i, min(i + MAX_WORDS, len(tokens))):
                w = norm[j]
                if not w or (j > i and tokens[j].startswith(OPENERS)):
                    break
                conjunction = conjunction or (j > i and w in CONJUNCTIONS.get(lang, ()))
                found = match(j) if j in parts else None
                filler = is_filler(w, lang) and found is None
                gap = gap + 1 if filler else 0
                if gap > MAX_GAP:
                    break
                if not filler:
                    found = found or match(j)
                    if found is None:
                        break  # every content word of the phrase must come from the target
                    hits.add(found[0])
                    # a phrase describing the source page itself (e.g. "bikes" on a page about
                    # e-bikes) would cannibalise it - skip
                    about_source = all(any(same_word(vocab[h], o, lang) for o in own) for h in hits)
                    # the longest target name (title, H1 or slug) fully covered by the phrase
                    covered = max((k for k in keyphrases if k <= hits), key=len, default=set())
                    exact = bool(covered)
                    # "AI" on a site that writes about AI adds nothing to a partial phrase ("AI answers")
                    enough = len(hits if exact else hits - weak) >= min_hits or bool(hits & alone)
                    # a target's full name is specific on its own; a partial match needs a
                    # distinctive word so generic phrases are not picked up
                    # a partial phrase starts and ends on the target's own words, with no conjunction
                    clean = exact or (not conjunction and strong(i) and strong(j))
                    if enough and (exact or hits & distinctive) and not about_source and clean:
                        # longest covered name first, then no words beyond it
                        # ("Google Search Console", not "Google Search Console using")
                        extra = len(hits - covered) if exact else 0
                        score = (len(covered), -extra, len(hits & distinctive), len(hits), -(j - i))
                        if best_score is None or score > best_score:
                            best = (" ".join(tokens[i:j + 1]).strip(PUNCT), "exact" if exact else "partial")
                            best_score = score
                if tokens[j].endswith(SENTENCE_END + (",",)) or tokens[j].rstrip(".,;:!?…").endswith(CLOSERS):
                    break
        return best
