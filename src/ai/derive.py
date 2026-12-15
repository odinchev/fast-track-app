"""Derive: the model pipeline from verified spans to ranked broken links (SPEC §6).

extract (Haiku) and analyze_answers (Haiku) -> synthesize (Sonnet) -> verify and side rules
-> runtime judge (Haiku) -> deterministic rank. Every quote is located with
`contracts.locate_quote` and only the source slice is stored. Every call writes `input_to`
lineage edges, so `v_lineage_orphans` stays empty (SPEC §6.5).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from src.contracts import (
    FINDINGS_TARGET,
    LOW_SCORE_MAX,
    CommitmentKind,
    DeriveReport,
    LlmPurpose,
    LlmStatus,
    NodeType,
    OwnerStatus,
    RankInputs,
    Settings,
    Side,
    SourceKind,
    TraceEvent,
    locate_quote,
    node_key,
    rank_score,
    sha256_text,
    utc_now_iso,
)

from .client import (
    CallResult,
    CallSpec,
    Fingerprint,
    LlmClient,
    Transport,
    make_transport,
)
from .corpus import SpanRow, clean_text, load_spans, side_of, slugify
from .prompts import PROMPT_VERSION, process_nonce
from .prompts import analyze as analyze_prompt
from .prompts import extract as extract_prompt
from .prompts import judge as judge_prompt
from .prompts import synthesize as synth_prompt
from .schemas import (
    AnalyzeOut,
    ExtractOut,
    JudgeOut,
    RepairOut,
    SynthCandidate,
    SynthOut,
)

_TRACE = logging.getLogger("ft.trace")
ANSWERS_PER_CALL = 40
CLAIMS_PER_QUESTION = 25
MAX_QUOTES_PER_SIDE = 3
_LANG = re.compile(r"^[a-z]{2,3}$")


class DeriveError(RuntimeError):
    """A run cannot start (for example no ingest run exists). Messages carry no customer text."""


@dataclass(slots=True)
class _Quote:
    span_id: str
    start: int
    end: int
    text: str
    sensitive: bool
    person_id: str | None
    question_id: str | None
    commitment_id: str | None = None


@dataclass(slots=True)
class _Candidate:
    index: int
    cand: SynthCandidate
    leadership: list[_Quote] = field(default_factory=list)
    team: list[_Quote] = field(default_factory=list)
    question_ids: list[str] = field(default_factory=list)
    commitment_ids: list[str] = field(default_factory=list)
    drop_reason: str | None = None
    faithfulness: str = "unchecked"
    judged: bool = False


@dataclass(slots=True)
class _Ctx:
    conn: sqlite3.Connection
    client: LlmClient
    settings: Settings
    run_id: str
    spans: list[SpanRow]
    by_id: dict[str, SpanRow]
    nonce: str
    t_start: float
    offset_ms: int
    measured_before: bool  # run totals already describe a complete first derive: keep them
    quotes_rejected: int = 0
    findings_published: int = 0
    findings_dropped: int = 0
    first_finding_ms: int | None = None
    failed_calls: int = 0
    notes: list[str] = field(default_factory=list)
    keys: set[str] = field(default_factory=set)

    def elapsed_ms(self) -> int:
        return self.offset_ms + int((time.monotonic() - self.t_start) * 1000)

    def note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)


def _digest(*parts: object) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()


_clean = clean_text


def _tags_digest(rendered: str, nonce: str) -> str:
    """Digest of every block's opening tag (ref and attributes) without the nonce."""
    tags = re.findall(r"<untrusted_data[^>]*>", rendered.replace(nonce, ""))
    return _digest(*tags)


def _attrs_digest(spans: list[SpanRow]) -> str:
    """Rendered attributes that are not part of the span text but change the prompt."""
    return _digest(
        *[
            (
                s.span_id,
                s.speaker_label,
                s.speaker_role,
                s.score,
                s.question_text,
                s.turn_time,
                (s.occurred_at or "")[:10],
                s.sensitive,
                s.is_leadership,
            )
            for s in spans
        ]
    )


def _span_inputs(spans: list[SpanRow]) -> list[Fingerprint]:
    return [Fingerprint(node_key(NodeType.SPAN, s.span_id), s.text_sha256) for s in spans]


# ----------------------------------------------------------------------------- entry point


