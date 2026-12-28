from internal_linking.anchors import AnchorFinder, content_words, same_word

from conftest import page


def test_same_word_matches_inflection_only():
    assert same_word("konsultacja", "konsultacji")
    assert same_word("wymiana", "wymianie")
    assert same_word("wizyta", "wizytach")
    assert not same_word("kontakt", "kontrolom")
    assert not same_word("realizacje", "realne")
    assert not same_word("mikroiglowa", "mikrobiomu")


def test_content_words_drop_fillers_and_numbers():
    assert content_words("Kompletny poradnik: audyt SEO w 2026 roku") == ["audyt", "seo"]


def test_exact_match_in_inflected_form(site):
    finder = AnchorFinder(site)
    found = finder.find("Po wymianie opon zimowych warto sprawdzić koła.", "Ustawienie geometrii kół",
                        "Wymiana opon zimowych", "Wymiana opon zimowych", "https://example.pl/wymiana-opon/")
    assert found == ("wymianie opon zimowych", "exact")


def test_single_word_is_never_an_anchor(site):
    finder = AnchorFinder(site)
    assert finder.find("Masz pytania? Kontakt przez formularz.", "Remonty mieszkań",
                       "Kontakt", "Kontakt", "https://example.pl/kontakt/") is None


def test_phrase_about_the_source_page_is_skipped(site):
    finder = AnchorFinder(site)
    # the phrase names the source page's own topic - linking it away would cannibalise
    assert finder.find("Serwis klimatyzacji samochodowej robimy od ręki.", "Serwis klimatyzacji samochodowej",
                       "Klimatyzacja samochodowa serwis", "", "https://example.pl/inna/") is None


def test_phrase_never_spans_an_existing_link(site):
    finder = AnchorFinder(site)
    # "wymianę" sits before an existing link (¶) - the phrase may only use the text after it
    found = finder.find("Oferujemy wymianę ¶ opon zimowych", "Remonty mieszkań", "Wymiana opon zimowych",
                        "", "https://example.pl/wymiana-opon/")
    assert found == ("opon zimowych", "partial")


def test_exact_phrase_has_no_extra_words(site):
    finder = AnchorFinder(site)
    found = finder.find("Sprawdź to w Google Search Console używając raportu.", "Remonty mieszkań",
                        "Google Search Console (GSC) - jak używać", "Google Search Console",
                        "https://example.pl/google-search-console/")
    assert found == ("Google Search Console", "exact")


def test_headings_are_never_used(site):
    finder = AnchorFinder(site)
    blocks = [{"tag": "h2", "text": "Wymiana opon zimowych"},
              {"tag": "p", "text": "Zadbaj o wymianę opon zimowych przed sezonem."}]
    phrase, kind, index = finder.find_in_blocks(blocks, "Remonty mieszkań", "Wymiana opon zimowych", "",
                                                "https://example.pl/wymiana-opon/")
    assert (phrase, kind, index) == ("wymianę opon zimowych", "exact", 1)


def test_english_inflection_and_fillers():
    pages = [{"url": f"https://example.com/{i}/", "title": t, "h1": t, "lang": "en",
              "text": "We renovate flats and houses across the city. " * 30}
             for i, t in enumerate(["Home", "Bathroom renovation", "Kitchen renovation", "Contact"])]
    finder = AnchorFinder(pages)
    found = finder.find("We finished two bathroom renovations this month.", "Home",
                        "Bathroom renovation", "", "https://example.com/bathroom-renovation/", "en")
    assert found == ("bathroom renovations", "exact")
    # "the ultimate guide" is filler, never a keyword
    assert content_words("The ultimate guide to bathroom renovation", "en") == ["bathroom", "renovation"]


def test_language_is_detected_from_text_when_html_lang_is_missing():
    from internal_linking.anchors import detect_lang
    assert detect_lang({"lang": "", "text": "The best way to plan the renovation of your bathroom is to start "
                                            "with the layout and the budget for tiles and fittings."}) == "en"
    assert detect_lang({"lang": "", "text": "Remont łazienki warto zacząć od projektu i budżetu na płytki, "
                                            "armaturę oraz robociznę, a potem wybrać wykonawcę."}) == "pl"
    assert detect_lang({"lang": "de", "text": "Die Renovierung des Badezimmers beginnt mit der Planung."}) == ""


# phrases cut wrong on a labelled run of a real blog - the good link was there, the phrase was not
def test_a_phrase_stops_at_a_bracket(site):
    finder = AnchorFinder(site)
    found = finder.find("Poprawne indeksowanie strony (czy Google widzi podstrony) sprawdzisz w raporcie.",
                        "Google Search Console", "Indeksowanie strony w Google", "Indeksowanie strony w Google",
                        "https://example.pl/indeksowanie-strony-w-google/")
    assert found == ("indeksowanie strony", "partial")
    assert finder.find("To jest SEO (Search Engine Optimization) w praktyce.", "Strona o czymś",
                       "Nagłówki H1 w SEO i Search", "", "https://example.pl/naglowki/") is None


