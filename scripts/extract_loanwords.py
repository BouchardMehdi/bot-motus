"""Extrait les lemmes empruntés au Wiktionnaire pour le lexique Motus."""

import argparse
import bz2
import re
import unicodedata
from collections.abc import Iterable, Iterator
from pathlib import Path
from xml.etree import ElementTree

from motus.lexicon import DEFAULT_LEXICON_PATH
from scripts.generate_dictionary import LOANWORDS_FILENAME, read_source_entries

_LANGUAGE = re.compile(r"^==\s*\{\{langue\s*\|\s*([^|}\s]+)[^\n]*==[ \t]*$", re.MULTILINE)
_SECTION = re.compile(r"^={3,}[ \t]*\{\{S\s*\|\s*([^|}\n]+)([^}\n]*)\}\}[^\n]*={3,}[ \t]*$", re.MULTILINE)
_ETYMON = re.compile(r"\{\{\s*(étyl|emprunt)\s*\|\s*([^|}]+)\|\s*fr\s*(?=[|}])", re.IGNORECASE)
_NOTE = re.compile(r"<!--.*?-->|<ref\b[^>]*?/>|<ref\b[^>]*>.*?</ref>", re.IGNORECASE | re.DOTALL)
_PARAGRAPH = re.compile(r"(?m)^[ \t]*:(?![:*#])[ \t]*")
_BORROWING = re.compile(r"\bemprunt(?:s|é(?:e)?s?)?\b", re.IGNORECASE)
_FORMATION = re.compile(
    r"\{\{\s*(?:calque|composé de|préfixe|suffixe|dénominal|déverbal|onomatopée|apocope)\b"
    r"|\bdu (?:français|préfixe)\b",
    re.IGNORECASE,
)
_UNCERTAIN = re.compile(r"\b(?:peut[- ](?:ê|e)tre|probablement|hypothèse|origine incertaine)\b", re.IGNORECASE)
_ANCESTORS = {"fr", "fro", "frm", "frk", "roa-oca", "roa-oil", "champenois", "cel-gau", "xtg", "gaulois"}
_LATIN = {"la", "la-vul", "latin", "latin classique", "latin vulgaire", "latin populaire", "bas latin", "latin tardif"}
_EARLY_DATE = re.compile(
    r"\{\{(?:date|siècle|circa)\|[^}\n]*(?<![\w-])(?:[6-9]\d{2}|1[0-4]\d{2}|VI{0,3}|IX|XI{0,3}|XIV|XV)(?=[|}\s])",
    re.IGNORECASE,
)
_WORD_SECTIONS = {
    "nom", "nom-pr", "adjectif", "verbe", "adverbe", "interjection", "pronom", "déterminant",
    "conjonction", "préposition", "particule", "onomatopée",
}
_DEFINITION = re.compile(r"(?m)^#[ \t]*(?![#*:])(.+)$")
_INFLECTED_FROM = re.compile(r"^''[^'\n]*''[ \t]*\[\[([^#|\]\n]+)(?:#fr[^|\]\n]*)?(?:\|[^\]\n]+)?\]\]")
_HEADWORD = re.compile(r"(?m)^[ \t]*'''([^'\n]+)'''")
# « pulle » est analysé à tort comme un nom dans Lexique. Le Wiktionnaire en fait une flexion de « puller ».
# « ruska » a déjà été écarté du tirage Motus à la suite d’un signalement.
_REPORTED = {"fitna", "pulle", "puller", "ruska"}


def french_sections(wikitext: str) -> Iterator[tuple[str, tuple[str, ...], str]]:
    languages = list(_LANGUAGE.finditer(wikitext))
    for i, language in enumerate(languages):
        if language[1] != "fr":
            continue
        end = languages[i + 1].start() if i + 1 < len(languages) else len(wikitext)
        french = wikitext[language.end():end]
        sections = list(_SECTION.finditer(french))
        for j, section in enumerate(sections):
            end = sections[j + 1].start() if j + 1 < len(sections) else len(french)
            parameters = tuple(parameter.strip() for parameter in section[2].split("|") if parameter.strip())
            yield section[1].strip(), parameters, french[section.end():end]