def derive(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    transport: Transport | None = None,
) -> DeriveReport:
    t_start = time.monotonic()
    run = conn.execute(
        "SELECT run_id, started_at, finished_at, derive_status, first_finding_ms FROM ingest_runs"
        " ORDER BY started_at DESC LIMIT 1"
    ).fetchone()
    if run is None:
        raise DeriveError("no ingest run: ingest a pack first")
    run_id: str = run["run_id"]
    # D-42: ingest_runs' measurements describe the run's FIRST complete derive (the cost and time
    # to process one company). Rule: a succeeded or partial derive that published a finding writes
    # first_finding_ms (a failed one never does: it may have died after publishing), so
    # "first_finding_ms IS NOT NULL" means measured, whatever a later derive's status says. An
    # unmeasured run (pending, or failed/partial earlier) is measured as ingest duration plus this
    # derive's own time; the immediate first derive counts from ingest start instead. Idle time
    # between a failed derive and its retry is never counted.
    measured_before = run["first_finding_ms"] is not None
    if run["derive_status"] == "pending":
        offset_ms = _ms_since(run["started_at"])
    else:
        offset_ms = 0 if measured_before else _ms_between(run["started_at"], run["finished_at"])
    if transport is None:
        transport = make_transport(settings)
    conn.execute("UPDATE ingest_runs SET derive_status = 'running' WHERE run_id = ?", (run_id,))
    conn.commit()
    client = LlmClient(
        conn,
        transport=transport,
        budget_usd=settings.run_budget_usd,
        run_id=run_id,
        cache_enabled=settings.llm_cache,
    )
    spans = load_spans(conn)
    ctx = _Ctx(
        conn=conn,
        client=client,
        settings=settings,
        run_id=run_id,
        spans=spans,
        by_id={s.span_id: s for s in spans},
        nonce=process_nonce(),
        t_start=t_start,
        offset_ms=offset_ms,
        measured_before=measured_before,
    )
    status = "failed"
    try:
        _stage_extract(ctx)
        _stage_analyze(ctx)
        # Model-flagged tags (sensitive, self-identifying) now exist: reload first (D-18).
        ctx.spans = load_spans(conn)
        ctx.by_id = {sp.span_id: sp for sp in ctx.spans}
        _stage_synthesize(ctx)
        partial = client.budget_hit or ctx.failed_calls > 0
        status = "partial" if partial else "succeeded"
    finally:
        _finalize(ctx, status)
    if client.budget_hit:
        ctx.note("budget_exceeded")
    if ctx.failed_calls:
        ctx.note(f"calls_not_ok={ctx.failed_calls}")
    _emit_quote_rejections(ctx)
    return DeriveReport(
        run_id=run_id,
        findings_published=ctx.findings_published,
        findings_dropped=ctx.findings_dropped,
        quotes_rejected=ctx.quotes_rejected,
        cost_usd=round(client.spent_usd, 6),
        wall_ms=ctx.elapsed_ms(),
        first_finding_ms=ctx.first_finding_ms,
        llm_calls=client.api_calls,
        notes=tuple(ctx.notes),
    )


