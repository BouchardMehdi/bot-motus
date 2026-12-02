from io import BytesIO, StringIO
from itertools import chain

import pytest

from motus.game import DAILY_RULES, Game, GameRules, normalize_word
from motus.lexicon import Analysis, Entry, Lexicon, SolutionFilters
from scripts.extract_loanwords import french_etymologies, inflection_bases, is_loanword, write_loanwords
from scripts.generate_dictionary import (
    SOURCE_COLUMNS,
    build_entries,
    generate,
    read_inclusions,
    read_lexique,
    remove_loanwords,
    write_dictionary,
)


@pytest.fixture
def generated_lexicon(tmp_path):
    rows = [
        ("ferme", "fermer", "VER", "", "s", "ind:pre:1,", "61", "159"),
        ("ferme", "ferme", "NOM", "f", "s", "", "78", "159"),
        ("ferme", "ferme", "NOM", "f", "s", "", "78", "159"),
        ("marche", "marcher", "VER", "", "s", "ind:pre:3", "50", "160"),
        ("mange", "manger", "VER", "", "s", "ind:pre:1", "75", "76"),
        ("jouer", "jouer", "VER", "", "p", "inf,", "214", "215"),
        ("visée", "viser", "VER", "f", "s", "par:pas:", "1", "1"),
        ("ayant", "avoir", "AUX", "e", "", "par:p", "26", "27"),
        ("chats", "chat", "NOM", "m", "p", "", "16", "16"),
        ("belle", "beau", "ADJ", "f", "s", "", "198", "226"),
        ("péché", "péché", "NOM", "m", "s", "", "1", "1"),
        ("pêche", "pêche", "NOM", "f", "s", "", "12", "12"),
        ("zloty", "zloty", "NOM", "m", "s", "", "0.05", "0.05"),
        ("radar", "radar", "NOM", "m", "s", "", "8", "8"),
        ("tiret-test", "tiret-test", "NOM", "m", "s", "", "1", "1"),
    ]
    source = StringIO("\n".join("\t".join(row) for row in chain([SOURCE_COLUMNS], rows)))
    inclusions = StringIO("# Corrections\nmarche\tmarche\tNOM\tf\ts\nLyon\tLyon\tNOM:pro\tm\ts\ncœur\tcœur\tNOM\tm\ts\n")
    entries = build_entries(chain(read_lexique(source), read_inclusions(inclusions)))
    path = tmp_path / "lexique.json.gz"
    write_dictionary(path, entries, {"radar"})
    return Lexicon.load(path), entries


def test_daily_solutions_keep_valid_uses_and_rare_words(generated_lexicon):
    lexicon, entries = generated_lexicon

    assert set(lexicon.daily_solutions()) == {"belle", "chats", "cœur", "ferme", "jouer", "pêche", "zloty"}
    ferme = next(entry for entry in entries if entry.word == "ferme")
    assert {analysis.category for analysis in ferme.analyses} == {"NOM", "VER"}
    assert ferme.frequency == 159
    assert len(ferme.analyses) == 2


def test_guess_validation_is_separate_and_uses_game_normalization(generated_lexicon):
    lexicon, _ = generated_lexicon
    validator = lexicon.validator(DAILY_RULES)

    for word in (*lexicon.daily_solutions(), "visée", "ayant", "mange", "radar"):
        assert validator(normalize_word(word, ignore_accents=True))
    assert not validator("LYON")
    assert not lexicon.validator(GameRules(10, 7))("TIRET-TEST")
    assert validator("COEUR")
    assert not lexicon.validator(GameRules(4, 7))("COEUR")
    assert lexicon.validator(GameRules(4, 7, expand_ligatures=False))("CŒUR")
    assert Game("pêche", DAILY_RULES).play("mange", is_allowed=validator).word == "MANGE"


def test_daily_validation_uses_eligible_analyses_and_loads_manual_exclusions(generated_lexicon):
    lexicon, _ = generated_lexicon
    allowed = lexicon.daily_validator()

    for word in ("BELLE", "CHATS", "COEUR", "FERME", "JOUER", "PECHE", "ZLOTY"):
        assert allowed(word)
    for word in ("VISEE", "AYANT", "MANGE", "RADAR"):
        assert not allowed(word)


def test_configurable_solutions_apply_filters_per_analysis(generated_lexicon):
    lexicon, _ = generated_lexicon
    rules = GameRules(5, None)
    filters = SolutionFilters(allow_conjugated=True, allow_plurals=False, allow_feminines=False)

    solutions = lexicon.solutions(rules, filters)

    assert {"ferme", "mange", "jouer", "pêche"}.issubset(solutions)
    assert {"visée", "ayant", "chats", "belle"}.isdisjoint(solutions)
    assert lexicon.solutions(rules, SolutionFilters(min_frequency=10, max_frequency=20)) == ("chats", "pêche")
    assert "Lyon" not in lexicon.solutions(GameRules(4, 7))
    assert "Lyon" in lexicon.solutions(GameRules(4, 7), SolutionFilters(allow_proper_nouns=True))


def test_strict_accents_keep_distinct_spellings(generated_lexicon):
    lexicon, _ = generated_lexicon
    rules = GameRules(5, 7, ignore_accents=False)

    assert {"pêche", "péché"}.issubset(lexicon.solutions(rules))
    validator = lexicon.validator(rules)
    assert validator("PÊCHE")
    assert validator("PÉCHÉ")
    assert not validator("PECHE")


