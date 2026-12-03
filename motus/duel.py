"""Gestion persistante des salons et des parties de duel."""

import json
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, time, timedelta
from enum import StrEnum
from secrets import choice
from sqlite3 import Row

from aiosqlite import Connection

from .daily import PARIS, DailyService
from .game import DAILY_RULES, Attempt, Game, GameRules, GameStatus, Tile, best_letter_tiles, normalize_word, status_after_attempt
from .lexicon import Lexicon
from .word_votes import excluded_solution_keys
from .weekend import weekend_keys
from .training import PAGE_SIZE, Difficulty, TrainingOptions
from . import announcement_health, maintenance

LOBBY_TIMEOUT = timedelta(minutes=15)
MAX_PLAYERS = 20


class DuelStatus(StrEnum):
    WAITING = "waiting"
    RUNNING = "running"
    FINISHED = "finished"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class DuelError(ValueError):
    """Une action est indisponible pour ce duel."""


class DuelGridProtected(DuelError):
    """La grille contient des indices sur le mot du jour en cours."""


@dataclass(frozen=True, slots=True)
class DuelOptions:
    words: TrainingOptions = TrainingOptions()
    minutes: int = 5
    capacity: int = 10

    def __post_init__(self) -> None:
        if not 1 <= self.minutes <= 30:
            raise DuelError("Choisis une durée de 1 à 30 minutes.")
        if not 2 <= self.capacity <= MAX_PLAYERS:
            raise DuelError(f"Choisis entre 2 et {MAX_PLAYERS} joueurs.")


@dataclass(frozen=True, slots=True)
class DuelPlayer:
    user_id: int
    status: GameStatus
    count: int
    finished_at: datetime | None
    rank: int | None
    best_correct: int = 0
    best_present: int = 0
    share_hidden_attempts: int | None = None
    sharing_configured: bool = False


@dataclass(frozen=True, slots=True)
class DuelPanel:
    number: int
    guild_id: int
    channel_id: int
    message_id: int | None
    owner_id: int
    status: DuelStatus
    options: DuelOptions
    players: tuple[DuelPlayer, ...]
    expires_at: datetime
    started_at: datetime | None
    revision: int
    solution: str | None = None
    time_elapsed: bool = False
    rematch_of: int | None = None


@dataclass(frozen=True, slots=True)
class DuelEntry:
    number: int
    channel_id: int
    message_id: int | None
    status: DuelStatus


