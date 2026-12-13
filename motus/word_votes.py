"""Signalements et votes publics sur les solutions du dictionnaire Motus."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from math import ceil
from sqlite3 import Row
from typing import TYPE_CHECKING
from unicodedata import normalize
from zoneinfo import ZoneInfo

from aiosqlite import Connection

from . import admin_journal
from .game import normalize_word
from .lexicon import Analysis, Entry, Lexicon

if TYPE_CHECKING:
    from .daily import DailyService

_PARIS = ZoneInfo("Europe/Paris")
VOTE_DURATION = 24 * 60 * 60
REMINDER_BEFORE = 2 * 60 * 60

_REFERENCES = {
    "daily": """SELECT puzzle.solution AS word FROM daily_words AS puzzle
        JOIN daily_games AS game ON game.day_id = puzzle.id
        WHERE puzzle.id = :number AND game.user_id = :user AND game.status='won'""",
    "training": """SELECT solution AS word FROM training_games
        WHERE id = :number AND user_id = :user AND status='won'""",
    "duel": """SELECT duel.solution AS word FROM duels AS duel
        JOIN duel_players AS game ON game.duel_id = duel.id
        WHERE duel.id = :number AND game.user_id = :user AND duel.status='finished' AND game.status='won'""",
    "weekend": """SELECT puzzle.solution AS word FROM weekend_words AS puzzle
        JOIN weekend_games AS game USING (week)
        WHERE puzzle.week=:number AND game.user_id=:user AND game.status='won'""",
}

_ROUND_COLUMNS = """round.*, COALESCE(report.word, addition.word) AS word,
    COALESCE(report.guild_id, addition.guild_id) AS guild_id,
    COALESCE(report.channel_id, addition.channel_id) AS channel_id,
    addition.category, addition.lemma, addition.gender, addition.grammatical_number"""
_ROUND_TABLES = """FROM public_word_rounds AS round
LEFT JOIN public_word_reports AS report USING (solution_key)
LEFT JOIN public_word_additions AS addition ON addition.id=round.addition_id"""
_ROUNDS = f"SELECT {_ROUND_COLUMNS} {_ROUND_TABLES}"
_ROUND_GUILD = "COALESCE(report.guild_id, addition.guild_id)"


class WordCategory(StrEnum):
    COMMON_NOUN = "NOM"
    PROPER_NOUN = "NOM:pro"
    INFINITIVE = "inf"
    CONJUGATED = "conj"
    PARTICIPLE = "par:pas:"
    ADJECTIVE = "ADJ"
    ADVERB = "ADV"
    PRONOUN = "PRO"
    PREPOSITION = "PRE"
    CONJUNCTION = "CON"
    ARTICLE = "ART"
    ONOMATOPOEIA = "ONO"
    ACRONYM = "SIG"
    ABBREVIATION = "ABR"

    @property
    def label(self) -> str:
        return _CATEGORY_LABELS[self]

    def matches(self, analysis: Analysis) -> bool:
        if self in _VERB_CATEGORIES:
            if analysis.category not in {"VER", "AUX"}:
                return False
            if self == WordCategory.CONJUGATED:
                return analysis.is_conjugated
            if self == WordCategory.PARTICIPLE:
                return any(form.split(":")[:2] == ["par", "pas"] for form in analysis.verb_forms)
            return "inf" in analysis.verb_forms
        if self == WordCategory.PROPER_NOUN or analysis.category == WordCategory.PROPER_NOUN:
            return analysis.category == self
        return analysis.category.partition(":")[0] == self


_CATEGORY_LABELS = {
    WordCategory.COMMON_NOUN: "Nom commun", WordCategory.PROPER_NOUN: "Nom propre",
    WordCategory.INFINITIVE: "Verbe à l’infinitif", WordCategory.CONJUGATED: "Verbe conjugué",
    WordCategory.PARTICIPLE: "Participe passé", WordCategory.ADJECTIVE: "Adjectif", WordCategory.ADVERB: "Adverbe",
    WordCategory.PRONOUN: "Pronom", WordCategory.PREPOSITION: "Préposition", WordCategory.CONJUNCTION: "Conjonction",
    WordCategory.ARTICLE: "Article", WordCategory.ONOMATOPOEIA: "Onomatopée",
    WordCategory.ACRONYM: "Sigle", WordCategory.ABBREVIATION: "Abréviation",
}
_VERB_CATEGORIES = {WordCategory.INFINITIVE, WordCategory.CONJUGATED, WordCategory.PARTICIPLE}


def _addition_entry(row: Row) -> Entry:
    category = WordCategory(row["category"])
    verb = category in _VERB_CATEGORIES
    analysis = Analysis(
        row["lemma"] or row["word"], "VER" if verb else category.value,
        row["gender"], row["grammatical_number"], (category.value,) if verb else (),
    )
    return Entry(row["word"], None, (analysis,))


def _matches_details(
    lemma: str, gender: str, grammatical_number: str, analysis: Analysis, *, incomplete: bool = False,
) -> bool:
    fields = (
        (normalize_word(lemma, ignore_accents=True), normalize_word(analysis.lemma, ignore_accents=True), None),
        (gender, analysis.gender, "e"),
        (grammatical_number, analysis.number, "i"),
    )
    return all(
        not expected or known in (expected, invariant) or (incomplete and not known)
        for expected, known, invariant in fields
    )


async def load_word_additions(connection: Connection, lexicon: Lexicon) -> None:
    rows = await connection.execute_fetchall("SELECT * FROM public_word_additions WHERE accepted_at IS NOT NULL")
    lexicon.add_entries(_addition_entry(row) for row in rows)


class WordVoteError(ValueError):
    """Un joueur ou un mot ne peut pas participer au vote demandé."""


@dataclass(frozen=True, slots=True)
class VotePublications:
    opening: list[Row]
    reminder: list[Row]
    result: list[Row]


@dataclass(frozen=True, slots=True)
class RetiredWord:
    word: str
    retired_at: datetime
    for_removal: int
    against_removal: int


_RETIRED_VOTES = """
SELECT poll.word, poll.retired_at, count(vote.user_id) FILTER (WHERE vote.retire = 1) AS proponents,
    count(vote.user_id) FILTER (WHERE vote.retire = 0) AS opponents
