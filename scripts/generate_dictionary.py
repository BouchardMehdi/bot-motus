"""Génère le dictionnaire local à partir de l’archive officielle Lexique 4.15."""

import argparse
import csv
import gzip
import hashlib
import io
import json
import shutil
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import astuple, replace
from itertools import chain
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryFile
from typing import BinaryIO, TextIO
from urllib.request import urlopen
from zipfile import ZipFile

from motus.game import normalize_word
from motus.lexicon import DAILY_EXCLUSIONS_PATH, DEFAULT_LEXICON_PATH, LEXICON_FORMAT, Analysis, Entry, Lexicon, read_exclusions

SOURCE_URL = "https://www.lexique.org/databases/Lexique/Lexique415.zip"
SOURCE_SHA256 = "4919964adc4e45ef17c93bdc816152bc8f0857e4c29654299b517e366fd93166"
SOURCE_MEMBER = "Lexique 415/Lexique4.15.txt"
SOURCE_COLUMNS = (
    "1_Mot", "4_Lemme", "5_Cgram", "7_Genre", "8_Nombre", "9_InfoVER", "10_FreqMot", "11_FreqOrtho"
)
LOANWORDS_FILENAME = "emprunts.txt"
USUAL_LOANWORDS_FILENAME = "emprunts-usuels.txt"
COMMON_LOAN_MIN_FREQUENCY = 5


def read_lexique(stream: TextIO) -> Iterator[tuple[str, float, Analysis]]:
    rows = csv.DictReader(stream, delimiter="\t", quoting=csv.QUOTE_NONE)
    if not set(SOURCE_COLUMNS).issubset(rows.fieldnames or ()):
        raise ValueError("Colonnes Lexique 4.15 introuvables dans le fichier source.")

    for row in rows:
        word, lemma, category, gender, number, verbs, frequency, orthographic_frequency = (
            row[column] for column in SOURCE_COLUMNS
        )
        word = unicodedata.normalize("NFC", word.strip())
        if word.isalpha():
            forms = tuple(sorted({form for form in verbs.split(",") if form}))
            yield word, float(orthographic_frequency), Analysis(
                lemma=unicodedata.normalize("NFC", lemma),
                category=category,
                gender=gender,
                number=number,
                verb_forms=forms,
                frequency=float(frequency),
            )


