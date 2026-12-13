"""Lexique local des propositions et des solutions de Motus."""

import gzip
import json
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from .game import DAILY_RULES, GameRules, normalize_word

DEFAULT_LEXICON_PATH = Path(__file__).resolve().parents[1] / "words" / "lexique.json.gz"
DAILY_EXCLUSIONS_PATH = DEFAULT_LEXICON_PATH.with_name("exclusions-quotidien.txt")
LEXICON_FORMAT = 1
_COMMON_CATEGORIES = {"NOM", "ADJ", "ADV", "PRO", "PRE", "CON", "ART", "ONO"}
_CONJUGATED_MOODS = {"ind", "sub", "cnd", "imp", "conj"}


@dataclass(frozen=True, slots=True)
class Analysis:
    lemma: str
    category: str
    gender: str = ""
    number: str = ""
    verb_forms: tuple[str, ...] = ()
    frequency: float | None = None

    @property
    def is_conjugated(self) -> bool:
        return any(form.split(":", 1)[0] in _CONJUGATED_MOODS for form in self.verb_forms)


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

    def accepts_frequency(self, frequency: float | None) -> bool:
        if self.min_frequency is not None and (frequency is None or frequency < self.min_frequency):
            return False
        if self.max_frequency is not None and (frequency is None or frequency > self.max_frequency):
            return False
        return True

    def accepts_analysis(self, word: str, analysis: Analysis) -> bool:
        if analysis.category in {"VER", "AUX"}:
            return "inf" in analysis.verb_forms or (self.allow_conjugated and analysis.is_conjugated)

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
    ) -> None:
        self._entries: dict[tuple[int, bool], list[Entry]] = defaultdict(list)
        self._guess_keys: dict[tuple[int, bool, bool], set[str]] = defaultdict(set)
        self._excluded = {normalize_word(word, ignore_accents=True, expand_ligatures=False) for word in exclusions}
        self._daily_excluded = {normalize_word(word, ignore_accents=True) for word in daily_exclusions}
        self.add_entries(entries)

    def add_entries(self, entries: Iterable[Entry]) -> None:
        for entry in entries:
            for expand_ligatures in (False, True):
                length = len(normalize_word(entry.word, ignore_accents=False, expand_ligatures=expand_ligatures))
                self._entries[length, expand_ligatures].append(entry)
                for ignore_accents in (False, True):
                    key = normalize_word(entry.word, ignore_accents=ignore_accents, expand_ligatures=expand_ligatures)
                    self._guess_keys[len(key), ignore_accents, expand_ligatures].add(key)
        for attribute in ("_prefix_index", "_daily_proposals", "daily_solution_map"):
            self.__dict__.pop(attribute, None)

    def contains(self, word: str) -> bool:
        key = normalize_word(word, ignore_accents=True)
        return key in self._guess_keys.get((len(key), True, True), ())

    def analyses_for(self, word: str) -> Iterator[Analysis]:
        """Retrouve les usages pour une graphie telle qu’elle est reconnue en jeu."""
        key = normalize_word(word, ignore_accents=True)
        if not self.contains(key):
            return
        for entry in self._entries.get((len(key), True), ()):
            if normalize_word(entry.word, ignore_accents=True) == key:
                yield from entry.analyses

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
        return cls(entries, exclusions=document["exclusions"], daily_exclusions=read_exclusions(DAILY_EXCLUSIONS_PATH))

    def validator(self, rules: GameRules) -> Callable[[str], bool]:
        """Renvoie le validateur de clés normalisées attendu par Game.play."""
        return self._proposals(rules).__contains__

    def proposal_count(self, rules: GameRules) -> int:
        """Compte les propositions distinctes acceptées par le validateur."""
        return len(self._proposals(rules))

    def _proposals(self, rules: GameRules) -> set[str]:
        return self._guess_keys.get((rules.word_length, rules.ignore_accents, rules.expand_ligatures), set())

    def word_lengths(self) -> tuple[int, ...]:
        return tuple(sorted(length for length, expanded in self._entries if expanded))

    @cached_property
    def _prefix_index(self) -> list[tuple[str, str]]:
        return sorted({
            (normalize_word(entry.word, ignore_accents=True), entry.word)
            for (_, expanded), entries in self._entries.items() if expanded
            for entry in entries if entry.word.isalpha()
        })

    def prefix_words(
        self, prefix: str, *, lengths: Collection[int] | None = None, daily: bool = False,
    ) -> Iterator[str]:
        """Retrouve les graphies du lexique par préfixe, avec les règles du quotidien si demandé."""
        key = normalize_word(prefix, ignore_accents=True)
        if not key.isalpha():
            return
        validator = self.daily_validator() if daily else None
        index = self._prefix_index
        start = bisect_left(index, (key, ""))
        for position in range(start, len(index)):
            normalized, word = index[position]
            if not normalized.startswith(key):
                break
            if (lengths is None or len(normalized) in lengths) and (validator is None or validator(normalized)):
                yield word

    def daily_solutions(self) -> tuple[str, ...]:
        return tuple(
            word for word in self.solutions(DAILY_RULES, _DAILY_FILTERS)
            if normalize_word(word, ignore_accents=True) not in self._daily_excluded
        )

    @cached_property
    def daily_solution_map(self) -> dict[str, str]:
        return {DAILY_RULES.key(word): word for word in self.daily_solutions()}

    @cached_property
    def _daily_proposals(self) -> dict[bool, set[str]]:
        return {expand: {
            normalize_word(entry.word, ignore_accents=True, expand_ligatures=expand)
            for entry in self._entries.get((DAILY_RULES.word_length, expand), ())
            if normalize_word(entry.word, ignore_accents=True) not in self._daily_excluded
            and any(_DAILY_FILTERS.accepts_analysis(entry.word, analysis) for analysis in entry.analyses)
        } for expand in (False, True)}

    def daily_validator(self, *, expand_ligatures: bool = True) -> Callable[[str], bool]:
        """Accepte les clés dont au moins un usage convient au mot du jour."""
        return self._daily_proposals[expand_ligatures].__contains__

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


def read_exclusions(path: Path, *, expand_ligatures: bool = True) -> set[str]:
    return {
        normalize_word(line, ignore_accents=True, expand_ligatures=expand_ligatures)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }


def _spelling_order(entry: Entry) -> tuple[float, str]:
    frequency = entry.frequency if entry.frequency is not None else -1.0
    return -frequency, entry.word