FROM word_polls AS poll LEFT JOIN word_votes AS vote USING (solution_key)
WHERE poll.retired_at IS NOT NULL
"""


async def retired_words(connection: Connection, *, offset: int, limit: int) -> list[RetiredWord]:
    rows = await connection.execute_fetchall(
        _RETIRED_VOTES + " GROUP BY poll.solution_key ORDER BY poll.retired_at DESC, poll.solution_key LIMIT ? OFFSET ?",
        (limit, offset),
    )
    return [RetiredWord(row["word"], datetime.fromisoformat(row["retired_at"]), row["proponents"], row["opponents"])
            for row in rows]


async def restore_word(connection: Connection, word: str, reason: str, *, actor_id: int, guild_id: int) -> str:
    key = normalize_word(word, ignore_accents=True)
    reason = " ".join(reason.split())
    if not reason or len(reason) > 250:
        raise WordVoteError("Indique un motif de 1 à 250 caractères.")
    rows = await connection.execute_fetchall(
        _RETIRED_VOTES + " AND poll.solution_key = ? GROUP BY poll.solution_key", (key,),
    )
    if not rows:
        raise WordVoteError("Ce mot ne figure pas parmi les solutions retirées par vote.")
    vote = rows[0]
    await connection.execute("DELETE FROM word_votes WHERE solution_key = ?", (key,))
    await connection.execute("DELETE FROM word_polls WHERE solution_key = ?", (key,))
    await admin_journal.record(
        connection, "Mot réintégré",
        f"{vote['word'].upper()} · Vote précédent {vote['proponents']} pour le retrait, {vote['opponents']} contre · Motif — {reason}",
        actor_id=actor_id, guild_id=guild_id,
    )
    return vote["word"]


async def excluded_solution_keys(connection: Connection) -> set[str]:
    rows = await connection.execute_fetchall(
        """SELECT solution_key FROM word_polls WHERE retired_at IS NOT NULL
        UNION SELECT solution_key FROM public_word_rounds
        WHERE solution_key IS NOT NULL AND (result IS NULL OR result_posted = 0)""",
    )
    return {row[0] for row in rows}


class WordVotes:
    def __init__(self, daily: "DailyService", *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.database = daily.database
        self.lexicon = daily.lexicon
        self._clock = clock

    async def report(self, mode: str, number: int | date, user: int, *, guild: int, channel: int) -> int:
        async with self.database.transaction() as connection:
            now = self._clock().astimezone(UTC)
            rows = await connection.execute_fetchall(
                _REFERENCES[mode], {"number": number.isoformat() if isinstance(number, date) else number, "user": str(user)},
            )
            if not rows:
                raise WordVoteError("Tu dois avoir trouvé le mot. Pour un duel, attends aussi la fin de la partie.")
            word = rows[0]["word"]
            key = normalize_word(word, ignore_accents=True)
            if await connection.execute_fetchall(
                """SELECT 1 FROM public_word_reports WHERE solution_key=?
                UNION SELECT 1 FROM word_polls WHERE solution_key=? AND retired_at IS NOT NULL""", (key, key),
            ):
                raise WordVoteError("Ce mot a déjà été signalé.")
            available = await self._available_at(connection, key, now)
            await connection.execute(
                "INSERT INTO public_word_reports VALUES (?, ?, ?, ?)", (key, word, str(guild), str(channel)),
            )
            await connection.execute(
                "INSERT INTO public_word_rounds (solution_key, available_at) VALUES (?, ?)", (key, available),
            )
            return available

    async def propose(
        self, word: str, category: WordCategory, *, guild: int, channel: int,
        lemma: str | None = None, gender: str = "", grammatical_number: str = "",
    ) -> int:
        word = normalize("NFC", word.strip())
        key = normalize_word(word, ignore_accents=True)
        lemma = normalize("NFC", (lemma or "").strip())
        if (not word.isalpha() or not key.isalpha() or not 1 <= len(key) <= 32
                or (lemma and (not lemma.isalpha() or len(lemma) > 32))):
            raise WordVoteError("Saisis un mot et, si nécessaire, une forme de base de 1 à 32 lettres.")
        if gender not in {"", "m", "f"} or grammatical_number not in {"", "s", "p"}:
            raise WordVoteError("Choisis un genre ou un nombre parmi les options proposées.")
        if self.usage_exists(word, category, lemma=lemma, gender=gender, grammatical_number=grammatical_number):
            raise WordVoteError("Ce mot est déjà dans le dictionnaire avec cet usage.")
        if category != WordCategory.PROPER_NOUN:
            word = word.lower()
        async with self.database.transaction() as connection:
            rows = await connection.execute_fetchall(
                """SELECT addition.* FROM public_word_additions AS addition
                JOIN public_word_rounds AS round ON round.addition_id=addition.id
                WHERE addition.solution_key=? AND addition.category=?
                    AND (addition.accepted_at IS NOT NULL OR round.result IS NULL)
                ORDER BY addition.accepted_at DESC""", (key, category),
            )
            for row in rows:
                accepted = row["accepted_at"] is not None
                analysis = _addition_entry(row).analyses[0] if accepted else Analysis(
                    row["lemma"], row["category"], row["gender"], row["grammatical_number"],
                )
                if _matches_details(lemma, gender, grammatical_number, analysis, incomplete=not accepted):
                    if accepted:
                        raise WordVoteError("Ce mot est déjà dans le dictionnaire avec cet usage.")
                    raise WordVoteError("Un vote est déjà prévu ou en cours pour cet usage.")
            now = self._clock().astimezone(UTC)
            available = await self._available_at(connection, key, now)
            proposal, = await connection.execute_fetchall(
                """INSERT INTO public_word_additions
                    (solution_key, word, category, lemma, gender, grammatical_number, guild_id, channel_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id""",
                (key, word, category, lemma.lower() if category != WordCategory.PROPER_NOUN else lemma,
                 gender, grammatical_number, str(guild), str(channel)),
            )
            await connection.execute(
                "INSERT INTO public_word_rounds (addition_id, available_at) VALUES (?, ?)", (proposal["id"], available),
            )
            return available

    def usage_exists(
        self, word: str, category: WordCategory, *, lemma: str = "", gender: str = "", grammatical_number: str = "",
    ) -> bool:
        return any(
            category.matches(analysis) and _matches_details(lemma, gender, grammatical_number, analysis)
            for analysis in self.lexicon.analyses_for(word)
        )

    @staticmethod
    async def _available_at(connection: Connection, key: str, now: datetime) -> int:
        today = now.astimezone(_PARIS).date()
        protected = await connection.execute_fetchall(
            """SELECT 1 FROM daily_words WHERE day=?
                AND replace(replace(solution_key, 'Œ', 'OE'), 'Æ', 'AE')=?""", (today.isoformat(), key),
        )
        available = datetime.combine(today + timedelta(days=1), time.min, _PARIS) if protected else now
        deadlines = await connection.execute_fetchall(
            """SELECT closes_at AS deadline FROM weekend_words WHERE solution_key=:key AND closes_at>:now
            UNION ALL SELECT expires_at FROM duels WHERE status='running' AND expires_at>:now
                AND replace(replace(solution_key, 'Œ', 'OE'), 'Æ', 'AE')=:key""",
            {"key": key, "now": now.isoformat()},
        )
        for row in deadlines:
            available = max(available, datetime.fromisoformat(row["deadline"]))
        return ceil(available.timestamp()) if available > now else int(now.timestamp())

    def deadline(self) -> int:
        return int(self._clock().timestamp()) + VOTE_DURATION

    async def open_votes(self, guild: int, *, page: int = 0) -> list[Row]:
        async with self.database.connect() as connection:
            return await connection.execute_fetchall(
                _ROUNDS + f""" WHERE {_ROUND_GUILD}=? AND round.closes_at>? AND round.result IS NULL
                ORDER BY round.closes_at, round.id LIMIT 15 OFFSET ?""",
                (str(guild), int(self._clock().timestamp()), page * 15),
            )

    async def vote(self, number: int, guild: int, user: int, *, retire: bool) -> None:
        await self._vote(number, guild, user, support=retire, addition=False)

    async def vote_addition(self, number: int, guild: int, user: int, *, add: bool) -> None:
        await self._vote(number, guild, user, support=add, addition=True)

    async def _vote(self, number: int, guild: int, user: int, *, support: bool, addition: bool) -> None:
        async with self.database.transaction() as connection:
            rows = await connection.execute_fetchall(
                _ROUNDS + f""" WHERE round.id=? AND {_ROUND_GUILD}=? AND round.closes_at>? AND round.result IS NULL
                    AND (round.addition_id IS NOT NULL)=?""",
                (number, str(guild), int(self._clock().timestamp()), addition),
            )
            if not rows:
                raise WordVoteError("Ce vote est terminé ou indisponible sur ce serveur.")
            await connection.execute(
                """INSERT INTO public_word_ballots VALUES (?, ?, ?)
                ON CONFLICT(round_id, user_id) DO UPDATE SET support=excluded.support""", (number, str(user), support),
            )

    async def pending(self) -> VotePublications:
        additions = []
        async with self.database.transaction() as connection:
            now = self._clock().astimezone(UTC)
            timestamp = int(now.timestamp())
            closing = await connection.execute_fetchall(
                _ROUNDS + " WHERE round.result IS NULL AND round.closes_at<=? ORDER BY round.id", (timestamp,),
            )
            for row in closing:
                addition = await self._close(connection, row, now)
                if addition is not None:
                    additions.append(addition)
            results = await connection.execute_fetchall(
                f"""SELECT {_ROUND_COLUMNS},
                    count(ballot.user_id) FILTER (WHERE ballot.support=1) AS proponents,
                    count(ballot.user_id) FILTER (WHERE ballot.support=0) AS opponents
                {_ROUND_TABLES}
                LEFT JOIN public_word_ballots AS ballot ON ballot.round_id=round.id
                WHERE round.result IS NOT NULL AND round.result_posted=0 GROUP BY round.id ORDER BY round.id LIMIT 25""",
            )
            reminders = await connection.execute_fetchall(
                _ROUNDS + """ WHERE round.result IS NULL AND round.reminded=0
                AND round.closes_at>? AND round.closes_at<=? ORDER BY round.closes_at, round.id LIMIT 25""",
                (timestamp, timestamp + REMINDER_BEFORE),
            )
            openings = await connection.execute_fetchall(
                _ROUNDS + """ WHERE round.message_id IS NULL AND round.result IS NULL AND round.available_at<=?
                AND NOT EXISTS (
                    SELECT 1 FROM public_word_rounds AS previous WHERE previous.solution_key=round.solution_key
                        AND previous.id<round.id AND previous.result_posted=0
                ) ORDER BY round.available_at, round.id LIMIT 25""", (timestamp,),
            )
        if additions:
            self.lexicon.add_entries(additions)
        return VotePublications(openings, reminders, results)

    async def _close(self, connection: Connection, row: Row, now: datetime) -> Entry | None:
        counts, = await connection.execute_fetchall(
            """SELECT count(*) FILTER (WHERE support=1), count(*) FILTER (WHERE support=0)
            FROM public_word_ballots WHERE round_id=?""", (row["id"],),
        )
        supporters, opponents = counts
        entry = None
        if row["addition_id"] is not None:
            result = "empty" if not (supporters or opponents) else "rejected"
            if supporters > opponents:
                result = "added"
                await connection.execute(
                    "UPDATE public_word_additions SET accepted_at=? WHERE id=?", (now.isoformat(), row["addition_id"]),
                )
                entry = _addition_entry(row)
                await admin_journal.record(
                    connection, "Mot ajouté par vote",
                    f"{row['word'].upper()} · {WordCategory(row['category']).label} · {supporters} pour, {opponents} contre",
                    guild_id=row["guild_id"],
                )
        elif supporters > opponents:
            result = "retired"
            key = row["solution_key"]
            await connection.execute(
                """INSERT INTO word_polls (solution_key, word, retired_at) VALUES (?, ?, ?)
                ON CONFLICT(solution_key) DO UPDATE SET retired_at=excluded.retired_at""",
                (key, row["word"], now.isoformat()),
            )
            await connection.execute("DELETE FROM word_votes WHERE solution_key=?", (key,))
            await connection.execute(
                """INSERT INTO word_votes (solution_key, user_id, retire)
                SELECT ?, user_id, support FROM public_word_ballots WHERE round_id=?""", (key, row["id"]),
            )
            await admin_journal.record(
                connection, "Mot retiré par vote",
                f"{row['word'].upper()} · {supporters} pour le retrait, {opponents} contre", guild_id=row["guild_id"],
            )
        elif supporters < opponents:
            result = "kept"
        elif supporters:
            result = "tie"
            await connection.execute(
                "INSERT INTO public_word_rounds (solution_key, available_at) VALUES (?, ?)",
                (row["solution_key"], int(now.timestamp())),
            )
        else:
            result = "empty"
        await connection.execute("UPDATE public_word_rounds SET result=? WHERE id=?", (result, row["id"]))
        return entry

    async def mark_open(self, number: int, message: int, deadline: int) -> None:
        async with self.database.transaction() as connection:
            await connection.execute(
                "UPDATE public_word_rounds SET message_id=?, closes_at=? WHERE id=? AND message_id IS NULL",
                (str(message), deadline, number),
            )

    async def mark_reminded(self, number: int) -> None:
        async with self.database.transaction() as connection:
            await connection.execute("UPDATE public_word_rounds SET reminded=1 WHERE id=?", (number,))

    async def mark_result(self, number: int) -> None:
        async with self.database.transaction() as connection:
            await connection.execute("UPDATE public_word_rounds SET result_posted=1 WHERE id=?", (number,))
