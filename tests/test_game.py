import pytest

from motus.game import (
    DAILY_RULES,
    Game,
    GameFinishedError,
    GameRules,
    GameStatus,
    InvalidWordError,
    Tile,
    normalize_word,
)


def test_repeated_letters_use_correct_positions_first():
    game = Game("POMME", DAILY_RULES)

    attempt = game.play("MÊMES", is_allowed={"MEMES"}.__contains__)

    assert attempt.word == "MÊMES"
    assert attempt.tiles == (Tile.PRESENT, Tile.PRESENT, Tile.CORRECT, Tile.ABSENT, Tile.ABSENT)
    assert game.attempts_remaining == 6
    assert game.status is GameStatus.IN_PROGRESS


@pytest.mark.parametrize(
    ("ignore_accents", "expected_key"),
    [(True, "ECAILLE"), (False, "ÉCAILLE")],
)
def test_normalization_handles_unicode_and_case(ignore_accents, expected_key):
    assert normalize_word(" e\u0301caille ", ignore_accents=ignore_accents) == expected_key
    assert normalize_word("cœur", ignore_accents=ignore_accents) == "COEUR"
    assert normalize_word("tænia", ignore_accents=ignore_accents) == "TAENIA"


@pytest.mark.parametrize("spelling", ["cœur", "coeur"])
def test_ligature_uses_two_cells_in_new_games(spelling):
    game = Game("cœur", DAILY_RULES)
    attempt = game.play(spelling, is_allowed={"COEUR"}.__contains__)

    assert attempt.word == "COEUR"
    assert attempt.tiles == (Tile.CORRECT,) * 5
    with pytest.raises(InvalidWordError):
        Game("cœur", GameRules(4, 7))


def test_restore_keeps_the_four_cells_of_a_legacy_game():
    rules = GameRules(4, 7, expand_ligatures=False)
    game = Game.restore("cœur", rules, ["CŒUR"], status=GameStatus.WON)
    assert game.attempts[0].tiles == (Tile.CORRECT,) * 4


def test_daily_ignores_accents_and_accepts_win_on_last_attempt():
    game = Game("PÊCHE", DAILY_RULES)
    is_allowed = {"TABLE", "PECHE"}.__contains__

    for _ in range(6):
        game.play("TABLE", is_allowed=is_allowed)
    attempt = game.play("peche", is_allowed=is_allowed)

    assert attempt.tiles == (Tile.CORRECT,) * 5
    assert game.status is GameStatus.WON
    assert game.attempts_remaining == 0
    with pytest.raises(GameFinishedError):
        game.play("TABLE", is_allowed=is_allowed)


def test_strict_mode_distinguishes_accented_letters():
    game = Game("PÊCHE", GameRules(5, 7, ignore_accents=False))
    is_allowed = {"PECHE", "PÊCHE"}.__contains__

    attempt = game.play("PECHE", is_allowed=is_allowed)

    assert attempt.tiles == (Tile.CORRECT, Tile.ABSENT, Tile.CORRECT, Tile.CORRECT, Tile.CORRECT)
    assert game.status is GameStatus.IN_PROGRESS
    assert game.play("pe\u0302che", is_allowed=is_allowed).word == "PÊCHE"
    assert game.status is GameStatus.WON


@pytest.mark.parametrize("word", ["MOT", "MOT-1", "ßETA", "ZZZZZ", ""])
def test_invalid_guess_does_not_consume_an_attempt(word):
    game = Game("ROUTE", DAILY_RULES)

    with pytest.raises(InvalidWordError):
        game.play(word, is_allowed={"ROUTE", "SSETA"}.__contains__)

    assert game.attempts == ()
    assert game.attempts_remaining == 7
    assert game.status is GameStatus.IN_PROGRESS


def test_daily_loss_is_final_after_seven_guesses():
    game = Game("ROUTE", DAILY_RULES)
    is_allowed = {"TABLE", "ROUTE"}.__contains__

    for _ in range(7):
        game.play("TABLE", is_allowed=is_allowed)

    assert len(game.attempts) == 7
    assert game.status is GameStatus.LOST
    assert game.attempts_remaining == 0
    with pytest.raises(GameFinishedError):
        game.play("ROUTE", is_allowed=is_allowed)


def test_training_allows_unlimited_attempts_at_another_word_length():
    game = Game("ORANGE", GameRules(word_length=6, max_attempts=None))
    is_allowed = {"PATATE", "ORANGE"}.__contains__

    for _ in range(12):
        game.play("PATATE", is_allowed=is_allowed)

    assert len(game.attempts) == 12
    assert game.attempts_remaining is None
    assert game.status is GameStatus.IN_PROGRESS
    game.play("ORANGE", is_allowed=is_allowed)
    assert game.status is GameStatus.WON


@pytest.mark.parametrize(
    ("close_game", "status"),
    [(Game.abandon, GameStatus.ABANDONED), (Game.expire, GameStatus.EXPIRED)],
)
def test_game_cannot_continue_after_abandonment_or_expiry(close_game, status):
    game = Game("ROUTE", DAILY_RULES)
    game.play("TABLE", is_allowed={"TABLE"}.__contains__)

    close_game(game)

    assert game.status is status
    assert len(game.attempts) == 1
    with pytest.raises(GameFinishedError):
        game.play("ROUTE", is_allowed={"ROUTE"}.__contains__)


@pytest.mark.parametrize("status", [GameStatus.IN_PROGRESS, GameStatus.ABANDONED, GameStatus.EXPIRED])
def test_restore_previous_attempts_without_current_dictionary(status):
    game = Game.restore("ROUTE", DAILY_RULES, ["TABLE"], status=status)

    assert game.status is status
    assert game.attempts[0].word == "TABLE"
    assert game.attempts[0].tiles == (Tile.PRESENT, Tile.ABSENT, Tile.ABSENT, Tile.ABSENT, Tile.CORRECT)

    if status is GameStatus.IN_PROGRESS:
        game.play("ROUTE", is_allowed={"ROUTE"}.__contains__)
        assert game.status is GameStatus.WON


def test_restore_detects_inconsistent_saved_status():
    with pytest.raises(ValueError, match="statut enregistré"):
        Game.restore("ROUTE", DAILY_RULES, ["TABLE"], status=GameStatus.WON)


@pytest.mark.parametrize(("length", "attempts"), [(0, 7), (5, 0), (5, -1)])
def test_game_rules_reject_invalid_limits(length, attempts):
    with pytest.raises(ValueError):
        GameRules(word_length=length, max_attempts=attempts)
