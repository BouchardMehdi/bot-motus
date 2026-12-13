"""Défi commun du samedi 14 h au lundi minuit, heure de Paris."""

import json
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time, timedelta
from math import nextafter
from secrets import choice
from sqlite3 import Row
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from aiosqlite import Connection

from . import maintenance
from .game import Attempt, Game, GameRules, GameStatus, Tile, normalize_word
from .lexicon import Lexicon, SolutionFilters
from .scoring import POSITION_SCORING_FROM, WEEKLY_WEEKEND_POINTS, position_points, ranked_standings
from .word_votes import excluded_solution_keys

if TYPE_CHECKING:
    from .daily import DailyService

PARIS = ZoneInfo("Europe/Paris")
DIFFICULTIES = ("Courant", "Intermédiaire", "Rare")
_FREQUENCIES = ((10, None), (1, nextafter(10, 0)), (None, nextafter(1, 0)))
_MIN_PROPOSALS = 25


class WeekendError(ValueError):
    """Le défi demandé est absent ou inaccessible."""


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def weekend_window(week: date) -> tuple[datetime, datetime]:
    saturday = week + timedelta(days=5)
    return (
        datetime.combine(saturday, time(14), PARIS).astimezone(UTC),
        datetime.combine(week + timedelta(days=7), time.min, PARIS).astimezone(UTC),
    )


async def weekend_keys(connection: Connection, today: date) -> set[str]:
    if today.weekday() < 5:
        return set()
    rows = await connection.execute_fetchall(
        "SELECT solution_key FROM weekend_words WHERE week=?", (week_start(today).isoformat(),),
    )
    return {row[0] for row in rows}


@dataclass(frozen=True, slots=True)
class WeekendResult:
    player_id: int
    status: GameStatus
    attempts: int
    score: int
    duration: timedelta | None
    place: int | None


async def weekend_results(
    connection: Connection, week: date, *, closed: bool, user: int | None = None,
) -> list[WeekendResult]:
    rows = await connection.execute_fetchall(
        """WITH games AS (
            SELECT game.user_id, game.status, game.score, game.finished_at, puzzle.rank_by_time,
                COALESCE(game.first_attempt_at, game.started_at) AS timer_started_at,
                (SELECT count(*) FROM weekend_attempts WHERE week=game.week AND user_id=game.user_id) AS attempts
            FROM weekend_games AS game JOIN weekend_words AS puzzle USING (week) WHERE game.week=:week
        )
        SELECT * FROM games
        WHERE (status IN ('won','lost') OR (:closed AND attempts > 0))
            AND (:user IS NULL OR user_id=:user OR status='won')""",
        {"week": week.isoformat(), "closed": closed, "user": str(user) if user is not None else None},
    )
    players = [(int(row["user_id"]), row) for row in rows]
    durations = {}
    scores = []
    for player, row in players:
        if row["status"] != GameStatus.WON:
            continue
        start, finish = row["timer_started_at"], row["finished_at"]
        duration = datetime.fromisoformat(finish) - datetime.fromisoformat(start) if start and finish else None
        durations[player] = duration
        elapsed = timedelta()
        if row["rank_by_time"]:
            elapsed = duration if duration is not None else timedelta.max
        scores.append((row["attempts"], elapsed, player))
    places = {player: rank for player, rank, _, _ in ranked_standings(scores)}
    return [
        WeekendResult(player, GameStatus(row["status"]), row["attempts"], row["score"], durations.get(player), places.get(player))
        for player, row in players if user is None or player == user
    ]


def weekend_points(week: date, result: WeekendResult) -> int:
    if week < POSITION_SCORING_FROM:
        return result.score
    return position_points(result.place, WEEKLY_WEEKEND_POINTS)


@dataclass(frozen=True, slots=True)
class WeekendRules:
    length: int
    difficulty: int
    plurals: bool
    feminine: bool
    proper: bool
    conjugated: bool

    @property
    def game(self) -> GameRules:
        base = 4 if self.length <= 4 else 5 if self.length <= 7 else 6 if self.length <= 10 else 7
        return GameRules(self.length, base + self.difficulty)

    def legacy_points(self, attempts: int) -> int:
        return max(1, self.length + 2 * self.difficulty - (attempts - 1))


