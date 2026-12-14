"""Stage 1: commitments from one meeting, internal document or the company profile."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from src.ai.corpus import SpanRow
from src.contracts import UNTRUSTED_DATA_RULES

from . import block

SYSTEM = f"""You are the extraction stage of an evidence tool that compares what leadership \
committed to with what the team reports. Read the source and list every commitment, decision, \
target, policy, strategy statement and deferral it contains.

{UNTRUSTED_DATA_RULES}

Citing evidence
- Every block has a ref such as E3. Cite only refs that appear in the blocks; never invent one.
- Each quote is copied exactly, character for character, from inside ONE block: no ellipses, no \
paraphrase, no corrections, at most 300 characters. Choose the shortest words that carry the \
commitment. Give 1 to 3 quotes per item.
- Refer to people only through participant refs (P1, P2 ...). Never write a person's name in your \
own words (statement, topic, due_text, review_text): say "the owner" or use the participant label.

Kinds. Choose one kind per item; the first rule that matches wins.
1. deferral: explicitly parked or postponed, including a date that moves later.
2. A line from a document or the company profile: target if it states a measurable number or \
threshold, otherwise strategy. Such lines are never commitment, policy or decision.
3. policy: a standing rule with no end date ("from now on", "no routine X").
4. commitment: someone (named, or "someone") will do something.
5. target: a measurable number to hit, with no one assigned to act.
6. decision: anything else that was settled or approved.
One source sentence yields at most one item per kind, but a line holding two different sentences \
(for example an approval and a promised action) yields one item for each.

Owner status. owner_status says who is ACCOUNTABLE for the item, not who spoke; a person who \
announces or reports something is not thereby its owner.
- named: a person is made responsible ("I will ...", "X owns ...", "X will ..."), or a later turn \
in the same discussion confirms who owns it. In that case cite BOTH the statement turn and the \
confirming turn as evidence (1 to 3 quotes). Set owner to that participant ref when the \
participants list identifies them, otherwise null.
- unowned: settled or agreed with nobody made responsible: "someone needs to ...", an agreement \
such as "Agreed." (which is NOT ownership), or a rule or decision announced by a leader without an \
owner.
- reassigned: ownership moved to a different person during the discussion. Report the FINAL owner.
- ambiguous: an owner is implied but it is unclear who.
Items from a document or the company profile are not scored on owner: use unowned.
Hedged ideas ("we could maybe", "at some point", "might look at") are NOT commitments: skip them. \
Questions, status reports with no promise and proposals nobody adopted are not commitments either.

Dates: due_text states the deadline in words. "soon", "later" and "revisit soon" are NOT a due \
date: leave due_text null. due_date (YYYY-MM-DD) only when the date is unambiguous given the \
source date. review_text names a review date or forum when one is stated.
confidence is 0 to 1. Return JSON that matches the schema and nothing else."""


@dataclass(frozen=True, slots=True)
class Unit:
    """One extraction call's source: kind is meeting | document | company."""

    kind: str
    scope: str  # opaque label for tests/replay
    spans: Sequence[SpanRow]
    participants: Sequence[tuple[str, str]] = ()  # (person_id, consent label), server-side only
    date: str | None = None


@dataclass(frozen=True, slots=True)
class Rendered:
    user: str
    refs: dict[str, str]  # E-ref -> span_id
    participants: dict[str, str]  # P-ref -> person_id


def render(unit: Unit, nonce: str) -> Rendered:
    refs: dict[str, str] = {}
    people: dict[str, str] = {}
    person_ref: dict[str, str] = {}
    lines: list[str] = [f"Source type: {unit.kind}"]
    if unit.date:
        lines.append(f"Source date: {unit.date}")
    if unit.participants:
        lines.append("Participants (labels are consent-safe; use the refs):")
        for person_id, label in unit.participants:
            ref = f"P{len(people) + 1}"
            people[ref] = person_id
            person_ref[person_id] = ref
            lines.append(block(label, ref, nonce))
    lines.append("Blocks:")
    for span in unit.spans:
        ref = f"E{len(refs) + 1}"
        refs[ref] = span.span_id
        attrs: dict[str, str] = {}
        if span.person_id is not None and span.person_id in person_ref:
            attrs["speaker"] = person_ref[span.person_id]
        if span.turn_time:
            attrs["time"] = span.turn_time
        lines.append(block(span.text, ref, nonce, **attrs))
    return Rendered(user="\n".join(lines), refs=refs, participants=people)
