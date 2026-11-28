"""Règles et état d’une partie de Motus."""

import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum


class Tile(StrEnum):
    CORRECT = "correct"
    PRESENT = "present"
    ABSENT = "absent"


class GameStatus(StrEnum):
    IN_PROGRESS = "in_progress"
    WON = "won"
    LOST = "lost"
    ABANDONED = "abandoned"
    EXPIRED = "expired"


class InvalidWordError(ValueError):
    """Le mot ne respecte pas les règles de saisie ou le lexique."""


class GameFinishedError(ValueError):
    """La partie est déjà terminée."""


@dataclass(frozen=True, slots=True)
class GameRules:
    word_length: int
    max_attempts: int | None
    ignore_accents: bool = True
    expand_ligatures: bool = True

    def __post_init__(self) -> None:
        if self.word_length < 1:
            raise ValueError("La longueur du mot doit être positive.")
        if self.max_attempts is not None and self.max_attempts < 1:
            raise ValueError("Le nombre d’essais doit être positif ou illimité.")

    def key(self, word: str) -> str:
        return normalize_word(word, ignore_accents=self.ignore_accents, expand_ligatures=self.expand_ligatures)


DAILY_RULES = GameRules(word_length=5, max_attempts=7)


@dataclass(frozen=True, slots=True)
class Attempt:
    word: str
    tiles: tuple[Tile, ...]


_LIGATURES = str.maketrans({"œ": "oe", "Œ": "OE", "æ": "ae", "Æ": "AE"})


def normalize_word(word: str, *, ignore_accents: bool, expand_ligatures: bool = True) -> str:
    """Produit la clé commune au lexique et au moteur de jeu."""
    word = word.strip().upper()
    if expand_ligatures:
        word = word.translate(_LIGATURES)
    if ignore_accents:
        word = "".join(
            letter
            for letter in unicodedata.normalize("NFD", word)
            if not unicodedata.category(letter).startswith("M")
        )
    return unicodedata.normalize("NFC", word)


def best_letter_tiles(attempts: Iterable[Attempt], *, ignore_accents: bool) -> dict[str, Tile]:
    priority = {None: 0, Tile.ABSENT: 1, Tile.PRESENT: 2, Tile.CORRECT: 3}
    best: dict[str, Tile] = {}
    for attempt in attempts:
        # Les essais récents sont déjà dépliés. Les anciens gardent une case par ligature.
        letters = normalize_word(attempt.word, ignore_accents=ignore_accents, expand_ligatures=False)
        for letter, tile in zip(letters, attempt.tiles, strict=True):
            if priority[tile] > priority[best.get(letter)]:
                best[letter] = tile
    return best


def _evaluate(solution: str, guess: str) -> tuple[Tile, ...]:
    tiles = [Tile.ABSENT] * len(solution)
    unmatched = Counter()

    for index, (expected, proposed) in enumerate(zip(solution, guess, strict=True)):
        if expected == proposed:
            tiles[index] = Tile.CORRECT
        else:
            unmatched[expected] += 1

    for index, letter in enumerate(guess):
        if tiles[index] is Tile.ABSENT and unmatched[letter] > 0:
            tiles[index] = Tile.PRESENT
            unmatched[letter] -= 1

    return tuple(tiles)


def status_after_attempt(rules: GameRules, attempt: Attempt, count: int) -> GameStatus:
    if all(tile is Tile.CORRECT for tile in attempt.tiles):
        return GameStatus.WON
    if rules.max_attempts is not None and count >= rules.max_attempts:
        return GameStatus.LOST
    return GameStatus.IN_PROGRESS


class Game:
    def __init__(self, solution: str, rules: GameRules) -> None:
        self._rules = rules
        _, self._solution = self._parse_word(solution)
        self._attempts: list[Attempt] = []
        self._status = GameStatus.IN_PROGRESS

    @property
    def rules(self) -> GameRules:
        return self._rules

    @property
    def status(self) -> GameStatus:
        return self._status

    @property
    def attempts(self) -> tuple[Attempt, ...]:
        return tuple(self._attempts)

    @property
    def attempts_remaining(self) -> int | None:
        if self.rules.max_attempts is None:
            return None
        return self.rules.max_attempts - len(self._attempts)

    def play(self, word: str, *, is_allowed: Callable[[str], bool]) -> Attempt:
        self._require_in_progress()
        attempt = self.evaluate(word, is_allowed=is_allowed)
        self._attempts.append(attempt)
        self._status = status_after_attempt(self.rules, attempt, len(self._attempts))
        return attempt

    def evaluate(self, word: str, *, is_allowed: Callable[[str], bool]) -> Attempt:
        """Évalue une proposition avec les règles du moteur, sans modifier l’état."""
        display_word, key = self._parse_word(word)
        if not is_allowed(key):
            raise InvalidWordError("Ce mot ne figure pas dans le dictionnaire des propositions.")

        return Attempt(display_word, _evaluate(self._solution, key))

    def abandon(self) -> None:
        self._require_in_progress()
        self._status = GameStatus.ABANDONED

    def expire(self) -> None:
        self._require_in_progress()
        self._status = GameStatus.EXPIRED

    @classmethod
    def restore(
        cls, solution: str, rules: GameRules, words: Iterable[str], *, status: GameStatus
    ) -> "Game":
        """Rejoue les propositions déjà validées dans leur ordre d’origine."""
        game = cls(solution, rules)
        for word in words:
            game.play(word, is_allowed=lambda _: True)

        if status is GameStatus.ABANDONED:
            game.abandon()
        elif status is GameStatus.EXPIRED:
            game.expire()
        if game.status is not status:
            raise ValueError("Le statut enregistré ne correspond pas aux essais.")

        return game

    def _require_in_progress(self) -> None:
        if self.status is not GameStatus.IN_PROGRESS:
            raise GameFinishedError("Cette partie est déjà terminée.")

    def _parse_word(self, word: str) -> tuple[str, str]:
        original = unicodedata.normalize("NFC", word.strip())
        if self.rules.expand_ligatures:
            original = original.translate(_LIGATURES)
        display_word = normalize_word(original, ignore_accents=False, expand_ligatures=False)
        key = self.rules.key(display_word)
        length = self.rules.word_length
        if len(original) != length or len(key) != length or not original.isalpha():
            raise InvalidWordError(f"Le mot doit contenir exactement {length} lettres.")
        return display_word, key
