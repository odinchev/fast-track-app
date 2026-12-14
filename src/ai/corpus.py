"""Read access to customer text, only through the consent-safe views (SPEC §5).

`person_id` here is for server-side grouping (breadth, owner mapping). It never goes into a
prompt, a tool result or an output.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

from src.contracts import Side, SourceKind, Trust, redact_phones

_SLUG = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True, slots=True)
class SpanRow:
    span_id: str
    source_kind: str
    text: str
    text_sha256: str
    lang: str
    trust: str
    is_leadership: bool
    person_id: str | None
    seq: int | None
    occurred_at: str | None
    speaker_label: str | None
    speaker_label_kind: str | None
    speaker_role: str | None
    meeting_id: str | None
    meeting_title: str | None
    meeting_date: str | None
    turn_time: str | None
    doc_id: str | None
    doc_title: str | None
    doc_kind: str | None
    question_id: str | None
    question_text: str | None
    question_topic: str | None
    score: int | None
    gloss_en: str | None
    sensitive: bool
    injection_suspect: bool
    self_identifying: bool


_COLUMNS = (
    "span_id, source_kind, text, text_sha256, lang, trust, is_leadership, person_id, seq,"
    " occurred_at, speaker_label, speaker_label_kind, speaker_role, meeting_id, meeting_title,"
    " meeting_date, turn_time, doc_id, doc_title, doc_kind, question_id, question_text,"
    " question_topic, score, gloss_en, sensitive, injection_suspect, self_identifying"
)
SELECT_SPANS = f"SELECT {_COLUMNS} FROM v_spans_safe"  # noqa: S608  # constant column list


def _row(r: sqlite3.Row) -> SpanRow:
    return SpanRow(
        span_id=r["span_id"],
        source_kind=r["source_kind"],
        text=r["text"],
        text_sha256=r["text_sha256"],
        lang=r["lang"],
        trust=r["trust"],
        is_leadership=bool(r["is_leadership"]),
        person_id=r["person_id"],
        seq=r["seq"],
        occurred_at=r["occurred_at"],
        speaker_label=r["speaker_label"],
        speaker_label_kind=r["speaker_label_kind"],
        speaker_role=r["speaker_role"],
        meeting_id=r["meeting_id"],
        meeting_title=r["meeting_title"],
        meeting_date=r["meeting_date"],
        turn_time=r["turn_time"],
        doc_id=r["doc_id"],
        doc_title=r["doc_title"],
        doc_kind=r["doc_kind"],
        question_id=r["question_id"],
        question_text=r["question_text"],
        question_topic=r["question_topic"],
        score=r["score"],
        gloss_en=r["gloss_en"],
        sensitive=bool(r["sensitive"]),
        injection_suspect=bool(r["injection_suspect"]),
        self_identifying=bool(r["self_identifying"]),
    )


def load_spans(conn: sqlite3.Connection) -> list[SpanRow]:
    rows = conn.execute(f"{SELECT_SPANS} ORDER BY span_id").fetchall()
    return [_row(r) for r in rows]


def load_spans_by_ids(conn: sqlite3.Connection, span_ids: Iterable[str]) -> dict[str, SpanRow]:
    out: dict[str, SpanRow] = {}
    for span_id in span_ids:
        r = conn.execute(f"{SELECT_SPANS} WHERE span_id = ?", (span_id,)).fetchone()
        if r is not None:
            out[span_id] = _row(r)
    return out


def side_of(span: SpanRow) -> Side | None:
    """SPEC §6.3. External documents are never evidence for either side (D-12)."""
    if span.trust == Trust.EXTERNAL.value:
        return None
    kind = span.source_kind
    if kind == SourceKind.SURVEY_ANSWER.value:
        return Side.LEADERSHIP if span.is_leadership else Side.TEAM
    if kind == SourceKind.MEETING_TURN.value:
        return Side.LEADERSHIP if span.is_leadership else None
    if kind in (SourceKind.DOC_LINE.value, SourceKind.COMPANY_ITEM.value):
        return Side.LEADERSHIP
    return None


def slugify(value: str, *, fallback: str = "general", limit: int = 40) -> str:
    slug = _SLUG.sub("-", value.casefold()).strip("-")[:limit].strip("-")
    return slug or fallback


def clean_text(text: str | None, limit: int) -> str:
    """A model-written string made safe to store or show: phones redacted, whitespace folded,
    and empty when it carries an untrusted-data wrapper (second-order injection, D-37)."""
    out = " ".join(redact_phones(text or "").split())[:limit]
    return "" if "untrusted_data" in out.casefold() else out