@dataclass(frozen=True, slots=True)
class WeekendBoard:
    week: date
    rules: WeekendRules
    status: GameStatus
    attempts: tuple[Attempt, ...]
    closes_at: datetime
    score: int = 0
    solution: str | None = None
    protected: bool = False
    score_provisional: bool = False
    rank_by_time: bool = True


@dataclass(frozen=True, slots=True)
class WeekendRankingEntry:
    player_id: int
    rank: int
    won: bool
    tiles: tuple[tuple[Tile, ...], ...]
    duration: timedelta | None


@dataclass(frozen=True, slots=True)
class WeekendRanking:
    week: date
    rules: GameRules
    closed: bool
    entries: tuple[WeekendRankingEntry, ...]


async def weekend_ranking(connection: Connection, now: datetime, week: date | None = None) -> WeekendRanking:
    puzzles = await connection.execute_fetchall(
        """SELECT * FROM weekend_words WHERE opens_at <= ? AND (? IS NULL OR week = ?)
        ORDER BY week DESC LIMIT 1""",
        (now.astimezone(UTC).isoformat(), week.isoformat() if week else None, week.isoformat() if week else None),
    )
    if not puzzles:
        raise WeekendError("Aucun défi du week-end à classer pour cette période.")
    puzzle = puzzles[0]
    week = date.fromisoformat(puzzle["week"])
    rules = WeekendRules(**json.loads(puzzle["rules"])).game
    closed = now >= datetime.fromisoformat(puzzle["closes_at"])
    results = await weekend_results(connection, week, closed=closed)
    last_place = 1 + sum(result.place is not None for result in results)
    ordered = sorted(results, key=lambda result: (result.place or last_place, result.player_id))
    qualified = {str(result.player_id) for result in ordered}
    words: dict[str, list[str]] = defaultdict(list)
    for row in await connection.execute_fetchall(
        "SELECT user_id, word FROM weekend_attempts WHERE week = ? ORDER BY user_id, ordinal", (week.isoformat(),),
    ):
        if row["user_id"] in qualified:
            words[row["user_id"]].append(row["word"])
    entries = []
    for result in ordered:
        game = Game.restore(puzzle["solution"], rules, words[str(result.player_id)], status=result.status)
        entries.append(WeekendRankingEntry(
            result.player_id, result.place or last_place, result.status is GameStatus.WON,
            tuple(attempt.tiles for attempt in game.attempts), result.duration,
        ))
    return WeekendRanking(week, rules, closed, tuple(entries))