def _parse_utc(iso: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _ms_between(start_iso: str, end_iso: str | None) -> int:
    start, end = _parse_utc(start_iso), _parse_utc(end_iso) if end_iso else None
    if start is None or end is None:
        return 0
    return max(0, int((end - start).total_seconds() * 1000))


def _ms_since(iso: str) -> int:
    return _ms_between(iso, datetime.now(UTC).isoformat())


def _finalize(ctx: _Ctx, status: str) -> None:
    if ctx.measured_before:  # a re-derive: calls stay in llm_calls, run totals stay as measured
        ctx.conn.execute(
            "UPDATE ingest_runs SET derive_status = ? WHERE run_id = ?", (status, ctx.run_id)
        )
        ctx.conn.commit()
        return
    row = ctx.conn.execute(
        "SELECT COALESCE(SUM(CASE WHEN served_from_cache = 0 AND status <> 'budget_exceeded'"
        " THEN 1 ELSE 0 END), 0) AS calls, COALESCE(SUM(input_tokens), 0) AS i,"
        " COALESCE(SUM(output_tokens), 0) AS o, COALESCE(SUM(cache_write_tokens), 0) AS w,"
        " COALESCE(SUM(cache_read_tokens), 0) AS r, COALESCE(SUM(cost_usd), 0) AS c"
        " FROM llm_calls WHERE run_id = ?",
        (ctx.run_id,),
    ).fetchone()
    ctx.conn.execute(
        "UPDATE ingest_runs SET derive_status = ?, llm_calls = ?, input_tokens = ?,"
        " output_tokens = ?, cache_write_tokens = ?, cache_read_tokens = ?, cost_usd = ?,"
        " wall_ms = ?, first_finding_ms = COALESCE(?, first_finding_ms) WHERE run_id = ?",
        (
            status,
            row["calls"],
            row["i"],
            row["o"],
            row["w"],
            row["r"],
            round(row["c"], 6),
            ctx.elapsed_ms(),
            ctx.first_finding_ms if status != "failed" else None,  # the D-42 rule in derive()
            ctx.run_id,
        ),
    )
    ctx.conn.commit()


def _emit_quote_rejections(ctx: _Ctx) -> None:
    if not ctx.quotes_rejected:
        return
    _TRACE.info(
        TraceEvent(
            event="quote_rejected",
            ts=utc_now_iso(),
            run_id=ctx.run_id,
            stage="derive",
            count=ctx.quotes_rejected,
        ).to_log()
    )


def _count_failures(ctx: _Ctx, results: list[CallResult]) -> None:
    for result in results:
        if result.status is not LlmStatus.OK:
            ctx.failed_calls += 1


# ----------------------------------------------------------------------------- stage 1: extract


def _units(ctx: _Ctx) -> list[extract_prompt.Unit]:
    conn = ctx.conn
    units: list[extract_prompt.Unit] = []
    by_meeting: dict[str, list[SpanRow]] = {}
    by_doc: dict[str, list[SpanRow]] = {}
    company: list[SpanRow] = []
    for s in ctx.spans:
        if s.source_kind == SourceKind.MEETING_TURN.value and s.meeting_id:
            by_meeting.setdefault(s.meeting_id, []).append(s)
        elif s.source_kind == SourceKind.DOC_LINE.value and s.doc_id and s.trust == "internal":
            by_doc.setdefault(s.doc_id, []).append(s)
        elif s.source_kind == SourceKind.COMPANY_ITEM.value:
            company.append(s)

    def ordered(items: list[SpanRow]) -> list[SpanRow]:
        return sorted(items, key=lambda s: (s.seq if s.seq is not None else 0, s.span_id))

    for meeting_id in sorted(by_meeting):
        turns = ordered(by_meeting[meeting_id])
        people: dict[str, str] = {}
        for row in conn.execute(
            "SELECT a.person_id AS person_id, p.display_label AS label FROM meeting_attendees a"
            " JOIN v_people_safe p ON p.person_id = a.person_id WHERE a.meeting_id = ?"
            " ORDER BY a.ordinal",
            (meeting_id,),
        ):
            people[row["person_id"]] = row["label"]
        for t in turns:
            if t.person_id and t.person_id not in people and t.speaker_label:
                people[t.person_id] = t.speaker_label
        units.append(
            extract_prompt.Unit(
                kind="meeting",
                scope=f"extract:meeting:{meeting_id}",
                spans=turns,
                participants=tuple(people.items()),
                date=turns[0].meeting_date,
            )
        )
    for doc_id in sorted(by_doc):
        units.append(
            extract_prompt.Unit(
                kind="document", scope=f"extract:doc:{doc_id}", spans=ordered(by_doc[doc_id])
            )
        )
    if company:
        units.append(
            extract_prompt.Unit(kind="company", scope="extract:company", spans=ordered(company))
        )
    return units


def _stage_extract(ctx: _Ctx) -> None:
    units = _units(ctx)
    rendered = [extract_prompt.render(u, ctx.nonce) for u in units]
    specs = [
        CallSpec(
            purpose=LlmPurpose.EXTRACT,
            scope=u.scope,
            system=extract_prompt.SYSTEM,
            user=r.user,
            schema_model=ExtractOut,
            prompt_version=PROMPT_VERSION,
            # Participants' consent labels are in the prompt, so each is a lineage input: erasing
            # an attendee who never spoke must also remove this call's cache row.
            inputs=_span_inputs(list(u.spans))
            + [
                Fingerprint(node_key(NodeType.PERSON, pid), _digest(label))
                for pid, label in u.participants
            ],
            params={
                "kind": u.kind,
                "date": u.date,
                "participants": _digest(*[label for _, label in u.participants]),
                "attrs": _attrs_digest(list(u.spans)),
                "rendered": _tags_digest(r.user, ctx.nonce),
            },
        )
        for u, r in zip(units, rendered, strict=True)
    ]
    results = ctx.client.run_calls(specs)
    _count_failures(ctx, results)
    for u, r, result in zip(units, rendered, results, strict=True):
        if isinstance(result.parsed, ExtractOut):
            ctx.keys.add(result.cache_key)
            _store_commitments(ctx, result.cache_key, result.parsed, r.refs, r.participants, u.kind)


def _valid_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        return None


def _locate(
    ctx: _Ctx, refs: dict[str, str], ref: str, quote: str
) -> tuple[SpanRow, int, int, str] | None:
    span_id = refs.get(ref.strip())
    span = ctx.by_id.get(span_id) if span_id else None
    if span is None:
        ctx.quotes_rejected += 1
        return None
    match = locate_quote(quote, span.text)
    if match is None:
        ctx.quotes_rejected += 1
        return None
    return span, match.start, match.end, match.text


def _store_commitments(
    ctx: _Ctx,
    key: str,
    out: ExtractOut,
    refs: dict[str, str],
    participants: dict[str, str],
    unit_kind: str = "meeting",
) -> None:
    conn = ctx.conn
    conn.execute("DELETE FROM commitments WHERE source_cache_key = ?", (key,))
    dropped = 0
    for idx, item in enumerate(out.items):
        evidence: list[tuple[SpanRow, int, int, str]] = []
        for qr in item.evidence[:MAX_QUOTES_PER_SIDE]:
            found = _locate(ctx, refs, qr.ref, qr.quote)
            if found and all(
                (found[0].span_id, found[1], found[2]) != (e[0].span_id, e[1], e[2])
                for e in evidence
            ):
                evidence.append(found)
        statement = _clean(item.statement, 300)
        if not evidence or not statement:
            dropped += 1
            continue
        status = OwnerStatus(item.owner_status)
        owner = participants.get((item.owner or "").strip())
        if status is OwnerStatus.UNOWNED or unit_kind != "meeting":
            owner = None
        if unit_kind != "meeting":  # document and company items are not scored on owner
            status = OwnerStatus.UNOWNED
        due_date = _valid_date(item.due_date)
        due_text = _clean(item.due_text, 120) or None
        review_text = _clean(item.review_text, 200) or None
        specificity = (
            int(status in (OwnerStatus.NAMED, OwnerStatus.REASSIGNED) and owner is not None)
            + int(bool(due_text or due_date))
            + int(bool(review_text))
        )
        commitment_id = _digest(key, idx)[:32]
        conn.execute(
            "INSERT INTO commitments (commitment_id, run_id, source_cache_key, kind, statement,"
            " topic, owner_person_id, owner_status, due_text, due_date, review_text, specificity,"
            " confidence, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                commitment_id,
                ctx.run_id,
                key,
                CommitmentKind(item.kind).value,
                statement,
                slugify(item.topic),
                owner,
                status.value,
                due_text,
                due_date,
                review_text,
                specificity,
                min(1.0, max(0.0, float(item.confidence))),
                utc_now_iso(),
            ),
        )
        for ordinal, (span, start, end, text) in enumerate(evidence, start=1):
            conn.execute(
                "INSERT INTO commitment_evidence (commitment_id, ordinal, span_id, quote_start,"
                " quote_end, quote_text) VALUES (?, ?, ?, ?, ?, ?)",
                (commitment_id, ordinal, span.span_id, start, end, text),
            )
    if dropped:
        ctx.note(f"commitments_dropped={dropped}")
    conn.commit()


