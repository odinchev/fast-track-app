"""Byte and text handling: strict UTF-8, newline styles, physical lines and RFC 4180 CSV.

All offsets are Python `str` indices (code points) into text that has already been decoded
and had its BOM removed. Terminators are never part of a record's text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_BOM = b"\xef\xbb\xbf"
_TERMINATOR = re.compile(r"\r\n|\n|\r")


@dataclass(frozen=True, slots=True)
class Decoded:
    text: str
    had_bom: bool
    newline: str  # lf | crlf | cr | mixed | none


def decode_strict(data: bytes) -> Decoded | None:
    """Strict UTF-8 with a leading BOM stripped. None when the bytes are not valid UTF-8."""
    had_bom = data.startswith(_BOM)
    try:
        text = data[len(_BOM) :].decode("utf-8") if had_bom else data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return Decoded(text=text, had_bom=had_bom, newline=newline_style(text))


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

    @property
    def is_blank(self) -> bool:
        return self.raw == ""

    def values(self) -> list[str]:
        return [f.value for f in self.fields]


class CsvMalformedError(ValueError):
    """The file ends inside a quoted field."""


def parse_csv(text: str) -> list[CsvRecord]:
    """RFC 4180: quoted fields may hold commas, doubled quotes and line breaks.

    Lenient where the standard is silent: a quote inside an unquoted field is literal and
    text after a closing quote is appended. An unterminated quoted field raises
    CsvMalformedError.
    """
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
                    raise CsvMalformedError
            while i < n and text[i] not in ",\r\n":
                value.append(text[i])
                i += 1
            fields.append(Field("".join(value), field_start - rec_start, i - rec_start))
            if i < n and text[i] == ",":
                i += 1
                continue
            break
        raw = text[rec_start:i]
        line_end = line
        if i < n:  # at a terminator
            i += 2 if text.startswith("\r\n", i) else 1
            line += 1
        records.append(CsvRecord(ordinal, line_start, line_end, raw, tuple(fields)))
    return records
