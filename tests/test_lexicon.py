from io import BytesIO, StringIO
from itertools import chain

import pytest

from motus.game import DAILY_RULES, Game, GameRules, normalize_word
from motus.lexicon import Analysis, Entry, Lexicon, SolutionFilters
from scripts.generate_dictionary import (
    SOURCE_COLUMNS,
    build_entries,
    generate,
    read_inclusions,
    read_lexique,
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


def test_prefixes_are_opt_in_and_autonomous_homographs_stay_eligible():
    lexicon = Lexicon([
        Entry("nippo", 1, (Analysis("nippo", "ADV"),)),
        Entry("infra", 1, (Analysis("infra", "PREF"), Analysis("infra", "ADV"))),
    ], prefixes=("nippo",))

    assert lexicon.daily_solutions() == ("infra",)
    assert not lexicon.daily_validator()("NIPPO")
    assert lexicon.daily_validator()("INFRA")
    assert not lexicon.validator(DAILY_RULES)("NIPPO")
    assert lexicon.validator(DAILY_RULES, allow_prefixes=True)("NIPPO")
    assert lexicon.solutions(DAILY_RULES, SolutionFilters(allow_prefixes=True)) == ("infra", "nippo")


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
