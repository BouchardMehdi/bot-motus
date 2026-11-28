"""Parties du mot du jour, communes à tous les serveurs Discord."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from secrets import choice
from sqlite3 import Row
from zoneinfo import ZoneInfo

from aiosqlite import Connection

from .database import Database
from .game import DAILY_RULES, Attempt, Game, GameRules, GameStatus, normalize_word
from .lexicon import Lexicon
import logging 

PARIS = ZoneInfo("Europe/Paris")
logger = logging.getLogger(__name__)

class DailyGameError(ValueError):
    """Une interaction ne correspond plus à la partie quotidienne."""



class Player :
        def __init__(
            self,
            attempts : int,
            rank : int,
            user_id : str,
            game_time : str,
        ): 
            self.attempts = attempts
            self.rank =rank
            self.game_time = game_time
            self.user_id = user_id

@dataclass(frozen=True, slots=True)
class DailyBoard:
    number: int
    day: date
    rules: GameRules
    status: GameStatus
    attempts: tuple[Attempt, ...] 
    players : list [Player]


class DailyService:
    def __init__(
        self,
        database: Database,
        lexicon: Lexicon,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.database = database
        self._lexicon = lexicon
        self._clock = clock
        self._solutions = {
            normalize_word(word, ignore_accents=DAILY_RULES.ignore_accents): word
            for word in lexicon.daily_solutions()
        }
        if not self._solutions:
            raise ValueError("Le lexique ne contient aucune solution quotidienne.")

    #calcul de la durée de la partie pour le joueur
    async def calculteGameDuration(self, playerId : str, day_id : str , connection : Connection):
            cursor = await connection.execute(
                """SELECT started_at, finished_at FROM daily_games WHERE day_id =? AND user_id = ?""",
                (day_id,playerId)
            )
            data = await cursor.fetchone()
            debut = datetime.fromisoformat(data["started_at"])
            end = datetime.fromisoformat(data["finished_at"])
            gameDuration = end-debut
            await connection.execute(
                """UPDATE daily_games SET gameDuration = ? WHERE day_id =? AND user_id =?""",
                (gameDuration.total_seconds() , day_id, playerId)
            )
            #envoi de gameDuration dans la bdd
            
            logger.info(
                "Partie terminée : joueur=%s, mot=%s, durée=%.2f secondes.",
                playerId, day_id,gameDuration.total_seconds(),
            )


    #calcul du rang du joueur après la fin de sa partie
    async def calculteRanking(self, player : Player, players : list [Player]):
            player.rank = 1
            
            for p in players :
                if (p.user_id != player.user_id):  
                    if (p.attempts < player["attempts"]):     #calcul du rang en fonction du nombre d'essais
                        player.rank +=1                     
                    elif (p.attempts == player.attempts) :    #départage si player a fait le même nombre d'essais qu'1 autre joueur ou plus
                        if (player.gameTime > p.gameTime) :
                            player.rank +=1                
                                                              #Si player a fait le même nombre d'essais et le même temps qu'1 autre joueur ou plus => égalité
           

   #Récupérer les joueurs dans la bdd
    async def GetPlayers(self, day_id : str, connection : Connection) -> list[Player]:
            playerRows = await connection.execute_fetchall(
               " SELECT * FROM daily_games WHERE day_id = ?",
                (day_id,)
            )

            return [
                Player(
                    user_id=row["user_id"],
                    attempts=row["nbAttempts"],
                    rank=row["rank"],
                    game_time=row["gameDuration"],
                )
            for row in playerRows
            ]

    
    #Maj du classement à chaque partie d'un joueur
    async def updateRanking (self, day_id : str, connection : Connection) :
        players = await self.GetPlayers(day_id, connection)
        for player in players :
            await self.calculteRanking(player,players)
            await connection.execute(
                        """ UPDATE daily_games SET rank = ? WHERE day_id =? AND user_id =?""" ,    
                            (player.rank, day_id, player.user_id)
            ) #maj du rank de player dans la bdd  

        logger.info(
            "Classement mis à jour : joueur=%s, mot=%s, rang=%s, duree de la partie =%.2f secondes",
            player.user_id, day_id, player.rank, float(player.game_time),
        ) 
        players.sort(key = lambda player : player.rank ) #tri de la liste des joueurs par ordre de leur rang -> tester le cas ou 2 joueurs ont le même rang
        return players

    #initialisation de la partie
    async def open(self, user_id: int, *, expected_day: date | None = None) -> DailyBoard:
        async with self.database.transaction() as connection:
            now = self._clock().astimezone(UTC)
            day = self._day(now, expected_day)
            puzzle = await self._puzzle(connection, day)
            player = str(user_id)
            await connection.execute(
                """INSERT INTO daily_games (day_id, user_id, status, started_at)
                VALUES (?, ?, 'in_progress', ?) ON CONFLICT (day_id, user_id) DO NOTHING""",
                (puzzle["id"], player, now.isoformat()),
            )
            game = await self._game(connection, puzzle, player)
            return self._board(puzzle, day, game)

    #déroulé du jeu
    async def play(self, user_id: int, word: str, *, day: date, attempts_seen: int) -> DailyBoard:
        async with self.database.transaction() as connection:
            now = self._clock().astimezone(UTC)
            self._day(now, day)
            puzzle = await self._puzzle(connection, day)
            day_id = puzzle["id"]
            player = str(user_id)
            players = None
            game = await self._game(connection, puzzle, player)
            if len(game.attempts) != attempts_seen:
                raise DailyGameError("Ta grille a changé. Relance `/motus` pour la reprendre.")

            validator = self._lexicon.validator(game.rules)
            attempt = game.play(word, is_allowed=lambda key: key == puzzle["solution_key"] or validator(key))
            timestamp = now.isoformat()
            await connection.execute(
                """INSERT INTO daily_attempts (day_id, user_id, ordinal, word, submitted_at)
                VALUES (?, ?, ?, ?, ?)""",
                (puzzle["id"], player, attempts_seen + 1, attempt.word, timestamp),
            )
            if game.status is not GameStatus.IN_PROGRESS:
                await connection.execute(
                    """UPDATE daily_games SET status = ?, finished_at = ? WHERE day_id = ? AND user_id = ?""",
                    (game.status.value, timestamp, day_id, player),
                )
                await connection.execute(
                     """UPDATE daily_games SET nbAttempts = ? WHERE day_id = ? AND user_id = ?""",
                     (attempts_seen+1,day_id,player)
                )
                await self.calculteGameDuration(player,day_id,connection)
                players = await self.updateRanking(day_id,connection)
            return self._board(puzzle, day, game, players)

    def _day(self, now: datetime, expected_day: date | None) -> date:
        day = now.astimezone(PARIS).date()
        if expected_day is not None and day != expected_day:
            raise DailyGameError("Le mot du jour a changé. Relance `/motus` pour jouer.")
        return day

    async def _puzzle(self, connection: Connection, day: date) -> Row:
        rows = await connection.execute_fetchall("SELECT * FROM daily_words WHERE day = ?", (day.isoformat(),))
        if rows:
            return rows[0]

        await connection.execute(
            """UPDATE daily_games SET status = 'expired', finished_at = (
                SELECT expires_at FROM daily_words WHERE id = daily_games.day_id
            ) WHERE status = 'in_progress' AND day_id IN (SELECT id FROM daily_words WHERE day < ?)""",
            (day.isoformat(),),
        )

        cycle = (await connection.execute_fetchall("SELECT COALESCE(MAX(cycle), 1) FROM daily_words"))[0][0]
        used = await connection.execute_fetchall("SELECT solution_key FROM daily_words WHERE cycle = ?", (cycle,))
        available = self._solutions.keys() - {row["solution_key"] for row in used}
        if not available:
            cycle += 1
            available = set(self._solutions)

        key = choice(sorted(available))
        expires = datetime.combine(day + timedelta(days=1), time.min, PARIS).astimezone(UTC)
        return (await connection.execute_fetchall(
            """INSERT INTO daily_words (day, solution, solution_key, cycle, word_length, max_attempts,
                ignore_accents, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING *""",
            (day.isoformat(), self._solutions[key], key, cycle, DAILY_RULES.word_length,
             DAILY_RULES.max_attempts, int(DAILY_RULES.ignore_accents), expires.isoformat()),
        ))[0]

    async def _game(self, connection: Connection, puzzle: Row, player: str) -> Game:
        keys = (puzzle["id"], player)
        rows = await connection.execute_fetchall(
            "SELECT status FROM daily_games WHERE day_id = ? AND user_id = ?", keys,
        )
        if not rows:
            raise DailyGameError("Ouvre ta partie avec `/motus` avant de proposer un mot.")

        attempts = await connection.execute_fetchall(
            "SELECT word FROM daily_attempts WHERE day_id = ? AND user_id = ? ORDER BY ordinal", keys,
        )
        rules = GameRules(puzzle["word_length"], puzzle["max_attempts"], bool(puzzle["ignore_accents"]))
        return Game.restore(
            puzzle["solution"], rules, (row["word"] for row in attempts), status=GameStatus(rows[0]["status"]),
        )

    @staticmethod
    def _board(puzzle: Row, day: date, game: Game, players : list [Player] | None = None) -> DailyBoard:
        return DailyBoard(puzzle["id"], day, game.rules, game.status, game.attempts, players if players is not None else [])


   

    
      

    



    
