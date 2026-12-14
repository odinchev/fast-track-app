"""Detect client-pack text copied into repository files (CLAUDE.md rule 2).

Builds a fingerprint of the pack(s): every 7-word sequence of free text, every full name in a
people file, and every phone number. Then it checks files for any of them. Output names files
and counts only, never the matched text.

    python scripts/leakscan.py [--pack DIR ...] [--staged | --tracked | FILE ...]

Pack roots default to every directory under <repo>/data/. With no pack available (e.g. CI without
secrets) it prints a notice and exits 0. Exit 1 = leak found. Standard library only.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import subprocess
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SHINGLE = 7
TEXT_SUFFIXES = {".csv", ".txt", ".md", ".json", ".tsv"}
SKIP_PARTS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "var",
    ".cache",
    "dist",
    "data",
    "__pycache__",
}
_WORD = re.compile(r"\w+", re.UNICODE)
_PHONE_CANDIDATE = re.compile(r"(?:\+|00)?\(?\d(?:[ \t().\-/]{0,3}\d){8,16}")
_DATE_LIKE = re.compile(r"\d{4}[-./]\d{1,2}[-./]\d{1,2}|\d{1,2}[-./]\d{1,2}[-./]\d{2,4}")
_NAME_COLUMNS = {"name", "full_name", "fullname", "employee_name"}


def words(text: str) -> list[str]:
    return [w.casefold() for w in _WORD.findall(text)]


def shingles(text: str, size: int = SHINGLE) -> set[str]:
    ws = words(text)
    return {" ".join(ws[i : i + size]) for i in range(len(ws) - size + 1)}


def phone_digits(text: str) -> set[str]:
    found = set()
    for match in _PHONE_CANDIDATE.finditer(text):
        candidate = match.group()
        if _DATE_LIKE.search(candidate):
            continue
        digits = re.sub(r"\D", "", candidate)
        if 9 <= len(digits) <= 15:
            found.add(digits)
    return found


@dataclass
class Corpus:
    shingles: set[str] = field(default_factory=set)
    names: set[str] = field(default_factory=set)
    phones: set[str] = field(default_factory=set)
    # Record identifiers (person/response ids) and dated meeting file stems: metadata that
    # still identifies client records (D-69).
    ids: set[str] = field(default_factory=set)

    def add_text(self, text: str) -> None:
        self.shingles |= shingles(text)
        self.phones |= phone_digits(text)

    @property
    def empty(self) -> bool:
        return not (self.shingles or self.names or self.phones or self.ids)


@dataclass(frozen=True)
class Hits:
    sequences: int = 0
    names: int = 0
    phones: int = 0
    ids: int = 0

    @property
    def any(self) -> bool:
        return bool(self.sequences or self.names or self.phones or self.ids)

    def describe(self) -> str:
        parts = []
        if self.sequences:
            parts.append(f"{self.sequences} copied {SHINGLE}-word sequence(s)")
        if self.names:
            parts.append(f"{self.names} full name(s) from a people file")
        if self.phones:
            parts.append(f"{self.phones} phone number(s)")
        if self.ids:
            parts.append(f"{self.ids} record id(s) or file name(s) from the pack")
        return ", ".join(parts)


_ID_COLUMNS = frozenset({"person_id", "response_id", "manager_id"})
# Ids with a letter prefix and 3+ digits (e.g. P-901, R-901). Short generic ids (Q01) are skipped.
_ID_SHAPE = re.compile(r"[A-Za-z]{1,3}-?\d{3,}")
_DATED_STEM = re.compile(r"^\d{4}-\d{2}-\d{2}-\w")


def _walk_json(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _walk_json(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_json(item)


def build_corpus(pack_roots: Iterable[Path]) -> Corpus:
    corpus = Corpus()
    for root in pack_roots:
        for path in sorted(p for p in root.rglob("*") if p.is_file()):
            if _DATED_STEM.match(path.stem):
                corpus.ids.add(path.stem.casefold())
            if path.suffix.lower() not in TEXT_SUFFIXES:
                continue
            try:
                text = path.read_text(encoding="utf-8-sig")
            except (UnicodeDecodeError, OSError):
                continue
            if path.suffix.lower() in {".csv", ".tsv"}:
                delimiter = "\t" if path.suffix.lower() == ".tsv" else ","
                reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
                for row in reader:
                    for column, cell in row.items():
                        if not isinstance(cell, str) or not cell.strip():
                            continue
                        corpus.add_text(cell)
                        if column and column.strip().casefold() in _NAME_COLUMNS:
                            name = " ".join(cell.split())
                            if len(name.split()) >= 2:
                                corpus.names.add(name.casefold())
                        if column and column.strip().casefold() in _ID_COLUMNS:
                            ident = cell.strip()
                            if _ID_SHAPE.fullmatch(ident):
                                corpus.ids.add(ident.casefold())
            elif path.suffix.lower() == ".json":
                try:
                    for string in _walk_json(json.loads(text)):
                        corpus.add_text(string)
                except json.JSONDecodeError:
                    corpus.add_text(text)
            else:
                for line in text.splitlines():
                    corpus.add_text(line)
    return corpus


def default_pack_roots(repo: Path = REPO_ROOT) -> list[Path]:
    data = repo / "data"
    return sorted(p for p in data.iterdir() if p.is_dir()) if data.is_dir() else []


def scan_text(text: str, corpus: Corpus) -> Hits:
    sequences = len(shingles(text) & corpus.shingles)
    folded = " ".join(text.split()).casefold()
    names = sum(1 for name in corpus.names if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", folded))
    phones = len(phone_digits(text) & corpus.phones)
    ids = sum(
        1 for ident in corpus.ids if re.search(rf"(?<![\w-]){re.escape(ident)}(?![\w-])", folded)
    )
    return Hits(sequences, names, phones, ids)


def _git(args: list[str], cwd: Path) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", check=True
    )
    return result.stdout


def _skippable(rel: str) -> bool:
    parts = set(Path(rel).parts)
    return bool(parts & SKIP_PARTS) or rel.lower().endswith(".pdf")


def _targets(args: argparse.Namespace, cwd: Path) -> Iterator[tuple[str, str]]:
    if args.staged:
        names = _git(["diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"], cwd)
        for rel in filter(None, names.split("\0")):
            if not _skippable(rel):
                try:
                    yield rel, _git(["show", f":{rel}"], cwd)
                except (subprocess.CalledProcessError, UnicodeDecodeError):
                    continue
        return
    paths = filter(None, _git(["ls-files", "-z"], cwd).split("\0")) if args.tracked else args.files
    for rel in paths:
        if _skippable(rel):
            continue
        path = cwd / rel
        try:
            yield rel, path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--pack", action="append", type=Path, help="pack root (repeatable)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--staged", action="store_true", help="scan the staged versions")
    mode.add_argument("--tracked", action="store_true", help="scan every tracked file")
    parser.add_argument("files", nargs="*", help="files to scan (relative to the repo)")
    args = parser.parse_args(argv)

    roots = args.pack or default_pack_roots()
    corpus = build_corpus(roots)
    if corpus.empty:
        print("leakscan: no client pack available; skipped")
        return 0
    leaks = 0
    for rel, text in _targets(args, Path.cwd()):
        hits = scan_text(text, corpus)
        if hits.any:
            leaks += 1
            print(f"leakscan: {rel}: {hits.describe()}")
    if leaks:
        print(f"leakscan: client text found in {leaks} file(s); replace it with synthetic text.")
        return 1
    print("leakscan: clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
