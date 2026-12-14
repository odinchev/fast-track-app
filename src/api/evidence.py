"""Findings, quotes and the source drawer, built only from the consent-safe views (SPEC §5, §8).

Rules enforced here:

* customer text and people are read through `v_spans_safe`, `v_people_safe` and the stats views
  only (never `people`, `spans` or `raw_records`);
* `person_id` is never selected, so it cannot reach a payload;
* every stored quote is re-verified with `verify_quote` against the current redacted span text
  before it is served (D-21). A failure is dropped and counted, never shown. A finding that loses
  every quote on one side is not served at all;
* a sensitive quote is never first (D-18), even if the stored ordinal says otherwise;
* a survey drawer holds the question and that one answer, nothing else (D-34), and no payload
  carries a response id, a timestamp or any grouping of one person's answers (D-35).
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from src.contracts import (
    RANK_WEIGHTS,
    AskAnswer,
    AskSentence,
    AskStatus,
    FindingOut,
    LabelKind,
    QuestionStat,
    QuoteOut,
    RankExplanation,
    SourceDrawer,
    SourceKind,
    SourceLine,
    Trust,
    redact_phones,
    verify_quote,
)

DRAWER_WINDOW = 5  # lines of context either side of the focus line
_SPAN_ID = re.compile(r"^s_[0-9a-f]{20}$")
COMPANY_LABEL = "Company profile"

_SPAN_COLUMNS = (
    "span_id, source_kind, text, lang, trust, occurred_at, seq, turn_time, speaker_label,"
    " speaker_label_kind, speaker_role, meeting_id, meeting_title, meeting_date, doc_id, doc_title,"
    " doc_kind, question_id, question_text, score, gloss_en, sensitive, injection_suspect,"
    " self_identifying"
)


def is_span_id(value: str) -> bool:
    return bool(_SPAN_ID.match(value))


@dataclass(slots=True)
class RenderStats:
    """Counters for what was withheld; reported through `quote_rejected` trace events."""

    quotes_rejected: int = 0
    findings_withheld: int = 0
    notes: list[str] = field(default_factory=list)


def _span_row(conn: sqlite3.Connection, span_id: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        f"SELECT {_SPAN_COLUMNS} FROM v_spans_safe WHERE span_id = ?",  # noqa: S608
        (span_id,),
    ).fetchone()
    return row


def _company_name(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT name FROM company LIMIT 1").fetchone()
    return str(row["name"]) if row else COMPANY_LABEL


def _label_kind(value: str | None) -> LabelKind | None:
    return LabelKind(value) if value else None


def quote_from_span(
    conn: sqlite3.Connection,
    span_id: str,
    quote_text: str,
    start: int,
    end: int,
    *,
    company_name: str | None = None,
) -> QuoteOut | None:
    """A verified `QuoteOut`, or None when the quote no longer matches its span (D-21)."""
    span = _span_row(conn, span_id)
    if span is None or not verify_quote(quote_text, span["text"], start, end):
        return None
    kind = SourceKind(span["source_kind"])
    survey = kind in (SourceKind.SURVEY_ANSWER, SourceKind.SURVEY_QUESTION)
    if kind is SourceKind.MEETING_TURN:
        source_title, occurred_on = span["meeting_title"], span["meeting_date"]
    elif kind is SourceKind.DOC_LINE:
        source_title = span["doc_title"]
        occurred_on = span["occurred_at"][:10] if span["occurred_at"] else None
    elif survey:
        source_title, occurred_on = span["question_text"], None
    else:
        source_title, occurred_on = company_name or _company_name(conn), None
    if span["speaker_label"] is not None:
        label = span["speaker_label"]
    elif kind is SourceKind.DOC_LINE:
        label = span["doc_title"]
    elif kind is SourceKind.SURVEY_QUESTION:
        label = "Survey question"
    else:
        label = COMPANY_LABEL
    lang = span["lang"]
    return QuoteOut(
        span_id=span["span_id"],
        text=quote_text,
        start=start,
        end=end,
        speaker_label=redact_phones(str(label or COMPANY_LABEL)),
        speaker_role=span["speaker_role"],
        label_kind=_label_kind(span["speaker_label_kind"]),
        source_kind=kind,
        source_title=redact_phones(str(source_title or "")),
        occurred_on=occurred_on,
        score=span["score"] if kind is SourceKind.SURVEY_ANSWER else None,
        lang="non_en" if lang == "non_en" else "en",
        gloss_en=redact_phones(span["gloss_en"]) if lang == "non_en" and span["gloss_en"] else None,
        sensitive=bool(span["sensitive"]),
        self_identifying=bool(span["self_identifying"]),
        injection_suspect=bool(span["injection_suspect"]),
        trust=Trust(span["trust"]),
    )


def _side_quotes(
    conn: sqlite3.Connection, finding_id: str, side: str, stats: RenderStats, company: str
) -> list[QuoteOut]:
    rows = conn.execute(
        "SELECT span_id, quote_start, quote_end, quote_text FROM finding_evidence"
        " WHERE finding_id = ? AND side = ? ORDER BY ordinal",
        (finding_id, side),
    ).fetchall()
    quotes: list[QuoteOut] = []
    for row in rows:
        quote = quote_from_span(
            conn,
            row["span_id"],
            row["quote_text"],
            row["quote_start"],
            row["quote_end"],
            company_name=company,
        )
        if quote is None:
            stats.quotes_rejected += 1
        else:
            quotes.append(quote)
    # D-18: never lead with a sensitive quote (stable: keeps the stored order otherwise).
    return sorted(quotes, key=lambda q: q.sensitive)


def _question_ids(raw: str) -> list[str]:
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    return [q for q in parsed if isinstance(q, str)][:20]


def _stats_for(conn: sqlite3.Connection, question_ids: list[str]) -> list[QuestionStat]:
    out: list[QuestionStat] = []
    for qid in question_ids:
        q = conn.execute(
            "SELECT question_id, text, topic FROM survey_questions WHERE question_id = ?", (qid,)
        ).fetchone()
        if q is None:
            continue
        cohorts: dict[str, sqlite3.Row] = {
            r["cohort"]: r
            for r in conn.execute(
                "SELECT cohort, n, mean_score FROM v_question_stats WHERE question_id = ?", (qid,)
            )
        }
        lead, team = cohorts.get("leadership"), cohorts.get("team")
        lead_mean = lead["mean_score"] if lead else None
        team_mean = team["mean_score"] if team else None
        gap = (
            round(lead_mean - team_mean, 2)
            if lead_mean is not None and team_mean is not None
            else None
        )
        out.append(
            QuestionStat(
                question_id=q["question_id"],
                question_text=redact_phones(q["text"]),
                topic=q["topic"],
                leadership_n=lead["n"] if lead else 0,
                leadership_mean=lead_mean,
                team_n=team["n"] if team else 0,
                team_mean=team_mean,
                gap=gap,
            )
        )
    return out


def cited_by_published_finding(conn: sqlite3.Connection, span_id: str) -> bool:
    """Is this span cited by a published, ranked finding with a quote that still verifies?

    One indexed lookup plus one `verify_quote`; it deliberately does not rebuild every finding.
    """
    rows = conn.execute(
        "SELECT e.quote_text, e.quote_start, e.quote_end FROM finding_evidence e"
        " JOIN findings f ON f.finding_id = e.finding_id"
        " WHERE e.span_id = ? AND f.status = 'published' AND f.rank IS NOT NULL",
        (span_id,),
    ).fetchall()
    if not rows:
        return False
    span = conn.execute("SELECT text FROM v_spans_safe WHERE span_id = ?", (span_id,)).fetchone()
    return span is not None and any(
        verify_quote(r["quote_text"], span["text"], r["quote_start"], r["quote_end"]) for r in rows
    )


def build_findings(conn: sqlite3.Connection) -> tuple[list[FindingOut], RenderStats]:
    """Published findings in rank order, with every quote re-verified."""
    stats = RenderStats()
    company = _company_name(conn)
    findings: list[FindingOut] = []
    rows = conn.execute(
        "SELECT finding_id, rank, rank_score, score_gap, team_breadth, team_size, specificity,"
        " title, topic, leadership_position, team_reality, question_ids FROM findings"
        " WHERE status = 'published' AND rank IS NOT NULL ORDER BY rank, finding_id"
    ).fetchall()
    for row in rows:
        lead = _side_quotes(conn, row["finding_id"], "leadership", stats, company)
        team = _side_quotes(conn, row["finding_id"], "team", stats, company)
        if not lead or not team:  # a finding needs verified evidence on both sides
            stats.findings_withheld += 1
            continue
        findings.append(
            FindingOut(
                finding_id=row["finding_id"],
                rank=row["rank"],
                title=redact_phones(row["title"]),
                topic=row["topic"],
                leadership_position=redact_phones(row["leadership_position"]),
                team_reality=redact_phones(row["team_reality"]),
                leadership_quotes=lead,
                team_quotes=team,
                stats=_stats_for(conn, _question_ids(row["question_ids"])),
                rank_explanation=RankExplanation(
                    score=row["rank_score"],
                    score_gap=row["score_gap"],
                    team_breadth=row["team_breadth"],
                    team_size=row["team_size"],
                    specificity=row["specificity"],
                    weights=dict(RANK_WEIGHTS),
                ),
            )
        )
    return findings, stats


# --------------------------------------------------------------------------- source drawer


def _line(row: sqlite3.Row | dict[str, Any], *, focus: bool, label: str | None) -> SourceLine:
    return SourceLine(
        span_id=row["span_id"],
        label=redact_phones(label) if label else None,
        time=row["turn_time"],
        text=redact_phones(row["text"]),
        is_focus=focus,
        sensitive=bool(row["sensitive"]),  # D-18: context lines collapse like quotes
        lang="non_en" if row["lang"] == "non_en" else "en",  # C4
    )


def build_drawer(conn: sqlite3.Connection, span_id: str) -> SourceDrawer | None:
    """Context for one span, rebuilt from redacted text and consent labels (D-34)."""
    focus = _span_row(conn, span_id)
    if focus is None:
        return None
    kind = SourceKind(focus["source_kind"])
    attendees: list[str] = []
    subtitle: str | None
    lines: list[SourceLine]

    if kind is SourceKind.MEETING_TURN:
        title = focus["meeting_title"]
        subtitle = focus["meeting_date"]
        attendees = [
            redact_phones(r["display_label"])
            for r in conn.execute(
                "SELECT ps.display_label FROM meeting_attendees a"
                " JOIN v_people_safe ps ON ps.person_id = a.person_id"
                " WHERE a.meeting_id = ? ORDER BY a.ordinal",
                (focus["meeting_id"],),
            )
        ]
        neighbours = conn.execute(
            f"SELECT {_SPAN_COLUMNS} FROM v_spans_safe WHERE meeting_id = ?"  # noqa: S608
            " AND seq BETWEEN ? AND ? ORDER BY seq",
            (focus["meeting_id"], focus["seq"] - DRAWER_WINDOW, focus["seq"] + DRAWER_WINDOW),
        ).fetchall()
        lines = [
            _line(r, focus=r["span_id"] == span_id, label=r["speaker_label"]) for r in neighbours
        ]
    elif kind is SourceKind.DOC_LINE:
        title = focus["doc_title"]
        subtitle = "External document" if focus["trust"] == "external" else "Internal document"
        neighbours = conn.execute(
            f"SELECT {_SPAN_COLUMNS} FROM v_spans_safe WHERE doc_id = ?"  # noqa: S608
            " AND seq BETWEEN ? AND ? ORDER BY seq",
            (focus["doc_id"], focus["seq"] - DRAWER_WINDOW, focus["seq"] + DRAWER_WINDOW),
        ).fetchall()
        lines = [_line(r, focus=r["span_id"] == span_id, label=None) for r in neighbours]
    elif kind is SourceKind.SURVEY_ANSWER:
        # D-34/D-35: the question and this one answer. No timestamp, order or other answers.
        title = focus["question_text"]
        subtitle = "Survey answer"
        question = conn.execute(
            f"SELECT {_SPAN_COLUMNS} FROM v_spans_safe"  # noqa: S608
            " WHERE source_kind = 'survey_question' AND question_id = ?",
            (focus["question_id"],),
        ).fetchone()
        lines = []
        if question is not None:
            lines.append(_line(question, focus=False, label="Question"))
        elif focus["question_text"]:
            lines.append(
                SourceLine(
                    span_id=None,
                    label="Question",
                    time=None,
                    text=redact_phones(focus["question_text"]),
                    is_focus=False,
                )
            )
        lines.append(_line(focus, focus=True, label=focus["speaker_label"]))
    elif kind is SourceKind.SURVEY_QUESTION:
        title = focus["question_text"] or "Survey question"
        subtitle = "Survey question"
        lines = [_line(focus, focus=True, label="Question")]
    else:
        title = _company_name(conn)
        subtitle = COMPANY_LABEL
        lines = [_line(focus, focus=True, label=None)]

    return SourceDrawer(
        focus_span_id=focus["span_id"],
        source_kind=kind,
        title=redact_phones(str(title or "")),
        subtitle=redact_phones(subtitle) if subtitle else None,
        attendees=attendees,
        lines=lines,
        trust=Trust(focus["trust"]),
        injection_suspect=bool(focus["injection_suspect"]),
    )


# --------------------------------------------------------------------------- Ask answers


def _sensitive_last(citations: list[QuoteOut]) -> list[QuoteOut]:
    return sorted(citations, key=lambda c: c.sensitive)  # stable: D-18, never lead with one


def reverify_answer(conn: sqlite3.Connection, answer: AskAnswer) -> tuple[AskAnswer, int]:
    """Defence in depth for `AskEngine` output (D-21, D-68, SPEC §5).

    * a status other than `answered` never carries sentences;
    * each citation is re-checked against its span; failures are dropped and counted;
    * a sentence left without citations is dropped; an answer left with no sentence becomes
      `insufficient_evidence`;
    * a sensitive citation is never first, inside a sentence or across the answer (D-18);
    * phone-like text is redacted in every sentence and message.
    Returns the answer to serve and how many citations were rejected.
    """
    message = redact_phones(answer.message) if answer.message else answer.message
    if answer.status is not AskStatus.ANSWERED:
        return answer.model_copy(update={"sentences": [], "message": message}), 0
    rejected = 0
    sentences: list[AskSentence] = []
    for sentence in answer.sentences:
        kept: list[QuoteOut] = []
        for citation in sentence.citations:
            checked = quote_from_span(
                conn, citation.span_id, citation.text, citation.start, citation.end
            )
            if checked is None:
                rejected += 1
            else:
                kept.append(checked)
        if kept:
            sentences.append(
                AskSentence(text=redact_phones(sentence.text), citations=_sensitive_last(kept))
            )
    sentences.sort(key=lambda s: s.citations[0].sensitive)
    if not sentences:
        return (
            answer.model_copy(
                update={
                    "status": AskStatus.INSUFFICIENT_EVIDENCE,
                    "sentences": [],
                    "message": "The evidence does not support an answer to that question.",
                }
            ),
            rejected,
        )
    return answer.model_copy(update={"sentences": sentences, "message": message}), rejected