def test_manual_inclusion_can_add_an_allowed_use_to_an_existing_word(generated_lexicon):
    lexicon, _ = generated_lexicon

    assert "marche" in lexicon.solutions(GameRules(6, 7))


def test_abbreviations_remain_guesses_in_all_modes():
    lexicon = Lexicon([Entry("sté", None, (Analysis("société", "ABR"),))])
    rules = GameRules(3, 7)

    assert lexicon.validator(rules)("STE")
    assert lexicon.solutions(rules, SolutionFilters(allow_proper_nouns=True, allow_conjugated=True)) == ()


def test_generator_rejects_unverified_archive(tmp_path):
    path = tmp_path / "lexique.json.gz"
    path.write_bytes(b"fichier existant")

    with pytest.raises(ValueError, match="SHA-256"):
        generate(BytesIO(b"archive modifiee"), path, tmp_path)

    assert path.read_bytes() == b"fichier existant"


@pytest.mark.parametrize(("etymology", "expected"), [
    (": De l’{{étyl|ar|fr}}.", True),
    (": Emprunté à l’{{étyl|it|fr}}.\n:* Étymon plus ancien en {{étyl|la|fr}}.", True),
    (": Emprunté au {{étyl|la|fr|item}}.", True),
    (": Du {{étyl|fro|fr}}, venant du {{étyl|la|fr}}.", False),
    (": Du {{étyl|latin populaire|fr}}.", False),
    (": {{siècle|lang=fr|XII}} Emprunté au {{étyl|la|fr|restare}}.", False),
    (": Du {{étyl|la|fr|quare}}.\n: De l’{{étyl|en|fr|car}}.", False),
])
def test_extract_loanwords_uses_french_etymologies_and_keeps_mixed_homonyms(etymology, expected):
    wikitext = (
        "== {{langue|fr}} ==\n=== {{S|étymologie}} ===\n" + etymology
        + "\n=== {{S|nom|fr}} ===\n# Définition.\n== {{langue|en}} ==\n"
        "=== {{S|étymologie}} ===\n: {{étyl|en|fr}}.\n"
    )
    assert is_loanword(french_etymologies(wikitext)) is expected


def test_filtered_lexicon_rejects_loanwords_and_their_inflections(tmp_path):
    entries = [
        Entry("pulle", 0.1, (Analysis("pulle", "NOM"),)),
        Entry("pullé", 0.1, (Analysis("puller", "VER"),)),
        Entry("bosses", 1, (Analysis("bosse", "NOM"), Analysis("boss", "NOM"))),
    ]
    filtered = remove_loanwords(entries, {"pulle", "puller", "boss"})
    assert filtered == (Entry("bosses", 1, (Analysis("bosse", "NOM"),)),)
    path = tmp_path / "lexique.json.gz"
    write_dictionary(path, filtered, set())
    lexicon = Lexicon.load(path)
    assert not lexicon.validator(DAILY_RULES)("PULLE")
    assert not lexicon.validator(GameRules(5, 7, ignore_accents=False))("PULLÉ")
    assert "pulle" not in lexicon.daily_solutions()
    assert lexicon.validator(GameRules(6, 7))("BOSSES")


def test_lexicon_keeps_common_loanwords_and_usual_names():
    entries = [
        Entry("pizza", 6, (Analysis("pizza", "NOM", frequency=4.5),)),
        Entry("pizzas", 1, (Analysis("pizza", "NOM", frequency=0.5),)),
        Entry("piano", 0.1, (Analysis("piano", "NOM", frequency=0.1),)),
        Entry("pianos", 0.1, (Analysis("piano", "NOM", frequency=0.1),)),
        Entry("fitna", 60, (Analysis("fitna", "NOM", frequency=0.003), Analysis("fitna", "NOM:pro", frequency=60))),
        Entry("pulle", 8, (Analysis("pulle", "NOM", frequency=4), Analysis("pulle", "ADJ", frequency=4))),
    ]
    filtered = remove_loanwords(entries, {"pizza", "piano", "fitna", "pulle"}, {"piano"})
    assert tuple(entry.word for entry in filtered) == ("pizza", "pizzas", "piano", "pianos")


def test_extract_loanwords_links_inflections_only_when_they_have_no_independent_definition():
    wikitext = (
        "== {{langue|fr}} ==\n=== {{S|nom|fr|flexion}} ===\n"
        "# ''Pluriel de'' [[pullover#fr|pullover]].\n"
        "#* Exemple.\n"
    )
    assert inflection_bases(wikitext) == {"pullover"}
    assert not inflection_bases(wikitext + "=== {{S|verbe|fr}} ===\n# Autre emploi.\n")


def test_extract_loanwords_preserves_lowercase_words_with_an_unrelated_proper_name(tmp_path):
    etymology = "== {{langue|fr}} ==\n=== {{S|étymologie}} ===\n: De l’{{étyl|en|fr}}.\n"
    articles = [
        ("main", etymology + "=== {{S|nom-pr|fr}} ===\n'''Main'''\n# Nom de rue."),
        ("pullover", etymology + "=== {{S|nom|fr}} ===\n'''pullover'''\n# Vêtement."),
        ("pullovers", "== {{langue|fr}} ==\n=== {{S|nom|fr|flexion}} ===\n'''pullovers'''\n# ''Pluriel de'' [[pullover]]."),
    ]
    output = tmp_path / "emprunts.txt"
    write_loanwords(articles, output)
    words = output.read_text(encoding="utf-8").splitlines()
    assert "main" not in words
    assert {"pullover", "pullovers"}.issubset(words)