# ----------------------------------------------------------------------------- stage 2: analyze


def _stage_analyze(ctx: _Ctx) -> None:
    answers: dict[str, list[SpanRow]] = {}
    question_spans: dict[str, SpanRow] = {}
    for s in ctx.spans:
        if s.source_kind == SourceKind.SURVEY_ANSWER.value and s.question_id and s.text.strip():
            answers.setdefault(s.question_id, []).append(s)
        elif s.source_kind == SourceKind.SURVEY_QUESTION.value and s.question_id:
            question_spans[s.question_id] = s
    specs: list[CallSpec] = []
    rendered = []
    for qid in sorted(answers):
        items = answers[qid]
        for chunk_no, start in enumerate(range(0, len(items), ANSWERS_PER_CALL), start=1):
            chunk = items[start : start + ANSWERS_PER_CALL]
            question_text = chunk[0].question_text or ""
            r = analyze_prompt.render(question_text, chunk, ctx.nonce)
            inputs = _span_inputs(chunk)
            if qid in question_spans:
                inputs += _span_inputs([question_spans[qid]])
            specs.append(
                CallSpec(
                    purpose=LlmPurpose.ANALYZE_ANSWERS,
                    scope=f"analyze:{qid}:{chunk_no}",
                    system=analyze_prompt.SYSTEM,
                    user=r.user,
                    schema_model=AnalyzeOut,
                    prompt_version=PROMPT_VERSION,
                    inputs=inputs,
                    params={
                        "topic": chunk[0].question_topic,
                        "question": _digest(question_text),
                        "attrs": _attrs_digest(chunk),
                    },
                )
            )
            rendered.append(r)
    results = ctx.client.run_calls(specs)
    _count_failures(ctx, results)
    for r, result in zip(rendered, results, strict=True):
        if isinstance(result.parsed, AnalyzeOut):
            ctx.keys.add(result.cache_key)
            _store_analysis(ctx, result.cache_key, result.parsed, r.refs)


def _store_analysis(ctx: _Ctx, key: str, out: AnalyzeOut, refs: dict[str, str]) -> None:
    conn = ctx.conn
    conn.execute("DELETE FROM team_claims WHERE source_cache_key = ?", (key,))
    conn.execute("DELETE FROM span_tags WHERE source_cache_key = ?", (key,))
    conn.execute("DELETE FROM span_glosses WHERE source_cache_key = ?", (key,))
    seen: set[str] = set()
    for item in out.answers:
        span_id = refs.get(item.ref.strip())
        span = ctx.by_id.get(span_id) if span_id else None
        if span is None or span.span_id in seen:
            ctx.note("unknown_answer_refs")
            continue
        seen.add(span.span_id)
        for flag, tag in (
            (item.sensitive, "sensitive"),
            (item.self_identifying, "self_identifying"),
        ):
            if flag:
                conn.execute(
                    "INSERT INTO span_tags (span_id, tag, origin, source_cache_key)"
                    " VALUES (?, ?, 'llm', ?) ON CONFLICT DO NOTHING",
                    (span.span_id, tag, key),
                )
        lang = item.detected_lang.strip().casefold().split("-")[0]
        gloss = _clean(item.gloss_en, 600)
        if gloss and lang != "en":
            conn.execute("DELETE FROM span_glosses WHERE span_id = ?", (span.span_id,))
            conn.execute(
                "INSERT INTO span_glosses (span_id, gloss_en, detected_lang, source_cache_key,"
                " created_at) VALUES (?, ?, ?, ?, ?)",
                (span.span_id, gloss, lang if _LANG.match(lang) else "und", key, utc_now_iso()),
            )
        claim = _clean(item.claim, 300)
        if span.is_leadership or not claim or not item.quote:
            continue
        match = locate_quote(item.quote, span.text)
        if match is None:
            ctx.quotes_rejected += 1
            continue
        conn.execute(
            "INSERT INTO team_claims (claim_id, run_id, source_cache_key, span_id, topic, claim,"
            " stance, quote_start, quote_end, quote_text, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                _digest(key, span.span_id)[:32],
                ctx.run_id,
                key,
                span.span_id,
                slugify(span.question_topic or "general"),
                claim,
                item.stance,
                match.start,
                match.end,
                match.text,
                utc_now_iso(),
            ),
        )
    conn.commit()