def test_a_partial_phrase_never_spans_a_conjunction(site):
    finder = AnchorFinder(site)
    assert finder.find("Monitoruj zapytania w narzędziach takich jak ChatGPT czy Gemini regularnie.", "AEO kontra SEO",
                       "Pozycjonowanie w AI: ChatGPT i Gemini dla firm", "", "https://example.pl/ai-lokalne/") is None
    # a full page name may contain one
    found = finder.find("Robimy też remonty i wykończenia wnętrz od podstaw.", "Strona o firmie",
                        "Remonty i wykończenia", "", "https://example.pl/remonty-i-wykonczenia/")
    assert found == ("remonty i wykończenia", "exact")


def test_a_partial_phrase_ends_on_the_targets_own_word_not_a_shared_stem(site):
    finder = AnchorFinder(site)
    found = finder.find("Plik robots.txt blokuje jedynie wejście robota na stronę.", "Indeksowanie",
                        "Co to jest plik robots.txt? Poradnik sprawdzania blokad", "",
                        "https://example.pl/robots-txt/")
    assert found == ("Plik robots.txt", "partial")
    assert finder.find("Wizyta zaczyna się od analizy skóry.", "Stymulatory tkankowe",
                       "Zacznij od początku - pierwsza wizyta", "", "https://example.pl/pierwsza-wizyta/") is None


def test_text_outside_blocks_is_never_a_link_source(site):
    finder = AnchorFinder(site)
    blocks = [{"tag": "inne", "text": "Opinie: Anna K Wymiana opon zimowych Kasia W Rekonsultacja"}]
    assert finder.find_in_blocks(blocks, "Realizacje", "Wymiana opon zimowych", "Wymiana opon zimowych",
                                 "https://example.pl/wymiana-opon/") is None


def find(site, text, title, url="https://example.pl/cel/"):
    return AnchorFinder(site + [page(url, title, "Opis usługi.")]).find(text, "Blog", title, title, url)


def test_a_hyphenated_word_counts_by_the_part_that_means_something(site):
    assert find(site, "Dobry e-mail marketing daje zwrot.", "E-mail marketing") == ("e-mail marketing", "exact")
    assert find(site, "Robimy pozycjonowanie e-commerce od lat.", "Pozycjonowanie e-commerce") == ("pozycjonowanie e-commerce", "exact")
    assert find(site, "Zacznij od optymalizacji on-page strony.", "Optymalizacja on-page") == ("optymalizacji on-page", "exact")
    # the first part is the word: "SEO-owych" is SEO; a number in front is still skipped, as before
    assert find(site, "Lista działań SEO-owych dla firm.", "Działania SEO") == ("działań SEO-owych", "exact")
    assert find(site, "Wynajem 8-jardowego kontenera na gruz.", "Wynajem kontenera") == ("Wynajem 8-jardowego kontenera", "exact")
    # another word behind the hyphen does not match
    assert find(site, "Nasz e-booki marketing opisuje.", "E-mail marketing") is None


def test_two_letter_topics_count_as_words(site):
    assert content_words("Audyt AI i UX dla np. HR") == ["audyt", "ai", "ux", "hr"]
    assert find(site, "Zamów audyt AI w tym miesiącu.", "Audyt AI") == ("audyt AI", "exact")


def test_ai_on_a_site_about_ai_does_not_make_a_generic_phrase_a_link(site):
    pages = site + [page(f"https://example.pl/ai{n}/", f"{name} AI", "Tekst o AI.")
                    for n, name in enumerate(["Modele", "Agenci", "Szkolenia", "Odpowiedzi wyszukiwarek"])]
    finder = AnchorFinder(pages)
    target = pages[-1]
    assert finder.find("Coraz częściej odpowiedzi AI są błędne.", "Blog", target["title"], target["h1"], target["url"]) is None
    assert finder.find("Sprawdź szkolenia AI w firmie.", "Blog", "Szkolenia AI", "Szkolenia AI", "https://example.pl/ai2/") \
        == ("szkolenia AI", "exact")  # the whole name is still a link text


EEAT = "Wytyczne E-E-A-T: jak budować autorytet"


def test_an_acronym_spelled_letter_by_letter_is_one_word(site):
    assert content_words("Kryteria E-E-A-T") == content_words("Kryteria EEAT") == ["kryterium", "eeat"]
    assert content_words("Kryteria E\u2011E\u2011A\u2011T") == ["kryterium", "eeat"]  # typographic hyphens too
    assert content_words("Testy A-B, 2-3 kroki, e-mail, krok-po-kroku") == ["test", "mail"]  # kroki -> krok (filler)


def test_an_acronym_only_one_page_is_named_after_is_a_link_text_alone(site):
    assert find(site, "Google ocenia sygnały E-E-A-T (doświadczenie).", EEAT) == ("E-E-A-T", "exact")
    assert find(site, "Kto spełnia wymogi EEAT, zyskuje.", EEAT) == ("EEAT", "exact")
    assert find(site, "Autorytet buduje się latami.", EEAT) is None                      # its other words still need company
    assert find(site, "Zimowych opon nie wymieniamy.", "Zimowych porad kilka") is None   # and so does an ordinary word