def french_etymologies(wikitext: str) -> Iterator[str]:
    return (_NOTE.sub("", body) for name, _, body in french_sections(wikitext) if name == "étymologie")


def inflection_bases(wikitext: str) -> set[str]:
    bases = set()
    for name, parameters, body in french_sections(wikitext):
        if name not in _WORD_SECTIONS:
            continue
        if "flexion" not in parameters or not (definitions := _DEFINITION.findall(body)):
            return set()
        for definition in definitions:
            match = _INFLECTED_FROM.match(definition)
            if match is None:
                return set()
            bases.add(unicodedata.normalize("NFC", match[1].strip()).casefold())
    return bases


def is_loanword(etymologies: Iterable[str]) -> bool:
    has_loan = False
    for etymology in etymologies:
        for paragraph in _PARAGRAPH.split(etymology):
            first = _ETYMON.search(paragraph)
            lead = paragraph if first is None else paragraph[:first.start()]
            if _FORMATION.search(lead):
                return False
            if first is None or _UNCERTAIN.search(lead):
                continue
            language = first[2].strip().lower()
            explicit = first[1].lower() == "emprunt" or _BORROWING.search(lead) is not None
            if language in _ANCESTORS or (language in _LATIN and (not explicit or _EARLY_DATE.search(lead))):
                return False
            has_loan = True
    return has_loan


def articles(dump: Path, lemmas: set[str]) -> Iterator[tuple[str, str]]:
    with bz2.open(dump, "rb") as source:
        events = ElementTree.iterparse(source, events=("start", "end"))
        _, root = next(events)
        for event, element in events:
            if event != "end" or not element.tag.endswith("}page"):
                continue
            title = unicodedata.normalize("NFC", element.findtext("{*}title", "")).casefold()
            if title in lemmas and element.findtext("{*}ns") == "0":
                yield title, element.findtext("{*}revision/{*}text", "")
            root.clear()


def write_loanwords(articles: Iterable[tuple[str, str]], output: Path) -> int:
    borrowed = set(_REPORTED)
    inflections = {}
    for word, text in articles:
        # Le titre normalisé peut aussi correspondre à un sigle ou à un nom propre en majuscules.
        if not any(
            word in _HEADWORD.findall(body) for name, _, body in french_sections(text) if name in _WORD_SECTIONS
        ):
            continue
        if is_loanword(french_etymologies(text)):
            borrowed.add(word)
        elif bases := inflection_bases(text):
            inflections[word] = bases
    while confirmed := {word for word, bases in inflections.items() if word not in borrowed and bases <= borrowed}:
        borrowed.update(confirmed)
    header = "# Lemmes empruntés et flexions mal lemmatisées, recoupés avec le Wiktionnaire français.\n"
    output.write_text(header + "\n".join(sorted(borrowed)) + "\n", encoding="utf-8", newline="\n")
    return len(borrowed)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wiktionnaire", type=Path, required=True, help="Archive Wikimedia pages-articles.xml.bz2.")
    parser.add_argument("--archive", type=Path, required=True, help="Archive Lexique 4.15.")
    parser.add_argument("--output", type=Path, default=DEFAULT_LEXICON_PATH.with_name(LOANWORDS_FILENAME))
    args = parser.parse_args()
    with args.archive.open("rb") as source:
        entries = read_source_entries(source, DEFAULT_LEXICON_PATH.parent)
    lemmas = {analysis.lemma.casefold() for entry in entries for analysis in entry.analyses}
    count = write_loanwords(articles(args.wiktionnaire, lemmas), args.output)
    print(f"{count:,} lemmes dans {args.output}.")


if __name__ == "__main__":
    main()
