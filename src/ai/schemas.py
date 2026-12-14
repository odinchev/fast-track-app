"""Structured-output schemas, one per model stage (SPEC §6.1, §7).

Every field is required (use `X | None` for optional ones) so the JSON schema sent to the
API stays within what structured outputs support. Range checks happen in post-processing,
never in the schema. The model sees refs (E1, P2, C3, Q1...) and never span or person ids.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

import anthropic
from pydantic import BaseModel, ConfigDict


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QuoteRef(_Out):
    """A claimed quote: the ref of the block it came from and the text copied from it."""

    ref: str
    quote: str


# ------------------------------------------------------------------------------ extract


class ExtractItem(_Out):
    kind: Literal["commitment", "decision", "target", "policy", "strategy", "deferral"]
    statement: str  # short English paraphrase: a label, never shown as a quote
    topic: str  # slug such as "ownership" or "hiring"
    owner_status: Literal["named", "unowned", "reassigned", "ambiguous"]
    owner: str | None  # participant ref (P1...) of the final owner, or null
    due_text: str | None
    due_date: str | None  # YYYY-MM-DD only when the text makes it unambiguous
    review_text: str | None
    confidence: float  # 0..1
    evidence: list[QuoteRef]  # 1-3 quotes, copied exactly


class ExtractOut(_Out):
    items: list[ExtractItem]


# ------------------------------------------------------------------------------ analyze


class AnswerAnalysis(_Out):
    ref: str
    claim: str | None  # short English paraphrase of what the answer asserts, or null
    stance: Literal["problem", "neutral", "positive"]
    quote: str | None  # exact words from the answer that carry the claim
    self_identifying: bool  # the content itself could identify its author
    sensitive: bool  # health, burnout, sick leave and similar
    detected_lang: str  # primary language subtag, e.g. "en", "bg"
    gloss_en: str | None  # English machine translation when the answer is not English


class AnalyzeOut(_Out):
    answers: list[AnswerAnalysis]


# ------------------------------------------------------------------------------ synthesize


class SynthCandidate(_Out):
    title: str
    topic: str
    question_refs: list[str]  # Q1... of the survey questions the finding relates to
    commitment_refs: list[str]  # C1... of the leadership commitments involved
    leadership_position: str  # summary of what leadership said it would do
    team_reality: str  # summary of what the team says happens
    leadership_evidence: list[QuoteRef]
    team_evidence: list[QuoteRef]


class SynthOut(_Out):
    candidates: list[SynthCandidate]


# ------------------------------------------------------------------------------ judge


class JudgeOut(_Out):
    leadership_supported: bool
    team_supported: bool
    verdict: Literal["pass", "fail"]


class RepairOut(_Out):
    summary: str


# ------------------------------------------------------------------------------ ask


class AskCitationOut(_Out):
    ref: str
    quote: str


class AskSentenceOutModel(_Out):
    text: str
    citations: list[AskCitationOut]


class AskFinalOut(_Out):
    status: Literal["answered", "insufficient_evidence", "refused"]
    sentences: list[AskSentenceOutModel]
    missing: str | None  # what evidence is missing, in plain words


# ------------------------------------------------------------------------------ helpers


def schema_for(model: type[BaseModel]) -> dict[str, Any]:
    """JSON schema accepted by output_config.format (SDK helper strips unsupported keywords)."""
    schema: dict[str, Any] = anthropic.transform_schema(model)
    return schema


def schema_hash(model: type[BaseModel]) -> str:
    canonical = json.dumps(schema_for(model), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
