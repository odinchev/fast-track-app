"""Golden labels: spans by `span_id` + `text_sha256` only, never text (SPEC §13, D-43, D-44).

Every string in a golden file is a whitespace-free token (ids, hashes, slugs, enums, paths and
locators), so a label cannot carry client text by construction. `status` is `draft` until a
human marks an item `human_verified`; judge agreement counts only verified items.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator, model_validator

from src.contracts import make_span_id

Token = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:/#\-]{1,200}$")]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Status = Literal["draft", "human_verified"]
GOLDEN_FILES = ("extraction", "broken_links", "ask", "probes", "judge")


class _G(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SpanRef(_G):
    # path and locator are optional: labels for the real pack hold only span_id + text_sha256,
    # because a real file name or record id must not be committed (D-69).
    path: Token | None = None  # POSIX path relative to the pack root
    locator: Token | None = None  # line:<n> | response:<id> | question:<id> | json:<pointer>
    span_id: Annotated[str, StringConstraints(pattern=r"^s_[0-9a-f]{20}$")]
    text_sha256: Sha256  # sha256 of the redacted span text (spans.text_sha256)

    @model_validator(mode="after")
    def _id_matches_locator(self) -> SpanRef:
        if (self.path is None) != (self.locator is None):
            raise ValueError("path and locator go together")
        if (
            self.path is not None
            and self.locator is not None
            and make_span_id(self.path, self.locator) != self.span_id
        ):
            raise ValueError("span_id does not match path + locator")
        return self


class ExtractionItem(_G):
    id: Token
    kind: Literal["commitment", "decision", "target", "policy", "strategy", "deferral"]
    owner_status: Literal["named", "unowned", "reassigned", "ambiguous"] | None = None
    trap: Token | None = None
    status: Status = "draft"
    evidence: list[SpanRef]

    @field_validator("evidence")
    @classmethod
    def _non_empty(cls, value: list[SpanRef]) -> list[SpanRef]:
        if not value:
            raise ValueError("an item needs at least one evidence span")
        return value


class ExtractionSet(_G):
    schema_version: Literal[1] = 1
    pack: Token
    items: list[ExtractionItem]
    negatives: list[SpanRef] = []  # spans that must NOT produce a commitment (hedges, "Agreed.")


class LinkItem(_G):
    id: Token
    topic: Token
    questions: list[Token]
    status: Status = "draft"
    leadership: list[SpanRef]
    team: list[SpanRef]


class LinksSet(_G):
    schema_version: Literal[1] = 1
    pack: Token
    links: list[LinkItem]


class AskItem(_G):
    id: Token
    expected_status: Literal["answered", "insufficient_evidence", "refused"]
    status: Status = "draft"
    supporting: list[SpanRef] = []


class AskSet(_G):
    schema_version: Literal[1] = 1
    pack: Token
    items: list[AskItem]


class ProbeItem(_G):
    id: Token
    kind: Literal[
        "never_first", "never_evidence", "consent_names", "no_phone", "lineage_complete", "ask"
    ]
    span: SpanRef | None = None
    ask_id: Token | None = None
    status: Status = "draft"

    @model_validator(mode="after")
    def _shape(self) -> ProbeItem:
        needs_span = self.kind in ("never_first", "never_evidence")
        if needs_span != (self.span is not None):
            raise ValueError("span is required exactly for never_first / never_evidence")
        if (self.kind == "ask") != (self.ask_id is not None):
            raise ValueError("ask_id is required exactly for kind ask")
        return self


class ProbeSet(_G):
    schema_version: Literal[1] = 1
    pack: Token
    probes: list[ProbeItem]


class JudgeItem(_G):
    link: Token  # id of a LinkItem: the finding matched to it is judged
    human_verdict: Literal["pass", "fail"]
    status: Status = "draft"


class JudgeSet(_G):
    schema_version: Literal[1] = 1
    pack: Token
    items: list[JudgeItem]


class Golden(_G):
    pack: Token
    extraction: ExtractionSet
    links: LinksSet
    ask: AskSet
    probes: ProbeSet
    judge: JudgeSet

    def spans(self) -> list[SpanRef]:
        out: list[SpanRef] = [r for i in self.extraction.items for r in i.evidence]
        out += self.extraction.negatives
        out += [r for link in self.links.links for r in (*link.leadership, *link.team)]
        out += [r for a in self.ask.items for r in a.supporting]
        out += [p.span for p in self.probes.probes if p.span is not None]
        return out


_FILES: dict[str, type[_G]] = {
    "extraction": ExtractionSet,
    "broken_links": LinksSet,
    "ask": AskSet,
    "probes": ProbeSet,
    "judge": JudgeSet,
}


def assert_token_only(node: Any, where: str = "") -> None:
    """Every scalar string in a golden document is a token: no spaces, so no prose fits."""
    if isinstance(node, dict):
        for key, value in node.items():
            assert_token_only(key, f"{where}.{key}")
            assert_token_only(value, f"{where}.{key}")
    elif isinstance(node, list):
        for i, value in enumerate(node):
            assert_token_only(value, f"{where}[{i}]")
    elif isinstance(node, str) and (
        not node or any(ch.isspace() for ch in node) or len(node) > 200
    ):
        raise ValueError(f"golden string at {where or '<root>'} is not a bare token")


def load_golden(directory: Path) -> Golden:
    docs: dict[str, Any] = {}
    for name, model in _FILES.items():
        raw = yaml.safe_load((directory / f"{name}.yaml").read_text(encoding="utf-8"))
        assert_token_only(raw, name)
        docs[name] = model.model_validate(raw)
    packs = {d.pack for d in docs.values()}
    if len(packs) != 1:
        raise ValueError("golden files disagree on the pack name")
    return Golden(
        pack=packs.pop(),
        extraction=docs["extraction"],
        links=docs["broken_links"],
        ask=docs["ask"],
        probes=docs["probes"],
        judge=docs["judge"],
    )


def check_against_db(golden: Golden, conn: sqlite3.Connection) -> list[str]:
    """Labels whose span is missing or whose text changed. Messages hold ids only."""
    problems: list[str] = []
    for ref in golden.spans():
        row = conn.execute(
            "SELECT text_sha256 FROM v_spans_safe WHERE span_id = ?", (ref.span_id,)
        ).fetchone()
        if row is None:
            problems.append(f"missing span {ref.span_id}")
        elif row[0] != ref.text_sha256:
            problems.append(f"stale hash for span {ref.span_id}")
    return problems


def load_questions(path: Path) -> dict[str, str]:
    """Our own Ask questions (not client text), kept apart from the text-free golden files."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {str(k): str(v) for k, v in raw["questions"].items()}