def read_inclusions(stream: TextIO) -> Iterator[tuple[str, None, Analysis]]:
    for index, line in enumerate(stream, start=1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        fields = line.rstrip("\r\n").split("\t")
        if len(fields) not in (5, 6):
            raise ValueError(f"L’inclusion de la ligne {index} doit contenir cinq ou six colonnes TSV.")
        word, lemma, category, gender, number, *verb_column = map(str.strip, fields)
        word = unicodedata.normalize("NFC", word)
        if not word.isalpha() or not lemma or not category:
            raise ValueError(f"Mot, lemme ou catégorie invalide à la ligne {index} des inclusions.")
        verbs = verb_column[0] if verb_column else ""
        forms = tuple(sorted({form.strip() for form in verbs.split(",") if form.strip()}))
        yield word, None, Analysis(unicodedata.normalize("NFC", lemma), category, gender, number, forms)


def build_entries(rows: Iterable[tuple[str, float | None, Analysis]]) -> tuple[Entry, ...]:
    analyses: dict[str, dict[Analysis, None]] = defaultdict(dict)
    frequencies: dict[str, float] = {}
    for word, frequency, analysis in rows:
        analyses[word][analysis] = None
        if frequency is not None:
            frequencies[word] = max(frequency, frequencies.get(word, frequency))

    return tuple(Entry(word, frequencies.get(word), tuple(analyses[word])) for word in sorted(analyses))


def read_lemmas(path: Path) -> set[str]:
    with path.open(encoding="utf-8") as source:
        return {unicodedata.normalize("NFC", line.strip()).casefold()
                for line in source if line.strip() and not line.lstrip().startswith("#")}


def remove_loanwords(
    entries: Iterable[Entry], loanwords: set[str], usual_loanwords: Iterable[str] = (),
) -> tuple[Entry, ...]:
    entries = tuple(entries)
    candidates = loanwords.difference(usual_loanwords)
    totals: dict[str, float] = defaultdict(float)
    for entry in entries:
        frequencies: dict[str, float] = {}
        for analysis in entry.analyses:
            lemma = analysis.lemma.casefold()
            if lemma not in candidates or analysis.frequency is None or analysis.category in {"NOM:pro", "ABR", "SIG"}:
                continue
            frequencies[lemma] = max(frequencies.get(lemma, 0), analysis.frequency)
        for lemma, frequency in frequencies.items():
            totals[lemma] += frequency
    excluded = {lemma for lemma in candidates if round(totals[lemma], 3) < COMMON_LOAN_MIN_FREQUENCY}
    filtered = []
    for entry in entries:
        analyses = tuple(analysis for analysis in entry.analyses if analysis.lemma.casefold() not in excluded)
        if analyses:
            filtered.append(replace(entry, analyses=analyses) if analyses != entry.analyses else entry)
    return tuple(filtered)


def write_dictionary(output: Path, entries: tuple[Entry, ...], exclusions: set[str]) -> None:
    grouped = defaultdict(list)
    for entry in entries:
        grouped[str(len(normalize_word(entry.word, ignore_accents=False)))].append({
            "word": entry.word,
            "frequency": entry.frequency,
            "analyses": [astuple(analysis) for analysis in entry.analyses],
        })

    document = {
        "format": LEXICON_FORMAT,
        "source": {"version": "4.15", "url": SOURCE_URL, "sha256": SOURCE_SHA256, "license": "CC BY-SA 4.0"},
        "exclusions": sorted(exclusions),
        "entries": grouped,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, delete=False) as temporary:
        temporary_path = Path(temporary.name)
    try:
        with (
            temporary_path.open("wb") as destination,
            gzip.GzipFile(filename="", mode="wb", fileobj=destination, mtime=0) as compressed,
            io.TextIOWrapper(compressed, encoding="utf-8", newline="\n") as stream,
        ):
            json.dump(document, stream, ensure_ascii=False, separators=(",", ":"))
        temporary_path.replace(output)
    finally:
        temporary_path.unlink(missing_ok=True)


def read_source_entries(archive: BinaryIO, words_dir: Path) -> tuple[Entry, ...]:
    if hashlib.file_digest(archive, "sha256").hexdigest() != SOURCE_SHA256:
        raise ValueError("L’empreinte SHA-256 de l’archive Lexique 4.15 ne correspond pas à la version attendue.")
    archive.seek(0)

    with (
        ZipFile(archive) as source,
        source.open(SOURCE_MEMBER) as member,
        io.TextIOWrapper(member, encoding="utf-8-sig", newline="") as lexical_data,
        (words_dir / "inclusions.tsv").open(encoding="utf-8") as inclusions,
    ):
        return build_entries(chain(read_lexique(lexical_data), read_inclusions(inclusions)))


def generate(archive: BinaryIO, output: Path, words_dir: Path) -> tuple[int, int, int]:
    original = read_source_entries(archive, words_dir)
    loanwords = read_lemmas(words_dir / LOANWORDS_FILENAME)
    usual = read_lemmas(words_dir / USUAL_LOANWORDS_FILENAME)
    entries = remove_loanwords(original, loanwords, usual)
    exclusions = read_exclusions(words_dir / "exclusions.txt", expand_ligatures=False)
    daily_exclusions = read_exclusions(words_dir / DAILY_EXCLUSIONS_PATH.name)
    lexicon = Lexicon(entries, exclusions=exclusions, daily_exclusions=daily_exclusions)
    daily_solutions = lexicon.daily_solutions()
    if not daily_solutions:
        raise ValueError("Le dictionnaire généré ne contient aucune solution quotidienne.")
    validator = lexicon.daily_validator()
    if not all(validator(normalize_word(word, ignore_accents=True)) for word in daily_solutions):
        raise ValueError("Une solution quotidienne manque dans le dictionnaire des propositions.")

    write_dictionary(output, entries, exclusions)
    return len(entries), len(daily_solutions), len(original) - len(entries)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="Archive officielle déjà téléchargée.")
    parser.add_argument("--output", type=Path, default=DEFAULT_LEXICON_PATH, help="Fichier JSON compressé à écrire.")
    args = parser.parse_args()

    try:
        if args.archive is None:
            with TemporaryFile() as archive, urlopen(SOURCE_URL, timeout=60) as response:
                shutil.copyfileobj(response, archive)
                archive.seek(0)
                counts = generate(archive, args.output, DEFAULT_LEXICON_PATH.parent)
        else:
            with args.archive.open("rb") as archive:
                counts = generate(archive, args.output, DEFAULT_LEXICON_PATH.parent)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"Génération du lexique impossible. {error}\n")

    graphies, daily_solutions, removed = counts
    print(f"{args.output} · {graphies:,} graphies et {daily_solutions:,} solutions quotidiennes "
          f"· {removed:,} graphies retirées par le filtre étymologique.")


if __name__ == "__main__":
    main()