class WeekendService:
    def __init__(
        self, daily: "DailyService", lexicon: Lexicon, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._daily = daily
        self._database = daily.database
        self._lexicon = lexicon
        self._clock = clock

    async def current(self) -> WeekendBoard | None:
        async with self._database.transaction() as connection:
            now = self._clock().astimezone(UTC)
            puzzle = await self._current(connection, now)
            return self._preview(puzzle) if puzzle else None

    async def _current(self, connection: Connection, now: datetime) -> Row | None:
        week = week_start(now.astimezone(PARIS).date())
        opens, closes = weekend_window(week)
        if not opens <= now < closes:
            return None
        rows = await connection.execute_fetchall("SELECT * FROM weekend_words WHERE week=?", (week.isoformat(),))
        if rows:
            return rows[0]
        excluded = await excluded_solution_keys(connection)
        excluded.add(await self._daily.current_solution_key(connection, now=now))
        reserved = await connection.execute_fetchall(
            """SELECT solution_key FROM training_games WHERE status='in_progress'
            UNION SELECT solution_key FROM duels WHERE status='running' AND expires_at > ?""", (now.isoformat(),),
        )
        excluded.update(normalize_word(row[0], ignore_accents=True) for row in reserved)
        flags = tuple(choice((False, True)) for _ in range(4))
        lengths = [
            length for length in self._lexicon.word_lengths()
            if length >= 3 and self._lexicon.proposal_count(GameRules(length, None)) >= _MIN_PROPOSALS
        ]
        pools: dict[int, list[tuple[WeekendRules, tuple[str, ...]]]] = {}
        for difficulty, (min_frequency, max_frequency) in enumerate(_FREQUENCIES):
            filters = SolutionFilters(
                allow_plurals=flags[0], allow_feminines=flags[1], allow_proper_nouns=flags[2],
                allow_conjugated=flags[3], min_frequency=min_frequency, max_frequency=max_frequency,
            )
            for length in lengths:
                rules = WeekendRules(length, difficulty, *flags)
                candidates = tuple(
                    word for word in self._lexicon.solutions(rules.game, filters)
                    if rules.game.key(word) not in excluded
                )
                if candidates:
                    pools.setdefault(length, []).append((rules, candidates))
        if not pools:
            raise WeekendError("Aucune solution n’est disponible pour le défi du week-end.")
        options = pools[choice(tuple(pools))]
        rules, candidates = choice([option for option in options if len(option[1]) >= 3] or options)
        word = choice(candidates)
        saved, = await connection.execute_fetchall(
            """INSERT INTO weekend_words (week, solution, solution_key, rules, opens_at, closes_at)
            VALUES (?,?,?,?,?,?) RETURNING *""",
            (week.isoformat(), word, rules.game.key(word), json.dumps(asdict(rules)), opens.isoformat(), closes.isoformat()),
        )
        return saved

    @staticmethod
    def _preview(puzzle: Row) -> WeekendBoard:
        return WeekendBoard(
            date.fromisoformat(puzzle["week"]), WeekendRules(**json.loads(puzzle["rules"])),
            GameStatus.IN_PROGRESS, (), datetime.fromisoformat(puzzle["closes_at"]),
            rank_by_time=bool(puzzle["rank_by_time"]),
        )

    async def open(self, user: int, *, previous: bool = False, expected: date | None = None) -> WeekendBoard:
        async with self._database.transaction() as connection:
            now = self._clock().astimezone(UTC)
            current = await self._current(connection, now)
            puzzle = None if previous else current
            if expected is not None and (puzzle is None or puzzle["week"] != expected.isoformat()):
                raise WeekendError("Ce défi est terminé. Utilise `/weekend` pour retrouver ta grille.")
            if puzzle is None:
                rows = await connection.execute_fetchall(
                    """SELECT puzzle.* FROM weekend_words AS puzzle JOIN weekend_games AS game USING (week)
                    WHERE game.user_id=? AND puzzle.closes_at<=? ORDER BY puzzle.week DESC LIMIT 1""",
                    (str(user), now.isoformat()),
                )
                if not rows:
                    raise WeekendError("Le défi ouvre le samedi à 14 h, heure de Paris. Aucun ancien défi à afficher.")
                puzzle = rows[0]
            keys = (puzzle["week"], str(user))
            game = await self._game_row(connection, keys)
            if game is None:
                if await maintenance.is_active(connection, maintenance.Mode.WEEKEND):
                    raise WeekendError(maintenance.message(maintenance.Mode.WEEKEND))
                game, = await connection.execute_fetchall(
                    """INSERT INTO weekend_games(week,user_id,status,started_at)
                    VALUES (?,?,'in_progress',?) RETURNING *""", (*keys, now.isoformat()),
                )
            return await self._board(connection, puzzle, game, now)

    @staticmethod
    async def _game_row(connection: Connection, keys: tuple[str, str]) -> Row | None:
        rows = await connection.execute_fetchall("SELECT * FROM weekend_games WHERE week=? AND user_id=?", keys)
        return rows[0] if rows else None

    async def board(self, user: int, week: date) -> WeekendBoard:
        async with self._database.transaction() as connection:
            now = self._clock().astimezone(UTC)
            puzzle = await connection.execute_fetchall("SELECT * FROM weekend_words WHERE week=?", (week.isoformat(),))
            game = await self._game_row(connection, (week.isoformat(), str(user)))
            if not puzzle or game is None:
                raise WeekendError("Cette partie est indisponible.")
            return await self._board(connection, puzzle[0], game, now)

    async def play(
        self, user: int, week: date, word: str, *, seen: int, guild_id: int | None = None, channel_id: int | None = None,
    ) -> WeekendBoard:
        async with self._database.transaction() as connection:
            now = self._clock().astimezone(UTC)
            puzzle = await self._current(connection, now)
            if puzzle is None or puzzle["week"] != week.isoformat():
                raise WeekendError("Ce défi est terminé. Relance `/weekend` pour voir ton résultat.")
            keys = (puzzle["week"], str(user))
            record = await self._game_row(connection, keys)
            if record is None or record["status"] != GameStatus.IN_PROGRESS:
                raise WeekendError("Cette partie est terminée ou indisponible.")
            game = await self._game(connection, puzzle, record, GameStatus.IN_PROGRESS)
            if len(game.attempts) != seen:
                raise WeekendError("La grille a changé. Relance `/weekend` pour la reprendre.")
            rules = WeekendRules(**json.loads(puzzle["rules"]))
            validator = self._lexicon.validator(rules.game)
            attempt = game.play(word, is_allowed=lambda key: key == puzzle["solution_key"] or validator(key))
            await connection.execute("INSERT INTO weekend_attempts VALUES (?,?,?,?)", (*keys, seen + 1, attempt.word))
            score = rules.legacy_points(seen + 1) if week < POSITION_SCORING_FROM and game.status is GameStatus.WON else 0
            finished = game.status is not GameStatus.IN_PROGRESS
            timestamp = now.isoformat()
            updated, = await connection.execute_fetchall(
                """UPDATE weekend_games SET status=?, score=?, finished_at=?, first_attempt_at=COALESCE(first_attempt_at, ?)
                WHERE week=? AND user_id=? RETURNING *""",
                (game.status.value, score, timestamp if finished else None, timestamp if seen == 0 else None, *keys),
            )
            if seen == 0 or finished:
                await connection.execute(
                    """INSERT OR IGNORE INTO weekend_ranking_posts (week, guild_id, channel_id)
                    SELECT ?, guild_id, channel_id FROM motus_panels""", (keys[0],),
                )
                if guild_id is not None and channel_id is not None:
                    await connection.execute(
                        "INSERT OR IGNORE INTO weekend_ranking_posts (week, guild_id, channel_id) VALUES (?, ?, ?)",
                        (keys[0], str(guild_id), str(channel_id)),
                    )
            if finished:
                await connection.execute("UPDATE weekend_ranking_posts SET revision = revision + 1 WHERE week = ?", (keys[0],))
            return await self._board(connection, puzzle, updated, now)

    @staticmethod
    async def _game(connection: Connection, puzzle: Row, record: Row, status: GameStatus) -> Game:
        rows = await connection.execute_fetchall(
            "SELECT word FROM weekend_attempts WHERE week=? AND user_id=? ORDER BY ordinal",
            (puzzle["week"], record["user_id"]),
        )
        rules = WeekendRules(**json.loads(puzzle["rules"]))
        return Game.restore(puzzle["solution"], rules.game, [row[0] for row in rows], status=status)

    async def _board(self, connection: Connection, puzzle: Row, record: Row, now: datetime) -> WeekendBoard:
        preview = self._preview(puzzle)
        status = GameStatus(record["status"])
        closed = now >= preview.closes_at
        if closed and status is GameStatus.IN_PROGRESS:
            status = GameStatus.EXPIRED
            await connection.execute("UPDATE weekend_games SET status='expired' WHERE week=? AND user_id=?",
                                     (puzzle["week"], record["user_id"]))
        protected = False
        if closed:
            today = now.astimezone(PARIS).date()
            keys = await weekend_keys(connection, today)
            keys.add(await self._daily.current_solution_key(connection, now=now))
            protected = puzzle["solution_key"] in keys
        attempts = () if protected else (await self._game(connection, puzzle, record, status)).attempts
        solution = puzzle["solution"].upper() if not protected and (closed or status is GameStatus.WON) else None
        score = record["score"]
        ranked_win = preview.week >= POSITION_SCORING_FROM and status is GameStatus.WON
        if ranked_win:
            result, = await weekend_results(connection, preview.week, closed=closed, user=int(record["user_id"]))
            score = weekend_points(preview.week, result)
        return WeekendBoard(
            preview.week, preview.rules, status, attempts, preview.closes_at, score, solution, protected,
            score_provisional=ranked_win and not closed, rank_by_time=preview.rank_by_time,
        )
