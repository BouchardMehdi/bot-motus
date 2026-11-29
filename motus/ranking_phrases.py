"""Phrases de clôture personnalisées par identifiant Discord."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RankingPhrases:
    first: str = ""
    last: str = ""


DAILY_PHRASES: dict[int, RankingPhrases] = {}
WEEKLY_PHRASES: dict[int, RankingPhrases] = {}


def closing_lines(phrases: dict[int, RankingPhrases], first: int | None, last: int | None) -> str:
    lines = []
    if first is not None and (entry := phrases.get(first)) and entry.first:
        lines.append(f"**Première place ·** <@{first}>\n{entry.first}")
    if last is not None and (entry := phrases.get(last)) and entry.last:
        lines.append(f"**Dernière place ·** <@{last}>\n{entry.last}")
    return "\n\n".join(lines)