# ----------------------------------------------------------------------------- stage 3: synthesize


@dataclass(slots=True)
class _SynthInput:
    user: str
    refs: dict[str, str]  # E-ref -> span id
    commitment_refs: dict[str, str]  # C-ref -> commitment id
    question_refs: dict[str, str]  # Q-ref -> question id
    inputs: list[Fingerprint]
    stats_hash: str
    attrs_hash: str
    commitment_specificity: dict[str, int]
    commitment_spans: dict[str, set[str]]


def _question_stats(conn: sqlite3.Connection) -> dict[tuple[str, str], tuple[int, float | None]]:
    return {
        (r["question_id"], r["cohort"]): (r["n"], r["mean_score"])
        for r in conn.execute("SELECT question_id, cohort, n, mean_score FROM v_question_stats")
    }


def _build_synth_input(ctx: _Ctx) -> _SynthInput | None:
    conn = ctx.conn
    keys = ctx.keys
    stats = _question_stats(conn)
    commitments: list[Any] = []
    evidence: dict[str, list[str]] = {}
    for r in conn.execute(
        "SELECT commitment_id, kind, statement, owner_status, specificity, source_cache_key"
        " FROM commitments ORDER BY commitment_id"
    ):
        if r["source_cache_key"] in keys:
            commitments.append(r)
    ids = {c["commitment_id"] for c in commitments}
    for r in conn.execute(
        "SELECT commitment_id, span_id FROM commitment_evidence ORDER BY commitment_id, ordinal"
    ):
        if r["commitment_id"] in ids:
            evidence.setdefault(r["commitment_id"], []).append(r["span_id"])

    refs: dict[str, str] = {}
    ref_of_span: dict[str, str] = {}
    leadership_spans: list[tuple[str, SpanRow]] = []

    def ref_for(span: SpanRow) -> str:
        if span.span_id not in ref_of_span:
            ref = f"E{len(ref_of_span) + 1}"
            ref_of_span[span.span_id] = ref
            refs[ref] = span.span_id
        return ref_of_span[span.span_id]

    commitment_views: list[synth_prompt.CommitmentView] = []
    commitment_refs: dict[str, str] = {}
    spec_by_ref: dict[str, int] = {}
    spans_by_ref: dict[str, set[str]] = {}
    inputs: list[Fingerprint] = []
    for c in commitments:
        usable = [
            ctx.by_id[s]
            for s in evidence.get(c["commitment_id"], [])
            if s in ctx.by_id and side_of(ctx.by_id[s]) is Side.LEADERSHIP
        ]
        if not usable:
            continue
        cref = f"C{len(commitment_refs) + 1}"
        commitment_refs[cref] = c["commitment_id"]
        spec_by_ref[cref] = int(c["specificity"])
        spans_by_ref[cref] = {s.span_id for s in usable}
        erefs_list: list[str] = []
        for s_ in usable:
            is_new = s_.span_id not in ref_of_span
            ref_ = ref_for(s_)
            erefs_list.append(ref_)
            if is_new:
                leadership_spans.append((ref_, s_))
        erefs = tuple(erefs_list)
        commitment_views.append(
            synth_prompt.CommitmentView(
                ref=cref,
                kind=c["kind"],
                statement=c["statement"],
                owner_status=c["owner_status"],
                specificity=int(c["specificity"]),
                evidence_refs=erefs,
            )
        )
        inputs.append(
            Fingerprint(
                node_key(NodeType.COMMITMENT, c["commitment_id"]),
                sha256_text(f"{c['kind']}|{c['statement']}|{c['owner_status']}|{c['specificity']}"),
            )
        )
    claims_by_q: dict[str, list[Any]] = {}
    for r in conn.execute(
        "SELECT claim_id, span_id, claim, stance, source_cache_key, quote_text FROM team_claims"
        " ORDER BY claim_id"
    ):
        span = ctx.by_id.get(r["span_id"])
        if r["source_cache_key"] in keys and span is not None and span.question_id:
            claims_by_q.setdefault(span.question_id, []).append(r)
    if not commitment_views or not claims_by_q:
        return None
    all_questions = {
        s.question_id: s.question_text or ""
        for s in ctx.spans
        if s.question_id and s.question_text is not None
    }
    question_ids = sorted(q for q in claims_by_q if q in all_questions)
    question_refs = {f"Q{i}": q for i, q in enumerate(question_ids, start=1)}
    q_ref_of = {q: r for r, q in question_refs.items()}
    q_views = []
    stat_parts: list[object] = []
    for qid in question_ids:
        ln, lm = stats.get((qid, "leadership"), (0, None))
        tn, tm = stats.get((qid, "team"), (0, None))
        stat_parts += [qid, ln, lm, tn, tm]
        q_views.append(synth_prompt.QuestionView(q_ref_of[qid], all_questions[qid], lm, ln, tm, tn))
    team_views: list[tuple[str, synth_prompt.ClaimView]] = []
    stance_order = {"problem": 0, "neutral": 1, "positive": 2}
    for qid in question_ids:
        rows = sorted(
            claims_by_q[qid], key=lambda r: (stance_order.get(r["stance"], 3), r["span_id"])
        )[:CLAIMS_PER_QUESTION]
        for r in rows:
            span = ctx.by_id[r["span_id"]]
            if side_of(span) is not Side.TEAM:
                continue
            team_views.append(
                (
                    ref_for(span),
                    synth_prompt.ClaimView(span, q_ref_of[qid], r["stance"], r["claim"]),
                )
            )
            inputs.append(
                Fingerprint(
                    node_key(NodeType.CLAIM, r["claim_id"]),
                    sha256_text(f"{r['claim']}|{r['stance']}|{r['quote_text']}"),
                )
            )
    if not team_views:
        return None
    for _, s in leadership_spans + [(r, v.span) for r, v in team_views]:
        inputs.append(Fingerprint(node_key(NodeType.SPAN, s.span_id), s.text_sha256))
    user = synth_prompt.render(q_views, commitment_views, leadership_spans, team_views, ctx.nonce)
    return _SynthInput(
        user=user,
        refs=refs,
        commitment_refs=commitment_refs,
        question_refs=question_refs,
        inputs=inputs,
        stats_hash=_digest(
            *stat_parts, *[f"{r}:{q}:{all_questions[q]}" for r, q in question_refs.items()]
        ),
        attrs_hash=_attrs_digest(
            [s for _, s in leadership_spans] + [v.span for _, v in team_views]
        ),
        commitment_specificity=spec_by_ref,
        commitment_spans=spans_by_ref,
    )


