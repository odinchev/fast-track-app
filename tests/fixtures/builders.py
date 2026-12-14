"""Synthetic pack builders for tests/test_pipeline.py. Every name and sentence is invented.

`good_files()` is a small, clean pack. Tests copy it, change or add files, and write it with
`write_pack`. Bytes are written exactly as given (newline translation off), so CRLF, BOM and
invalid UTF-8 survive.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

Files = dict[str, str | bytes]

PEOPLE = (
    "person_id,name,role,team,manager_id,consent_named_quotes\n"
    "P-1,Alba Rowe,Chief Executive,Leadership,,yes\n"
    "P-2,Bram Tully,Courier,Ops,P-1,yes\n"
    "P-3,Cleo Ward,Courier,Ops,P-1,no\n"
    "P-4,Dov Lane,Dispatcher,Ops,P-2,yes\n"
    "P-5,Edda Finch,Analyst,Ops,P-2,no\n"
)
QUESTIONS = (
    "question_id,text,topic\n"
    "Q-1,Is it clear who owns each decision?,ownership\n"
    "Q-2,Is your workload manageable?,workload\n"
)
ANSWERS = (
    "response_id,person_id,question_id,score,answer_text,submitted_at\n"
    "R-1,P-1,Q-1,9,Every decision has an owner.,2026-01-10T09:00:00Z\n"
    "R-2,P-2,Q-1,3,Nobody follows up after the meeting.,2026-01-10T09:05:00Z\n"
    "R-3,P-3,Q-1,2,,2026-01-10T09:06:00Z\n"
    "R-4,P-4,Q-1,4,Owners change every week.,2026-01-10T09:07:00Z\n"
    "R-5,P-5,Q-2,3,Call me on 07700 900123 about the rota.,2026-01-10T09:08:00Z\n"
)
MEETING = (
    "MEETING: Ops sync\n"
    "DATE: Monday 5 January 2026\n"
    "ATTENDEES: Alba Rowe (Chief Executive); Bram Tully (Courier); Dov Lane (Dispatcher)\n"
    "\n"
    "[09:00] Alba Rowe: Every plan gets a named owner by Friday.\n"
    "[09:01] Bram: I will write the rota.\n"
    "[09:01] Dov Lane: Someone should check the vans.\n"
    "[09:02] Alba Rowe: Agreed.\n"
)
DOC = "# Q1 plan\n\nEach plan has a named owner and a review date.\n"
COMPANY = (
    '{\n  "name": "Example Freight Ltd",\n  "meeting_rhythm": ["Weekly sync"],\n'
    '  "strategy": ["Win mid-size customers first."]\n}\n'
)


def good_files() -> Files:
    return {
        "people.csv": PEOPLE,
        "survey_questions.csv": QUESTIONS,
        "survey_answers.csv": ANSWERS,
        "company.json": COMPANY,
        "meetings/2026-01-05-ops-sync.txt": MEETING,
        "docs/q1_plan.md": DOC,
    }


def write_pack(root: Path, files: Mapping[str, str | bytes]) -> Path:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode("utf-8") if isinstance(content, str) else content
        path.write_bytes(data)
    return root