def test_an_acronym_in_the_names_of_two_pages_names_neither(site):
    second = page("https://example.pl/audyt-eeat/", "Audyt E-E-A-T", "Opis audytu.")
    assert find(site + [second], "Google ocenia sygnały E-E-A-T.", EEAT) is None
    assert find(site + [second], "Zamów audyt E-E-A-T już dziś.", "Audyt E-E-A-T") == ("audyt E-E-A-T", "exact")
    # a tag page is never a target, so it takes nothing away
    finder = AnchorFinder(site + [second, page("https://example.pl/cel/", EEAT, "Opis.")], archives={len(site)})
    assert finder.find("Google ocenia sygnały E-E-A-T.", "Blog", EEAT, EEAT, "https://example.pl/cel/") == ("E-E-A-T", "exact")


def test_a_page_about_the_acronym_does_not_give_the_link_away(site):
    finder = AnchorFinder(site + [page("https://example.pl/cel/", EEAT, "Opis.")])
    assert finder.find("Sygnały E-E-A-T w praktyce.", "E-E-A-T dla sklepów", EEAT, EEAT, "https://example.pl/cel/") is None


def test_non_polish_diacritics_stay_intact_in_words_and_anchors(site):
    assert content_words("Serwis Škoda i podróż do München oraz Straße") == [
        "serwis", "skoda", "podroz", "munchen", "strasse"
    ]
    assert find(site, "Odwiedź nasz serwis Škoda w centrum.", "Serwis Škoda") == ("serwis Škoda", "exact")
    assert find(site, "Planujesz podróż do München jesienią?", "Podróż do München") == ("podróż do München", "exact")


def test_polish_stem_alternations_and_short_words_match(site):
    from internal_linking.lemma import lemmatize

    for forms in (
        ("pies", "psa", "psów"),
        ("dzień", "dnia", "dni"),
        ("ręka", "ręce", "rąk"),
        ("błąd", "błędy", "błędów"),
        ("światło", "świetle"),
        ("węgiel", "węgla"),
        ("dom", "domu", "domów", "domach"),
        ("bot", "boty", "botów"),
        ("cena", "ceny", "cenach"),
        ("okno", "oknem", "okien"),
        ("las", "lesie"),
        ("praga", "pradze"),
    ):
        lemmas = {lemmatize(w, "pl") for w in forms}
        assert len(lemmas) == 1, (forms, lemmas)

    assert find(site, "Przeczytaj nasz poradnik o opiece psa i codziennej diecie.", "Opieka pies") == ("opiece psa", "exact")
    assert find(site, "Wykonujemy instalacje w domach od lat.", "Instalacje dom") == ("instalacje w domach", "exact")
    assert find(site, "Unikaj błędów konfiguracji na produkcji.", "Błąd konfiguracji") == ("błędów konfiguracji", "exact")
    assert find(site, "Wykonujemy remonty w Pradze szybko.", "Remonty Praga") == ("remonty w Pradze", "exact")


def test_english_irregular_and_short_inflections_match():
    pages = [{"url": f"https://example.com/{i}/", "title": t, "h1": t, "lang": "en",
              "text": "Practical advice for homeowners and businesses across regions. " * 30}
             for i, t in enumerate(["Home", "City transport", "Child safety", "Tax planning", "Kitchen knives"])]
    finder = AnchorFinder(pages)
    assert finder.find("Modern cities improve transport networks every year.", "Home",
                       "City transport", "", "https://example.com/1/", "en") is None
    assert finder.find("Public transport in large cities is growing fast.", "Home",
                       "Large city transport", "", "https://example.com/1/", "en") == ("transport in large cities", "exact")
    assert finder.find("Explore city guides for major cities.", "Home",
                       "Major city", "", "https://example.com/1/", "en") == ("major cities", "exact")
    assert finder.find("We teach children safety basics at school.", "Home",
                       "Child safety", "", "https://example.com/2/", "en") == ("children safety", "exact")
    assert finder.find("Annual planning of taxes saves money.", "Home",
                       "Tax planning", "", "https://example.com/3/", "en") == ("planning of taxes", "exact")
    assert finder.find("Sharpening kitchen knife blades properly.", "Home",
                       "Kitchen knives", "", "https://example.com/4/", "en") == ("kitchen knife", "exact")


def test_distinct_dictionary_lemmas_and_polish_verbs_do_not_false_match(site):
    from internal_linking.lemma import lemmatize

    assert not same_word(lemmatize("wyszukiwania", "pl"), lemmatize("wyszukiwarkach", "pl"), "pl")
    assert not same_word(lemmatize("blokuje", "pl"), lemmatize("blokad", "pl"), "pl")
    assert not same_word(lemmatize("konto", "pl"), lemmatize("kontra", "pl"), "pl")
    assert same_word(lemmatize("indeksowania", "pl"), lemmatize("indeksowanie", "pl"), "pl")
    assert same_word(lemmatize("linki", "pl"), lemmatize("linków", "pl"), "pl")
    assert same_word(lemmatize("wytyczne", "pl"), lemmatize("wytycznych", "pl"), "pl")
