"""Lexique local des propositions et des solutions de Motus."""

import gzip
import json
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from .game import DAILY_RULES, GameRules, normalize_word

DEFAULT_LEXICON_PATH = Path(__file__).resolve().parents[1] / "words" / "lexique.json.gz"
DAILY_EXCLUSIONS_PATH = DEFAULT_LEXICON_PATH.with_name("exclusions-quotidien.txt")
PREFIXES_PATH = DEFAULT_LEXICON_PATH.with_name("prefixes.txt")
LEXICON_FORMAT = 1
_COMMON_CATEGORIES = {"NOM", "ADJ", "ADV", "PRO", "PRE", "CON", "ART", "ONO"}
_CONJUGATED_MOODS = {"ind", "sub", "cnd", "imp"}


@dataclass(frozen=True, slots=True)
class Analysis:
    lemma: str
    category: str
    gender: str = ""
    number: str = ""
    verb_forms: tuple[str, ...] = ()
    frequency: float | None = None


@dataclass(frozen=True, slots=True)
class Entry:
    word: str
    frequency: float | None
    analyses: tuple[Analysis, ...]


@dataclass(frozen=True, slots=True)
class SolutionFilters:
    allow_conjugated: bool = False
    allow_plurals: bool = True
    allow_feminines: bool = True
    allow_proper_nouns: bool = False
    min_frequency: float | None = None
    max_frequency: float | None = None
    allow_prefixes: bool = False

    def accepts_frequency(self, frequency: float | None) -> bool:
        if self.min_frequency is not None and (frequency is None or frequency < self.min_frequency):
            return False
        if self.max_frequency is not None and (frequency is None or frequency > self.max_frequency):
            return False
        return True

    def accepts_analysis(self, word: str, analysis: Analysis) -> bool:
        if analysis.category == "PREF":
            return self.allow_prefixes
        if analysis.category in {"VER", "AUX"}:
            return "inf" in analysis.verb_forms or (
                self.allow_conjugated
                and any(form.split(":", 1)[0] in _CONJUGATED_MOODS for form in analysis.verb_forms)
            )

        if analysis.category == "NOM:pro" and not self.allow_proper_nouns:
            return False
        if analysis.category.split(":", 1)[0] not in _COMMON_CATEGORIES:
            return False
        if not self.allow_plurals and analysis.number == "p":
            return False
        if not self.allow_feminines and analysis.gender == "f" and word != analysis.lemma:
            return False
        return True


_DAILY_FILTERS = SolutionFilters(
    allow_conjugated=False, allow_plurals=True, allow_feminines=True, allow_proper_nouns=False,
)


class Lexicon:
    def __init__(
        self, entries: Iterable[Entry], *, exclusions: Iterable[str] = (), daily_exclusions: Iterable[str] = (),
        prefixes: Iterable[str] = (),
    ) -> None:
        self._entries: dict[tuple[int, bool], list[Entry]] = defaultdict(list)
        self._guess_keys: dict[tuple[int, bool, bool], set[str]] = defaultdict(set)
        self._prefix_keys: dict[tuple[int, bool, bool], set[str]] = defaultdict(set)
        prefixes = {normalize_word(word, ignore_accents=False) for word in prefixes}
        self._excluded = {normalize_word(word, ignore_accents=True, expand_ligatures=False) for word in exclusions}
        self._daily_excluded = {normalize_word(word, ignore_accents=True) for word in daily_exclusions}
        for entry in entries:
            if normalize_word(entry.word, ignore_accents=False) in prefixes:
                entry = Entry(entry.word, entry.frequency, (Analysis(entry.word, "PREF"),))
            keys = self._prefix_keys if entry.analyses and all(a.category == "PREF" for a in entry.analyses) else self._guess_keys
            for expand_ligatures in (False, True):
                length = len(normalize_word(entry.word, ignore_accents=False, expand_ligatures=expand_ligatures))
                self._entries[length, expand_ligatures].append(entry)
                for ignore_accents in (False, True):
                    key = normalize_word(entry.word, ignore_accents=ignore_accents, expand_ligatures=expand_ligatures)
                    keys[len(key), ignore_accents, expand_ligatures].add(key)

    @classmethod
    def load(cls, path: Path = DEFAULT_LEXICON_PATH) -> "Lexicon":
        """Charge le fichier généré au démarrage pour jouer hors ligne."""
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            document = json.load(stream)

        if document.get("format") != LEXICON_FORMAT:
            raise ValueError("Le format du lexique est incompatible. Régénère le dictionnaire.")

        entries = (
            Entry(
                word=record["word"],
                frequency=record["frequency"],
                analyses=tuple(
                    Analysis(lemma, category, gender, number, tuple(forms), frequency)
                    for lemma, category, gender, number, forms, frequency in record["analyses"]
                ),
            )
            for records in document["entries"].values()
            for record in records
        )
        return cls(entries, exclusions=document["exclusions"], daily_exclusions=read_exclusions(DAILY_EXCLUSIONS_PATH),
                   prefixes=read_exclusions(PREFIXES_PATH, ignore_accents=False))

    def validator(self, rules: GameRules, *, allow_prefixes: bool = False) -> Callable[[str], bool]:
        """Renvoie le validateur de clés normalisées attendu par Game.play."""
        index = (rules.word_length, rules.ignore_accents, rules.expand_ligatures)
        guesses = self._guess_keys.get(index, set())
        if allow_prefixes:
            prefixes = self._prefix_keys.get(index, set())
            return lambda key: key in guesses or key in prefixes
        return guesses.__contains__

    def daily_solutions(self) -> tuple[str, ...]:
        return tuple(
            word for word in self.solutions(DAILY_RULES, _DAILY_FILTERS)
            if normalize_word(word, ignore_accents=True) not in self._daily_excluded
        )

    def daily_validator(self, *, expand_ligatures: bool = True) -> Callable[[str], bool]:
        """Accepte les clés dont au moins un usage convient au mot du jour."""
        return {
            normalize_word(entry.word, ignore_accents=True, expand_ligatures=expand_ligatures)
            for entry in self._entries.get((DAILY_RULES.word_length, expand_ligatures), ())
            if normalize_word(entry.word, ignore_accents=True) not in self._daily_excluded
            and any(_DAILY_FILTERS.accepts_analysis(entry.word, analysis) for analysis in entry.analyses)
        }.__contains__

    def solutions(self, rules: GameRules, filters: SolutionFilters = SolutionFilters()) -> tuple[str, ...]:
        """Fournit une graphie éligible par clé selon les règles de la partie."""
        eligible: dict[str, Entry] = {}
        for entry in self._entries.get((rules.word_length, rules.expand_ligatures), ()):
            if normalize_word(entry.word, ignore_accents=True, expand_ligatures=False) in self._excluded:
                continue
            if not filters.accepts_frequency(entry.frequency):
                continue
            if not any(filters.accepts_analysis(entry.word, analysis) for analysis in entry.analyses):
                continue

            key = rules.key(entry.word)
            current = eligible.get(key)
            if current is None or _spelling_order(entry) < _spelling_order(current):
                eligible[key] = entry

        return tuple(eligible[key].word for key in sorted(eligible))


def read_exclusions(path: Path, *, expand_ligatures: bool = True, ignore_accents: bool = True) -> set[str]:
    return {
        normalize_word(line, ignore_accents=ignore_accents, expand_ligatures=expand_ligatures)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }


def _spelling_order(entry: Entry) -> tuple[float, str]:
    frequency = entry.frequency if entry.frequency is not None else -1.0
    return -frequency, entry.word