@dataclass(frozen=True, slots=True)
class DuelGrid:
    number: int
    guild_id: int
    player: DuelPlayer
    words: TrainingOptions
    status: DuelStatus
    expires_at: datetime
    attempts: tuple[Attempt | None, ...]
    page: int
    keyboard: dict[str, Tile] | None = None

    @property
    def last_page(self) -> int:
        return max(0, (self.player.count - 1) // PAGE_SIZE)


@dataclass(frozen=True, slots=True)
class DuelTiming:
    options: DuelOptions
    average: float
    best: float


@dataclass(frozen=True, slots=True)
class DuelStats:
    wins: int = 0
    losses: int = 0
    abandoned: int = 0
    podiums: int = 0
    average_attempts: float | None = None
    timings: tuple[DuelTiming, ...] = ()

    @property
    def played(self) -> int:
        return self.wins + self.losses + self.abandoned


class DuelService:
    def __init__(self, daily: DailyService, lexicon: Lexicon, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._daily = daily
        self._database = daily.database
        self._lexicon = lexicon
        self._clock = clock

    def _now(self) -> datetime:
        return self._clock().astimezone(UTC)

    async def create(self, guild: int, channel: int, owner: int) -> DuelPanel:
        async with self._database.transaction() as connection:
            if await maintenance.is_active(connection, maintenance.Mode.DUEL):
                raise DuelError(maintenance.message(maintenance.Mode.DUEL))
            now = self._now()
            await self._expire_due(connection, now)
            return await self._create_lobby(connection, guild, channel, owner, DuelOptions(), now)

    async def rematch(self, guild: int, number: int, user: int) -> DuelPanel:
        async with self._database.transaction() as connection:
            now = self._now()
            await self._expire_due(connection, now)
            original = await self._duel(connection, guild, number, now)
            if original["status"] != DuelStatus.FINISHED:
                raise DuelError("La revanche est disponible après la fin du duel.")
            if not await self._is_participant(connection, number, user):
                raise DuelError("Seuls les participants du duel peuvent jouer la revanche.")
            pending = await connection.execute_fetchall(
                "SELECT * FROM duels WHERE rematch_of = ? AND status IN ('waiting', 'running')", (number,),
            )
            if pending:
                row = pending[0]
                await self._join_lobby(connection, row, user, now)
                updated, = await connection.execute_fetchall("SELECT * FROM duels WHERE id = ?", (row["id"],))
                return await self._panel(connection, updated, now)
            if await maintenance.is_active(connection, maintenance.Mode.DUEL):
                raise DuelError(maintenance.message(maintenance.Mode.DUEL))
            options = _options(original)
            if not await self._solutions(connection, options, now, previous=original["solution_key"]):
                raise DuelError("Aucun autre mot n’est disponible pour une revanche avec ces réglages.")
            return await self._create_lobby(
                connection, guild, int(original["channel_id"]), user, options, now, rematch_of=number,
            )

    async def _create_lobby(
        self, connection: Connection, guild: int, channel: int, owner: int, options: DuelOptions, now: datetime,
        *, rematch_of: int | None = None,
    ) -> DuelPanel:
        existing = await connection.execute_fetchall(
            "SELECT id FROM duels WHERE guild_id = ? AND owner_id = ? AND status = 'waiting'", (str(guild), str(owner)),
        )
        if existing:
            raise DuelError(f"Tu as déjà un salon d’attente (duel #{existing[0]['id']}).")
        row, = await connection.execute_fetchall(
            """INSERT INTO duels (guild_id, channel_id, owner_id, status, options, expires_at, rematch_of)
            VALUES (?, ?, ?, 'waiting', ?, ?, ?) RETURNING *""",
            (str(guild), str(channel), str(owner), json.dumps(asdict(options)),
             (now + LOBBY_TIMEOUT).isoformat(), rematch_of),
        )
        await connection.execute("INSERT INTO duel_players (duel_id, user_id) VALUES (?, ?)", (row["id"], str(owner)))
        return await self._panel(connection, row, now)

    async def panel(self, guild: int, number: int) -> DuelPanel:
        async with self._database.transaction() as connection:
            now = self._now()
            row = await self._duel(connection, guild, number, now)
            return await self._panel(connection, row, now)

    async def available_in(self, guild: int, channel: int, user: int) -> tuple[DuelEntry, ...]:
        async with self._database.connect() as connection:
            rows = await connection.execute_fetchall(
                """SELECT duel.id, duel.channel_id, duel.message_id, duel.status
                FROM duels AS duel
                LEFT JOIN duel_players AS player ON player.duel_id = duel.id AND player.user_id = ?
                WHERE duel.guild_id = ? AND duel.expires_at > ? AND duel.status IN ('waiting', 'running')
                    AND (player.user_id IS NOT NULL OR (
                        duel.status = 'waiting' AND duel.channel_id = ? AND duel.message_id IS NOT NULL
                        AND (duel.rematch_of IS NULL OR EXISTS (
                            SELECT 1 FROM duel_players AS previous WHERE previous.duel_id = duel.rematch_of
                            AND previous.user_id = ?
                        ))
                    ))
                ORDER BY duel.status = 'running' DESC, duel.id DESC""",
                (str(user), str(guild), self._now().isoformat(), str(channel), str(user)),
            )
        return tuple(DuelEntry(row["id"], int(row["channel_id"]), int(row["message_id"]) if row["message_id"] else None,
                               DuelStatus(row["status"])) for row in rows)

    async def attach_message(self, guild: int, number: int, owner: int, channel: int, message: int) -> None:
        async with self._database.transaction() as connection:
            row = await self._duel(connection, guild, number, self._now())
            _require_owner(row, owner)
            if row["rematch_of"] is not None and row["message_id"] == str(message):
                return
            if row["message_id"] is not None:
                raise DuelError("Ce duel a déjà un message de salon.")
            await connection.execute(
                "UPDATE duels SET channel_id = ?, message_id = ?, published_revision = 0 WHERE id = ?",
                (str(channel), str(message), number),
            )

    async def forget_message(self, number: int, message: int) -> None:
        async with self._database.transaction() as connection:
            await connection.execute("UPDATE duels SET message_id = NULL WHERE id = ? AND message_id = ?", (number, str(message)))

    async def published(self, number: int, message: int, revision: int, *, reveal_later: bool = False) -> None:
        reveal_at = None
        if reveal_later:
            tomorrow = self._now().astimezone(PARIS).date() + timedelta(days=1)
            reveal_at = datetime.combine(tomorrow, time.min, PARIS).astimezone(UTC).isoformat()
        async with self._database.transaction() as connection:
            await connection.execute(
                "UPDATE duels SET published_revision = MAX(published_revision, ?), reveal_after = ? WHERE id = ? AND message_id = ?",
                (revision, reveal_at, number, str(message)),
            )

    async def pending_panels(self) -> list[tuple[int, int]]:
        async with self._database.transaction() as connection:
            now = self._now()
            await self._expire_due(connection, now)
            rows = await connection.execute_fetchall(
                """SELECT guild_id, id FROM duels WHERE message_id IS NOT NULL
                AND (revision > published_revision OR reveal_after <= ?) ORDER BY id""", (now.isoformat(),),
            )
        return [(int(row["guild_id"]), row["id"]) for row in rows]

    async def pending_announcements(self) -> list[tuple[int, int]]:
        async with self._database.connect() as connection:
            rows = await connection.execute_fetchall(
                "SELECT guild_id, id FROM duels WHERE announcement_pending = 1 ORDER BY id",
            )
        return [(int(row["guild_id"]), row["id"]) for row in rows]

    async def announcement_failed(self, number: int, channel: int, status: int) -> None:
        await announcement_health.failed(self._database, "duel", channel, str(number), status)
        if status < 500 and status != 429:
            await self.mark_announced(number, delivered=False)

    async def mark_announced(self, number: int, *, delivered: bool = True) -> None:
        async with self._database.transaction() as connection:
            rows = await connection.execute_fetchall(
                "UPDATE duels SET announcement_pending = 0 WHERE id = ? RETURNING channel_id", (number,),
            )
            if rows and delivered:
                await announcement_health.recovered(connection, "duel", rows[0]["channel_id"], str(number))

    async def stats(self, user: int) -> DuelStats:
        async with self._database.connect() as connection:
            rows = await connection.execute_fetchall(
                """SELECT duel.options, duel.started_at, player.status, player.finished_at, player.rank, player.attempt_count
                FROM duel_players AS player JOIN duels AS duel ON player.duel_id = duel.id
                WHERE player.user_id = ? AND duel.status = 'finished' ORDER BY duel.finished_at DESC""", (str(user),),
            )
        wins = podiums = abandoned = 0
        times: dict[DuelOptions, list[float]] = defaultdict(list)
        for row in rows:
            if row["status"] == GameStatus.ABANDONED:
                abandoned += 1
            if row["status"] == GameStatus.WON:
                wins += row["rank"] == 1
                podiums += row["rank"] <= 3
                duration = datetime.fromisoformat(row["finished_at"]) - datetime.fromisoformat(row["started_at"])
                times[_options(row)].append(duration.total_seconds())
        timings = tuple(DuelTiming(options, sum(seconds) / len(seconds), min(seconds)) for options, seconds in times.items())
        average = sum(row["attempt_count"] for row in rows) / len(rows) if rows else None
        return DuelStats(wins, len(rows) - wins - abandoned, abandoned, podiums, average, timings)

    async def join(self, guild: int, number: int, user: int) -> None:
        async with self._database.transaction() as connection:
            now = self._now()
            row = await self._duel(connection, guild, number, now)
            await self._join_lobby(connection, row, user, now)

    @staticmethod
    async def _is_participant(connection: Connection, number: int, user: int) -> bool:
        return bool(await connection.execute_fetchall(
            "SELECT 1 FROM duel_players WHERE duel_id = ? AND user_id = ?", (number, str(user)),
        ))

    async def _join_lobby(self, connection: Connection, row: Row, user: int, now: datetime) -> None:
        _require_waiting(row)
        if row["rematch_of"] is not None and not await self._is_participant(connection, row["rematch_of"], user):
            raise DuelError("Seuls les participants du duel peuvent jouer la revanche.")
        players = await self._players(connection, row["id"])
        if any(player.user_id == user for player in players):
            return
        if len(players) >= _options(row).capacity:
            raise DuelError("Le salon est complet.")
        await connection.execute("INSERT INTO duel_players (duel_id, user_id) VALUES (?, ?)", (row["id"], str(user)))
        await self._touch_lobby(connection, row["id"], now)

    async def leave(self, guild: int, number: int, user: int) -> None:
        async with self._database.transaction() as connection:
            now = self._now()
            row = await self._duel(connection, guild, number, now)
            _require_waiting(row)
            if int(row["owner_id"]) == user:
                raise DuelError("Tu as créé ce salon. Utilise « Annuler » pour le fermer.")
            async with connection.execute("DELETE FROM duel_players WHERE duel_id = ? AND user_id = ?", (number, str(user))) as cursor:
                if cursor.rowcount:
                    await self._touch_lobby(connection, number, now)

    async def configure(self, guild: int, number: int, user: int, options: DuelOptions, *, revision: int) -> None:
        async with self._database.transaction() as connection:
            now = self._now()
            row = await self._duel(connection, guild, number, now)
            _require_waiting(row)
            _require_owner(row, user)
            if row["rematch_of"] is not None:
                raise DuelError("La revanche reprend les réglages du duel précédent.")
            if row["revision"] != revision:
                raise DuelError("Le salon a changé. Rouvre le formulaire de configuration.")
            if len(await self._players(connection, number)) > options.capacity:
                raise DuelError("La capacité doit couvrir les joueurs déjà inscrits.")
            if not await self._solutions(connection, options, now):
                raise DuelError("Aucun mot disponible avec ces réglages. Élargis les critères de sélection.")
            await connection.execute("UPDATE duels SET options = ? WHERE id = ?", (json.dumps(asdict(options)), number))
            await self._touch_lobby(connection, number, now)

    async def start(self, guild: int, number: int, user: int) -> None:
        async with self._database.transaction() as connection:
            now = self._now()
            row = await self._duel(connection, guild, number, now)
            _require_waiting(row)
            _require_owner(row, user)
            if await maintenance.is_active(connection, maintenance.Mode.DUEL):
                raise DuelError(maintenance.message(maintenance.Mode.DUEL))
            if len(await self._players(connection, number)) < 2:
                raise DuelError("Il faut au moins deux joueurs pour lancer le duel.")
            options = _options(row)
            previous = None
            if row["rematch_of"] is None:
                words = replace(options.words, rules=replace(options.words.rules, expand_ligatures=True))
                options = replace(options, words=words)
            else:
                original = await self._duel(connection, guild, row["rematch_of"], now)
                previous = original["solution_key"]
            solutions = await self._solutions(connection, options, now, previous=previous)
            if not solutions:
                if previous is not None:
                    raise DuelError("Aucun autre mot n’est disponible pour une revanche avec ces réglages.")
                raise DuelError("Aucun mot disponible avec ces réglages. Élargis les critères de sélection.")
            solution = choice(solutions)
            started = self._now()
            await connection.execute(
                """UPDATE duels SET status = 'running', solution = ?, solution_key = ?, started_at = ?, expires_at = ?,
                options = ?, revision = revision + 1 WHERE id = ?""",
                (solution, normalize_word(solution, ignore_accents=True), started.isoformat(),
                 (started + timedelta(minutes=options.minutes)).isoformat(), json.dumps(asdict(options)), number),
            )

    async def cancel(self, guild: int, number: int, user: int) -> None:
        async with self._database.transaction() as connection:
            now = self._now()
            row = await self._duel(connection, guild, number, now)
            _require_waiting(row)
            _require_owner(row, user)
            await self._finish(connection, number, DuelStatus.CANCELLED, now)

    async def grid(self, guild: int, number: int, user: int, *, page: int = 0, target: int | None = None) -> DuelGrid:
        async with self._database.transaction() as connection:
            now = self._now()
            row = await self._duel(connection, guild, number, now)
            if target is not None and row["status"] != DuelStatus.FINISHED:
                raise DuelError("Les autres grilles sont disponibles après la fin du duel.")
            if row["started_at"] is None:
                raise DuelError("Ce duel n’a pas démarré.")
            player = await self._player(connection, number, user if target is None else target)
            shared = target is not None and target != user
            if shared and player.share_hidden_attempts is None:
                raise DuelError("Ce joueur garde sa grille privée.")
            return await self._grid(
                connection, row, player, now, page=page,
                hidden_attempts=(player.share_hidden_attempts or 0) if shared else 0, shared=shared,
            )

    async def sharing_preference(self, user: int) -> int | None:
        async with self._database.connect() as connection:
            rows = await connection.execute_fetchall(
                "SELECT hidden_attempts FROM duel_sharing_preferences WHERE user_id = ?", (str(user),),
            )
        return rows[0]["hidden_attempts"] if rows else None

    async def set_sharing_preference(self, user: int, hidden_attempts: int | None, *, first_only: bool = False) -> None:
        if hidden_attempts is not None and not 0 <= hidden_attempts <= 2**53 - 1:
            raise DuelError("Choisis un nombre d’essais à masquer valide.")
        async with self._database.transaction() as connection:
            await connection.execute(
                """INSERT INTO duel_sharing_preferences (user_id, hidden_attempts) VALUES (?, ?)
                ON CONFLICT (user_id) DO UPDATE SET hidden_attempts = excluded.hidden_attempts
                WHERE NOT ?""",
                (str(user), hidden_attempts, first_only),
            )

    async def play(
        self, guild: int, number: int, user: int, word: str, *, seen: int, submitted_at: datetime | None = None,
    ) -> DuelGrid:
        async with self._database.transaction() as connection:
            now = self._now()
            row = await self._duel(connection, guild, number, now)
            player = await self._player(connection, number, user)
            _require_playable(row, player, seen)
            if await self._protected(connection, row, now):
                raise DuelError("La grille est momentanément indisponible.")
            rules = _options(row).words.rules
            validator = self._lexicon.validator(rules)
            key = rules.key(row["solution"])
            attempt = Game(row["solution"], rules).evaluate(word, is_allowed=lambda value: value == key or validator(value))
            count = seen + 1
            status = status_after_attempt(rules, attempt, count)
            played_at = now
            if submitted_at is not None:
                started = datetime.fromisoformat(row["started_at"])
                played_at = min(now, max(started, submitted_at.astimezone(UTC)))
            await connection.execute(
                "INSERT INTO duel_attempts (duel_id, user_id, ordinal, word, tiles, submitted_at) VALUES (?, ?, ?, ?, ?, ?)",
                (number, str(user), count, attempt.word, ",".join(attempt.tiles), played_at.isoformat()),
            )
            updated = await self._update_player(connection, row, player, status, now, attempt=attempt, submitted_at=played_at)
            return await self._grid(connection, updated, await self._player(connection, number, user), now)

    async def abandon(self, guild: int, number: int, user: int) -> None:
        async with self._database.transaction() as connection:
            now = self._now()
            row = await self._duel(connection, guild, number, now)
            player = await self._player(connection, number, user)
            _require_playable(row, player, player.count)
            await self._update_player(connection, row, player, GameStatus.ABANDONED, now)

    async def _update_player(
        self, connection: Connection, row: Row, player: DuelPlayer, status: GameStatus, now: datetime,
        *, attempt: Attempt | None = None, submitted_at: datetime | None = None,
    ) -> Row:
        number = row["id"]
        finished_at = (submitted_at or now).isoformat() if status is not GameStatus.IN_PROGRESS else None
        count = player.count
        best = (player.best_correct, player.best_present)
        if attempt is not None:
            count += 1
            best = max(best, (attempt.tiles.count(Tile.CORRECT), attempt.tiles.count(Tile.PRESENT)))
        await connection.execute(
            """UPDATE duel_players SET status = ?, attempt_count = ?, finished_at = ?, best_correct = ?, best_present = ?
            WHERE duel_id = ? AND user_id = ?""",
            (status.value, count, finished_at, *best, number, str(player.user_id)),
        )
        if status is not GameStatus.IN_PROGRESS:
            if any(player.status is GameStatus.IN_PROGRESS for player in await self._players(connection, number)):
                await connection.execute("UPDATE duels SET revision = revision + 1 WHERE id = ?", (number,))
            else:
                await self._finish(connection, number, DuelStatus.FINISHED, now)
            row = await self._duel(connection, int(row["guild_id"]), number, now)
        return row

    async def _solutions(
        self, connection: Connection, options: DuelOptions, now: datetime, *, previous: str | None = None,
    ) -> tuple[str, ...]:
        daily_key = await self._daily.current_solution_key(connection, now=now)
        excluded = await excluded_solution_keys(connection)
        excluded.add(daily_key)
        excluded.update(await weekend_keys(connection, now.astimezone(PARIS).date()))
        if previous is not None:
            excluded.add(normalize_word(previous, ignore_accents=True))
        return tuple(word for word in self._lexicon.solutions(options.words.rules, options.words.filters())
                     if normalize_word(word, ignore_accents=True) not in excluded)

    async def _protected(self, connection: Connection, row: Row, now: datetime) -> bool:
        if row["solution_key"] is None:
            return False
        key = normalize_word(row["solution_key"], ignore_accents=True)
        if key in await weekend_keys(connection, now.astimezone(PARIS).date()):
            return True
        return len(key) == DAILY_RULES.word_length and key == await self._daily.current_solution_key(connection, now=now)

    async def _grid(
        self, connection: Connection, row: Row, player: DuelPlayer, now: datetime, *,
        page: int = 0, hidden_attempts: int = 0, shared: bool = False,
    ) -> DuelGrid:
        if await self._protected(connection, row, now):
            raise DuelGridProtected("La grille est momentanément indisponible.")
        page = max(0, min(page, (player.count - 1) // PAGE_SIZE))
        attempts = await connection.execute_fetchall(
            """SELECT CASE WHEN ordinal > :hidden THEN word END AS word,
                CASE WHEN ordinal > :hidden THEN tiles END AS tiles
            FROM duel_attempts WHERE duel_id = :duel AND user_id = :user
            ORDER BY ordinal DESC LIMIT :limit OFFSET :offset""",
            {"hidden": hidden_attempts, "duel": row["id"], "user": str(player.user_id),
             "limit": PAGE_SIZE, "offset": page * PAGE_SIZE},
        )
        history = tuple(
            None if item["word"] is None else Attempt(item["word"], tuple(map(Tile, item["tiles"].split(","))))
            for item in reversed(attempts)
        )
        words = _options(row).words
        keyboard = None
        if not shared and player.count > PAGE_SIZE:
            played = await connection.execute_fetchall(
                "SELECT DISTINCT word, tiles FROM duel_attempts WHERE duel_id = ? AND user_id = ?",
                (row["id"], str(player.user_id)),
            )
            keyboard = best_letter_tiles(
                (Attempt(item["word"], tuple(map(Tile, item["tiles"].split(",")))) for item in played),
                ignore_accents=words.rules.ignore_accents,
            )
        return DuelGrid(
            row["id"], int(row["guild_id"]), player, words, DuelStatus(row["status"]),
            datetime.fromisoformat(row["expires_at"]), history, page, keyboard,
        )

    async def _panel(self, connection: Connection, row: Row, now: datetime) -> DuelPanel:
        status = DuelStatus(row["status"])
        players = await self._players(connection, row["id"])
        if status is DuelStatus.FINISHED:
            players = tuple(sorted(players, key=lambda player: player.rank))
        reveal = status is DuelStatus.FINISHED and not await self._protected(connection, row, now)
        return DuelPanel(
            row["id"], int(row["guild_id"]), int(row["channel_id"]), int(row["message_id"]) if row["message_id"] else None,
            int(row["owner_id"]), status, _options(row), players, datetime.fromisoformat(row["expires_at"]), _time(row["started_at"]),
            row["revision"], row["solution"] if reveal else None,
            status is DuelStatus.FINISHED and row["finished_at"] == row["expires_at"],
            row["rematch_of"],
        )

    async def _duel(self, connection: Connection, guild: int, number: int, now: datetime) -> Row:
        sql = "SELECT * FROM duels WHERE guild_id = ? AND id = ?"
        keys = (str(guild), number)
        rows = await connection.execute_fetchall(sql, keys)
        if not rows:
            raise DuelError("Ce duel n’existe pas sur ce serveur.")
        row = rows[0]
        if row["status"] in (DuelStatus.WAITING, DuelStatus.RUNNING) and datetime.fromisoformat(row["expires_at"]) <= now:
            await self._expire(connection, row)
            return (await connection.execute_fetchall(sql, keys))[0]
        return row

    async def _expire_due(self, connection: Connection, now: datetime) -> None:
        rows = await connection.execute_fetchall(
            "SELECT id, status, expires_at FROM duels WHERE status IN ('waiting', 'running') AND expires_at <= ?",
            (now.isoformat(),),
        )
        for row in rows:
            await self._expire(connection, row)

    async def _expire(self, connection: Connection, row: Row) -> None:
        deadline = datetime.fromisoformat(row["expires_at"])
        if row["status"] == DuelStatus.WAITING:
            await self._finish(connection, row["id"], DuelStatus.EXPIRED, deadline)
            return
        await connection.execute(
            "UPDATE duel_players SET status = 'expired', finished_at = ? WHERE duel_id = ? AND status = 'in_progress'",
            (deadline.isoformat(), row["id"]),
        )
        await self._finish(connection, row["id"], DuelStatus.FINISHED, deadline)

    async def _finish(self, connection: Connection, number: int, status: DuelStatus, now: datetime) -> None:
        if status is DuelStatus.FINISHED:
            await connection.execute(
                """UPDATE duel_players AS player SET rank = ranking.position
                FROM duel_ranks AS ranking
                WHERE ranking.duel_id = ? AND player.duel_id = ranking.duel_id AND player.user_id = ranking.user_id""",
                (number,),
            )
        await connection.execute(
            """UPDATE duels SET status = ?, finished_at = ?, revision = revision + 1, announcement_pending = ?
            WHERE id = ?""",
            (status.value, now.isoformat(), int(status is DuelStatus.FINISHED), number),
        )

    @staticmethod
    async def _players(connection: Connection, number: int) -> tuple[DuelPlayer, ...]:
        rows = await connection.execute_fetchall(
            _PLAYERS_WITH_SHARING + " WHERE player.duel_id = ? ORDER BY player.rowid", (number,),
        )
        return tuple(_player(row) for row in rows)

    @staticmethod
    async def _player(connection: Connection, number: int, user: int) -> DuelPlayer:
        rows = await connection.execute_fetchall(
            _PLAYERS_WITH_SHARING + " WHERE player.duel_id = ? AND player.user_id = ?", (number, str(user)),
        )
        if not rows:
            raise DuelError("Ce joueur ne participe pas au duel.")
        return _player(rows[0])

    @staticmethod
    async def _touch_lobby(connection: Connection, number: int, now: datetime) -> None:
        await connection.execute(
            "UPDATE duels SET expires_at = ?, revision = revision + 1 WHERE id = ?", ((now + LOBBY_TIMEOUT).isoformat(), number),
        )


def _options(row: Row) -> DuelOptions:
    options = json.loads(row["options"])
    words = options["words"]
    words["rules"].setdefault("expand_ligatures", False)
    words["rules"] = GameRules(**words["rules"])
    words["difficulty"] = Difficulty(words["difficulty"])
    return DuelOptions(TrainingOptions(**words), options["minutes"], options["capacity"])


def _time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value is not None else None


_PLAYERS_WITH_SHARING = """
SELECT player.*, preference.user_id IS NOT NULL AS sharing_configured,
    CASE WHEN preference.user_id IS NULL THEN player.share_hidden_attempts
        ELSE preference.hidden_attempts END AS effective_sharing
FROM duel_players AS player LEFT JOIN duel_sharing_preferences AS preference USING (user_id)
"""


def _player(row: Row) -> DuelPlayer:
    return DuelPlayer(
        int(row["user_id"]), GameStatus(row["status"]), row["attempt_count"], _time(row["finished_at"]), row["rank"],
        row["best_correct"], row["best_present"], row["effective_sharing"], bool(row["sharing_configured"]),
    )


def _require_owner(row: Row, user: int) -> None:
    if int(row["owner_id"]) != user:
        raise DuelError("Seul le créateur peut effectuer cette action.")


def _require_waiting(row: Row) -> None:
    if row["status"] != DuelStatus.WAITING:
        raise DuelError("Le salon d’attente est fermé.")


def _require_playable(row: Row, player: DuelPlayer, seen: int) -> None:
    if row["status"] != DuelStatus.RUNNING or player.status is not GameStatus.IN_PROGRESS:
        raise DuelError("Cette partie est terminée.")
    if player.count != seen:
        raise DuelError("Ta grille a changé. Utilise `/duel reprendre` pour la retrouver.")