def _stage_synthesize(ctx: _Ctx) -> None:
    built = _build_synth_input(ctx)
    if built is None:
        ctx.note("synthesize_skipped_no_inputs")
        return
    spec = CallSpec(
        purpose=LlmPurpose.SYNTHESIZE,
        scope="synthesize",
        system=synth_prompt_system(),
        user=built.user,
        schema_model=SynthOut,
        prompt_version=PROMPT_VERSION,
        inputs=built.inputs,
        params={
            "stats": built.stats_hash,
            "attrs": built.attrs_hash,
            "limit": FINDINGS_TARGET[1],
        },
    )
    (result,) = ctx.client.run_calls([spec])
    _count_failures(ctx, [result])
    if not isinstance(result.parsed, SynthOut):
        return
    ctx.keys.add(result.cache_key)
    candidates = [
        _verify_candidate(ctx, i, c, built) for i, c in enumerate(result.parsed.candidates)
    ]
    survivors = [c for c in candidates if c.drop_reason is None]
    _judge(ctx, survivors)
    _commit_findings(ctx, result.cache_key, candidates, built)


def synth_prompt_system() -> str:
    return synth_prompt.SYSTEM


def _quote_from(ctx: _Ctx, span: SpanRow, start: int, end: int, text: str) -> _Quote:
    return _Quote(
        span_id=span.span_id,
        start=start,
        end=end,
        text=text,
        sensitive=span.sensitive,
        person_id=span.person_id,
        question_id=span.question_id,
    )


def _verify_side(ctx: _Ctx, items: list[Any], expected: Side, built: _SynthInput) -> list[_Quote]:
    out: list[_Quote] = []
    for qr in items:
        found = _locate(ctx, built.refs, qr.ref, qr.quote)
        if found is None:
            continue
        span, start, end, text = found
        if span.injection_suspect:  # D-71: never finding evidence, on either side
            ctx.note("evidence_injection_suspect")
            continue
        if side_of(span) is not expected:
            ctx.note("evidence_wrong_side")
            continue
        if any((q.span_id, q.start, q.end) == (span.span_id, start, end) for q in out):
            continue
        out.append(_quote_from(ctx, span, start, end, text))
        if len(out) == MAX_QUOTES_PER_SIDE:
            break
    return sorted(out, key=lambda q: q.sensitive)  # stable: sensitive quotes are never first


