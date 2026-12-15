"""Byte and text handling: strict UTF-8, newline styles, physical lines and RFC 4180 CSV.

All offsets are Python `str` indices (code points) into text that has already been decoded
and had its BOM removed. Terminators are never part of a record's text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_BOM = b"\xef\xbb\xbf"
_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")
_UTF8_MULTIBYTE = re.compile(
    rb"[\xc2-\xdf][\x80-\xbf]|[\xe0-\xef][\x80-\xbf]{2}|[\xf0-\xf4][\x80-\xbf]{3}"
)
_HIGH_BYTE = re.compile(rb"[\x80-\xff]")
_TERMINATOR = re.compile(r"\r\n|\n|\r")


@dataclass(frozen=True, slots=True)
class Decoded:
    text: str
    had_bom: bool
    newline: str  # lf | crlf | cr | mixed | none
    encoding: str = "utf-8"  # utf-8 | utf-16 | cp1252


def decode_strict(data: bytes) -> Decoded | None:
    """Strict UTF-8 with a leading BOM stripped. None when the bytes are not valid UTF-8."""
    had_bom = data.startswith(_BOM)
    try:
        text = data[len(_BOM) :].decode("utf-8") if had_bom else data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return Decoded(text=text, had_bom=had_bom, newline=newline_style(text))


def _mostly_utf8(data: bytes) -> bool:
    """True when at least half of the bytes >= 0x80 sit in valid UTF-8 multi-byte sequences.

    A UTF-8 file with a stray byte has nearly all of them in sequences; a cp1252 file has few,
    and only by accident (such as `ß` followed by a closing curly quote). Half is the midpoint.
    """
    in_sequences = sum(len(m.group()) for m in _UTF8_MULTIBYTE.finditer(data))
    return in_sequences * 2 >= len(_HIGH_BYTE.findall(data))


def decode_spreadsheet(data: bytes) -> Decoded | None:
    """Decoding for CSV exports: UTF-8 first, then a UTF-16 BOM, then Windows-1252 (unless the
    bytes look mostly like damaged UTF-8).

    The caller records a warning whenever `encoding` is not utf-8. None when no choice fits.
    """
    if (strict := decode_strict(data)) is not None:
        return strict
    try:
        if data.startswith(_UTF16_BOMS):
            text, encoding = data.decode("utf-16"), "utf-16"  # the BOM picks the byte order
        elif _mostly_utf8(data):
            return None  # UTF-8 with damage: reading it as cp1252 would turn names into mojibake
        else:
            text, encoding = data.decode("cp1252"), "cp1252"
    except UnicodeDecodeError:
        return None
    return Decoded(text, data.startswith(_UTF16_BOMS), newline_style(text), encoding)


def newline_style(text: str) -> str:
    crlf = lf = cr = 0
    for m in _TERMINATOR.finditer(text):
        kind = m.group()
        if kind == "\r\n":
            crlf += 1
        elif kind == "\n":
            lf += 1
        else:
            cr += 1
    kinds = [name for name, n in (("crlf", crlf), ("lf", lf), ("cr", cr)) if n]
    if not kinds:
        return "none"
    return kinds[0] if len(kinds) == 1 else "mixed"


@dataclass(frozen=True, slots=True)
class Line:
    number: int  # 1-based physical line
    text: str  # without terminator


def split_lines(text: str) -> list[Line]:
    """Physical lines. A terminator at the very end does not start another line."""
    lines: list[Line] = []
    pos = 0
    number = 1
    for m in _TERMINATOR.finditer(text):
        lines.append(Line(number, text[pos : m.start()]))
        pos = m.end()
        number += 1
    if pos < len(text):
        lines.append(Line(number, text[pos:]))
    return lines


@dataclass(frozen=True, slots=True)
class Field:
    value: str  # decoded cell
    start: int  # offsets of the raw cell (quotes included) inside CsvRecord.raw
    end: int


@dataclass(frozen=True, slots=True)
class CsvRecord:
    ordinal: int  # 1-based record number in the file (blank lines count)
    line_start: int
    line_end: int
    raw: str  # exact record text, terminator removed
    fields: tuple[Field, ...]
    malformed: bool = False  # an unterminated quote; `fields` is a naive split of line 1
    directive: bool = False  # an Excel `sep=X` line: structure, not data

    @property
    def is_blank(self) -> bool:
        """Carries no data: an empty line or a `sep=X` directive."""
        return self.raw == "" or self.directive

    def values(self) -> list[str]:
        return [f.value for f in self.fields]


_SEP_LINE = re.compile(r"sep=(.)\Z", re.DOTALL)
_DELIMITERS = (",", ";", "\t")
_HEADER_SEPARATORS = re.compile(r"[\s-]+")


def normalise_header(cell: str) -> str:
    """Column name as matched by the loaders: lowercase, trimmed, spaces and hyphens as `_`."""
    return _HEADER_SEPARATORS.sub("_", cell.strip().casefold())


def sep_directive(first_line: str) -> str | None:
    """The delimiter named by an Excel `sep=X` first line, else None."""
    m = _SEP_LINE.match(first_line)
    return m[1] if m and m[1] in _DELIMITERS else None


def sniff_delimiter(header_line: str) -> str:
    """The most frequent of , ; tab outside quotes in the header line (comma on a tie)."""
    counts = dict.fromkeys(_DELIMITERS, 0)
    quoted = False
    for ch in header_line:
        if ch == '"':
            quoted = not quoted
        elif not quoted and ch in counts:
            counts[ch] += 1
    best = max(counts.values())
    return next(d for d in _DELIMITERS if counts[d] == best) if best else ","


def is_junk_line(line: str) -> bool:
    """Whitespace and delimiters only: what spreadsheets leave above a header."""
    return not line.strip(" \t,;")


def csv_dialect(text: str) -> tuple[str, bool]:
    """(delimiter, has a leading `sep=X` line): the directive wins over sniffing."""
    lines = split_lines(text)
    named = sep_directive(lines[0].text) if lines else None
    body = lines[1:] if named else lines
    header = next((ln.text for ln in body if not is_junk_line(ln.text)), "")
    return named or sniff_delimiter(header), named is not None


def header_columns(header_raw: str) -> tuple[str, list[str]]:
    """(delimiter, normalised column names) of a stored header record."""
    delimiter = sniff_delimiter(header_raw)
    records = parse_csv(header_raw, delimiter)
    return delimiter, [normalise_header(f.value) for f in records[0].fields] if records else []


class CsvMalformedError(ValueError):
    """The file ends inside a quoted field."""


def _malformed_first_line(
    text: str, start: int, ordinal: int, line: int, delimiter: str
) -> tuple[CsvRecord, int]:
    """The record for the line where an unterminated quote opened, and where the next begins."""
    m = _TERMINATOR.search(text, start)
    end, next_start = (m.start(), m.end()) if m else (len(text), len(text))
    raw = text[start:end]
    naive = tuple(Field(v, 0, 0) for v in raw.split(delimiter))
    return CsvRecord(ordinal, line, line, raw, naive, malformed=True), next_start


def _is_whole_record(line: str, delimiter: str, width: int) -> bool:
    try:
        records = parse_csv(line, delimiter)
    except CsvMalformedError:
        return False
    return len(records) == 1 and len(records[0].fields) == width


def _looks_like_swallowed_rows(raw: str, delimiter: str, width: int) -> bool:
    """True when a multi-line record is probably a stray quote that ate the rows after it.

    The simplest safe test: some later line of the record is, on its own, a complete record of
    the header's width. A real multi-line answer rarely has exactly that many delimiters on one
    continuation line; when it does, the cost is a loud quarantine, never a silent merge.
    """
    return width > 1 and any(
        _is_whole_record(line, delimiter, width) for line in _TERMINATOR.split(raw)[1:]
    )


def _header_width(records: list[CsvRecord]) -> int:
    """Field count of the first record that is neither blank, junk nor an Excel `sep=X` line."""
    first = next(
        (
            r
            for r in records
            if not is_junk_line(r.raw) and not (r.ordinal == 1 and sep_directive(r.raw))
        ),
        None,
    )
    return len(first.fields) if first else 0


def parse_csv(text: str, delimiter: str = ",", *, isolate: bool = False) -> list[CsvRecord]:
    """RFC 4180: quoted fields may hold commas, doubled quotes and line breaks.

    Lenient where the standard is silent: a quote inside an unquoted field is literal and
    text after a closing quote is appended. A quoted field that never closes raises
    CsvMalformedError, or with `isolate` becomes one malformed record holding just the line
    where the quote opened, and parsing resumes on the next line. Also with `isolate`, a record
    that spans lines and either has a different field count from the header or contains a later
    line that is itself a whole record is taken to be a stray quote, and is split the same way.
    """
    stops = delimiter + "\r\n"
    records: list[CsvRecord] = []
    n = len(text)
    i = 0
    line = 1
    ordinal = 0
    while i < n:
        ordinal += 1
        rec_start = i
        line_start = line
        fields: list[Field] = []
        unterminated = False
        while True:
            field_start = i
            value: list[str] = []
            if i < n and text[i] == '"':
                i += 1
                closed = False
                while i < n:
                    ch = text[i]
                    if ch == '"':
                        if i + 1 < n and text[i + 1] == '"':
                            value.append('"')
                            i += 2
                            continue
                        i += 1
                        closed = True
                        break
                    if ch == "\r":
                        if i + 1 < n and text[i + 1] == "\n":
                            value.append("\r\n")
                            i += 2
                        else:
                            value.append("\r")
                            i += 1
                        line += 1
                        continue
                    if ch == "\n":
                        line += 1
                    value.append(ch)
                    i += 1
                if not closed:
                    if not isolate:
                        raise CsvMalformedError
                    unterminated = True
                    break
            while i < n and text[i] not in stops:
                value.append(text[i])
                i += 1
            fields.append(Field("".join(value), field_start - rec_start, i - rec_start))
            if i < n and text[i] == delimiter:
                i += 1
                continue
            break
        width = _header_width(records)
        if (
            isolate
            and width
            and line > line_start
            and (
                len(fields) != width
                or _looks_like_swallowed_rows(text[rec_start:i], delimiter, width)
            )
        ):
            unterminated = True  # a stray quote closed by a later line's quote
        if unterminated:
            record, i = _malformed_first_line(text, rec_start, ordinal, line_start, delimiter)
            records.append(record)
            line = line_start + 1
            continue
        raw = text[rec_start:i]
        line_end = line
        if i < n:  # at a terminator
            i += 2 if text.startswith("\r\n", i) else 1
            line += 1
        records.append(CsvRecord(ordinal, line_start, line_end, raw, tuple(fields)))
    return records