def _verify_candidate(
    ctx: _Ctx, index: int, cand: SynthCandidate, built: _SynthInput
) -> _Candidate:
    result = _Candidate(index=index, cand=cand)
    result.leadership = _verify_side(ctx, list(cand.leadership_evidence), Side.LEADERSHIP, built)
    result.team = _verify_side(ctx, list(cand.team_evidence), Side.TEAM, built)
    result.commitment_ids = [
        built.commitment_refs[r.strip()]
        for r in cand.commitment_refs
        if r.strip() in built.commitment_refs
    ]
    qids = [
        built.question_refs[r.strip()]
        for r in cand.question_refs
        if r.strip() in built.question_refs
    ]
    if not qids:
        qids = sorted({q.question_id for q in result.team if q.question_id})
    result.question_ids = list(dict.fromkeys(qids))
    if (
        not _clean(cand.title, 200)
        or not _clean(cand.leadership_position, 600)
        or not _clean(cand.team_reality, 600)
    ):
        result.drop_reason = "empty_text"
    elif not result.leadership or not result.team:
        result.drop_reason = "one_sided"
    elif result.leadership[0].sensitive or result.team[0].sensitive:
        result.drop_reason = "sensitive_only"
    return result


def _judge_specs(ctx: _Ctx, cands: list[_Candidate], tag: str) -> list[CallSpec]:
    specs: list[CallSpec] = []
    for c in cands:
        lq = [q.text for q in c.leadership]
        tq = [q.text for q in c.team]
        user = judge_prompt.render(
            c.cand.leadership_position, c.cand.team_reality, lq, tq, ctx.nonce
        )
        inputs = [
            Fingerprint(node_key(NodeType.SPAN, q.span_id), ctx.by_id[q.span_id].text_sha256)
            for q in c.leadership + c.team
        ]
        specs.append(
            CallSpec(
                purpose=LlmPurpose.JUDGE,
                scope=f"{tag}:{c.cand.title}",
                system=judge_prompt.SYSTEM,
                user=user,
                schema_model=JudgeOut,
                prompt_version=PROMPT_VERSION,
                inputs=list(dict.fromkeys(inputs)),
                params={
                    "summaries": _digest(c.cand.leadership_position, c.cand.team_reality),
                    "quotes": _digest(
                        *[f"{q.span_id}:{q.start}:{q.end}" for q in c.leadership + c.team]
                    ),
                },
            )
        )
    return specs


def _apply_verdicts(ctx: _Ctx, cands: list[_Candidate], results: list[CallResult]) -> list[Any]:
    """Set faithfulness; returns the judge outputs of the candidates that failed."""
    failed: list[Any] = []
    for c, result in zip(cands, results, strict=True):
        if result.status is not LlmStatus.OK or not isinstance(result.parsed, JudgeOut):
            c.drop_reason = "judge_unavailable"
            ctx.failed_calls += 1
            failed.append(None)
            continue
        c.judged = True
        verdict = result.parsed
        if verdict.verdict == "pass" and verdict.leadership_supported and verdict.team_supported:
            c.faithfulness = "pass"
            c.drop_reason = None
            failed.append(None)
        else:
            c.faithfulness = "fail"
            c.drop_reason = "judge_failed"
            failed.append(verdict)
    return failed


def _repair(ctx: _Ctx, cands: list[_Candidate], verdicts: list[Any]) -> list[_Candidate]:
    """One constrained rewrite of each failing side's summary from its own quotes."""
    specs: list[CallSpec] = []
    targets: list[tuple[_Candidate, str]] = []
    for c, verdict in zip(cands, verdicts, strict=True):
        if verdict is None:
            continue
        for side, supported, summary, quotes in (
            ("leadership", verdict.leadership_supported, c.cand.leadership_position, c.leadership),
            ("team", verdict.team_supported, c.cand.team_reality, c.team),
        ):
            if supported:
                continue
            inputs = [
                Fingerprint(node_key(NodeType.SPAN, q.span_id), ctx.by_id[q.span_id].text_sha256)
                for q in quotes
            ]
            specs.append(
                CallSpec(
                    purpose=LlmPurpose.JUDGE,
                    scope=f"repair:{side}:{c.cand.title}",
                    system=judge_prompt.REPAIR_SYSTEM,
                    user=judge_prompt.render_repair(summary, [q.text for q in quotes], ctx.nonce),
                    schema_model=RepairOut,
                    prompt_version=PROMPT_VERSION,
                    inputs=list(dict.fromkeys(inputs)),
                    params={
                        "side": side,
                        "summary": _digest(summary),
                        "quotes": _digest(*[f"{q.span_id}:{q.start}:{q.end}" for q in quotes]),
                    },
                )
            )
            targets.append((c, side))
    if not specs:
        return []
    repaired: dict[int, _Candidate] = {}
    for (c, side), result in zip(targets, ctx.client.run_calls(specs), strict=True):
        if not isinstance(result.parsed, RepairOut):
            continue
        text = _clean(result.parsed.summary, 600)
        if not text:
            continue
        field_name = "leadership_position" if side == "leadership" else "team_reality"
        c.cand = c.cand.model_copy(update={field_name: text})
        repaired[c.index] = c
    return list(repaired.values())


def _judge(ctx: _Ctx, survivors: list[_Candidate]) -> None:
    if not ctx.settings.runtime_judge or not survivors:
        return
    results = ctx.client.run_calls(_judge_specs(ctx, survivors, "judge"))
    verdicts = _apply_verdicts(ctx, survivors, results)
    again = _repair(ctx, survivors, verdicts)
    if again:
        second = ctx.client.run_calls(_judge_specs(ctx, again, "rejudge"))
        _apply_verdicts(ctx, again, second)


def _rank_inputs(ctx: _Ctx, c: _Candidate, built: _SynthInput) -> RankInputs:
    conn = ctx.conn
    stats = _question_stats(conn)
    gaps: list[float] = []
    for qid in c.question_ids:
        lead = stats.get((qid, "leadership"), (0, None))[1]
        team = stats.get((qid, "team"), (0, None))[1]
        if lead is not None and team is not None:
            gaps.append(lead - team)
    gap = round(sum(gaps) / len(gaps), 4) if gaps else None
    team_size = conn.execute(
        "SELECT COUNT(DISTINCT r.person_id) FROM survey_responses r"
        " JOIN v_people_safe p ON p.person_id = r.person_id WHERE p.is_leadership = 0"
    ).fetchone()[0]
    respondents = {q.person_id for q in c.team if q.person_id}
    if c.question_ids:
        marks = ",".join("?" for _ in c.question_ids)
        for r in conn.execute(
            "SELECT DISTINCT r.person_id AS person_id FROM survey_responses r"  # noqa: S608
            " JOIN v_people_safe p ON p.person_id = r.person_id"
            f" WHERE p.is_leadership = 0 AND r.score <= ? AND r.question_id IN ({marks})",
            (LOW_SCORE_MAX, *c.question_ids),
        ):
            respondents.add(r["person_id"])
    specificity = 0
    ref_by_id = {v: k for k, v in built.commitment_refs.items()}
    for cid in c.commitment_ids:
        specificity = max(specificity, built.commitment_specificity.get(ref_by_id.get(cid, ""), 0))
    return RankInputs(
        score_gap=gap,
        team_breadth=len(respondents),
        team_size=int(team_size),
        specificity=specificity,
    )


def _commit_findings(ctx: _Ctx, key: str, candidates: list[_Candidate], built: _SynthInput) -> None:
    conn = ctx.conn
    scored: list[tuple[float, str, _Candidate, RankInputs]] = []
    for c in candidates:
        inputs = _rank_inputs(ctx, c, built)
        scored.append((rank_score(inputs), _digest(key, c.index)[:32], c, inputs))
    live = [s for s in scored if s[2].drop_reason is None]
    live.sort(key=lambda s: (-s[0], s[1]))
    for position, (_, _, c, _) in enumerate(live):
        if position >= FINDINGS_TARGET[1]:
            c.drop_reason = "over_cap"
    conn.execute("DELETE FROM findings")
    rank = 0
    for score, finding_id, c, inputs in sorted(scored, key=lambda s: (-s[0], s[1])):
        published = c.drop_reason is None
        if published:
            rank += 1
        conn.execute(
            "INSERT INTO findings (finding_id, run_id, source_cache_key, status, drop_reason,"
            " rank, rank_score, score_gap, team_breadth, team_size, specificity, title, topic,"
            " leadership_position, team_reality, question_ids, faithfulness, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                finding_id,
                ctx.run_id,
                key,
                "published" if published else "dropped",
                c.drop_reason,
                rank if published else None,
                score,
                inputs.score_gap,
                inputs.team_breadth,
                inputs.team_size,
                inputs.specificity,
                _clean(c.cand.title, 200),
                slugify(c.cand.topic),
                _clean(c.cand.leadership_position, 600),
                _clean(c.cand.team_reality, 600),
                _json_list(c.question_ids),
                c.faithfulness,
                utc_now_iso(),
            ),
        )
        if not published:
            ctx.findings_dropped += 1
        if not (c.leadership and c.team):
            continue  # nothing verified on both sides: no evidence rows
        # Dropped but two-sided candidates keep their verified quotes so evals can judge them.
        for side, quotes in (("leadership", c.leadership), ("team", c.team)):
            for ordinal, q in enumerate(quotes, start=1):
                commitment_id = None
                if side == "leadership":
                    commitment_id = _commitment_for(built, c, q.span_id)
                conn.execute(
                    "INSERT INTO finding_evidence (finding_id, side, ordinal, span_id,"
                    " commitment_id, quote_start, quote_end, quote_text)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (finding_id, side, ordinal, q.span_id, commitment_id, q.start, q.end, q.text),
                )
        if published:
            ctx.findings_published += 1
            conn.commit()
            if ctx.first_finding_ms is None:
                ctx.first_finding_ms = ctx.elapsed_ms()
    conn.commit()


def _commitment_for(built: _SynthInput, c: _Candidate, span_id: str) -> str | None:
    ref_by_id = {v: k for k, v in built.commitment_refs.items()}
    for cid in c.commitment_ids:
        if span_id in built.commitment_spans.get(ref_by_id.get(cid, ""), set()):
            return cid
    return None


def _json_list(values: list[str]) -> str:
    return json.dumps(values)
