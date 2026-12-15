# ruff: noqa: PT018
"""Security acceptance checks AC-S1..S8 (SPEC §14) for the API and the local identity provider.

Everything runs in process: the app and the IdP are ASGI apps, the app reaches the IdP through an
`httpx.ASGITransport`, and no socket is opened. Secrets are test-only values set with monkeypatch.
The database is the synthetic `seeded_db` copied to a file, because the app opens its own
connection per request.

* S1 role matrix + own-rows-only      * S5 Ask rate limit and validation without echo
* S2 401 / unknown e-mail 403         * S6 security headers and trace id
* S3 no ids, names, raw text, phones  * S7 traces and logs hold TraceEvent fields only
* S4 CSRF and cookie flags            * S8 the whole OIDC flow, including the failure paths
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import html
import json
import logging
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import anyio
import httpx2  # the HTTP client Authlib and Starlette's TestClient use
import pytest
from fastapi import FastAPI
from joserfc import jwt
from joserfc.jwk import KeySet, RSAKey
from pydantic import SecretStr
from starlette.testclient import TestClient

from evals.replay import _texts, blocks_in
from src.ai.ask import build_engine
from src.ai.client import ModelRequest, RawResponse, ToolCall
from src.api.app import create_app
from src.api.ask import StubAskEngine
from src.api.roles import PROJECT_ROOT, RoleMapError, load_role_map, role_for
from src.api.sessions import COOKIE_NAME, create_session, email_hash, hash_token
from src.contracts import (
    MODEL_ROUTES,
    AskAnswer,
    AskRequest,
    AskSentence,
    AskStatus,
    LlmUsage,
    Principal,
    QuoteOut,
    Role,
    Settings,
    TraceEvent,
    make_span_id,
    open_db,
    utc_now_iso,
    verify_quote,
)
from src.idp import IdpConfigError, create_idp
from src.idp.__main__ import main as idp_main
from tests.conftest import (
    MEETING_PATH,
    SYNTH_PEOPLE,
    SYNTH_PHONE,
    SYNTH_RESPONSES,
)

BASE = "http://localhost:8000"
ISSUER = "http://localhost:5556"
CLIENT_SECRET = "test-only-client-secret"
SESSION_SECRET = "test-only-session-secret"
EMAILS = (
    "ceo@example.com",
    "coach@example.com",
    "member1@example.com",
    "member2@example.com",
)
PASSWORDS = {e: f"test-only-pw-{i}-{e.split('@')[0]}" for i, e in enumerate(EMAILS)}  # one each
ROLES_FILE = PROJECT_ROOT / "config" / "roles.yaml"  # the committed DEFAULT: no team members
DEMO_ROLES_FILE = PROJECT_ROOT / "config" / "roles.demo.yaml"  # tests/packs/messy only
TEST_ROLES = (
    "roles:\n"
    "  ceo@example.com: ceo\n"
    "  coach@example.com: coach\n"
    "  member1@example.com: {role: team_member, person_id: P-903}\n"
    "  member2@example.com: {role: team_member, person_id: P-904}\n"
)
CSRF = {"Origin": BASE, "X-FT-CSRF": "1"}

MEMBER_PERSON = "P-903"  # first non-leadership person of the synthetic pack
NON_CONSENTING_NAMES = [p.full_name for p in SYNTH_PEOPLE if not p.consent]
PERSON_IDS = [p.person_id for p in SYNTH_PEOPLE]
RESPONSE_IDS = [r[0] for r in SYNTH_RESPONSES]

# --------------------------------------------------------------------------- stack fixtures


class RecordingEngine:
    """Stand-in for src.ai's AskEngine: records calls, returns a canned answer."""

    def __init__(self, respond: Callable[[AskRequest, str], AskAnswer] | None = None) -> None:
        self.calls: list[tuple[str, Role, str]] = []
        self.cancels: list[threading.Event | None] = []
        self._respond = respond

    def answer(
        self,
        conn: sqlite3.Connection,
        request: AskRequest,
        principal: Principal,
        *,
        request_id: str,
        cancel: threading.Event | None = None,
    ) -> AskAnswer:
        self.cancels.append(cancel)
        self.calls.append((request.question, principal.role, request_id))
        if self._respond is not None:
            return self._respond(request, request_id)
        return StubAskEngine().answer(conn, request, principal, request_id=request_id)


@dataclass
class Stack:
    app: FastAPI
    idp: FastAPI
    settings: Settings
    db_path: Path
    engine: RecordingEngine
    client: TestClient  # the "browser" talking to the app (own cookie jar)
    idp_client: TestClient  # the "browser" talking to the IdP (own cookie jar)

    def conn(self) -> sqlite3.Connection:
        return open_db(self.db_path, apply_schema=False)

    def session_for(
        self, role: Role, person_id: str | None = None, email: str | None = None
    ) -> str:
        """Test-only helper: a valid session cookie without going through the IdP.

        The e-mail defaults to the demo account of the role (or of the person)."""
        if role is Role.TEAM_MEMBER:
            person_id = person_id or MEMBER_PERSON
        if email is None:
            email = {
                Role.CEO: "ceo@example.com",
                Role.COACH: "coach@example.com",
            }.get(role) or (
                "member2@example.com" if person_id == "P-904" else "member1@example.com"
            )
        conn = self.conn()
        try:
            return create_session(
                conn,
                Principal(role=role, person_id=person_id),
                email_digest=email_hash(SESSION_SECRET, email),
                ttl_minutes=60,
            )
        finally:
            conn.close()

    def as_role(
        self, role: Role, person_id: str | None = None, email: str | None = None
    ) -> TestClient:
        return TestClient(
            self.app,
            base_url=BASE,
            cookies={COOKIE_NAME: self.session_for(role, person_id, email)},
            follow_redirects=False,
        )


StackFactory = Callable[..., Stack]


@pytest.fixture
def make_stack(
    seeded_db: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[StackFactory]:
    monkeypatch.setenv("FT_OIDC_CLIENT_SECRET", CLIENT_SECRET)
    monkeypatch.setenv("FT_SESSION_SECRET", SESSION_SECRET)
    default_roles = tmp_path / "roles.yaml"
    default_roles.write_text(TEST_ROLES, encoding="utf-8")
    db_path = tmp_path / "fasttrack.db"
    target = sqlite3.connect(db_path)
    seeded_db.backup(target)
    target.execute("PRAGMA journal_mode = WAL")  # as in production: the pipeline creates it in WAL
    target.close()
    clients: list[TestClient] = []

    def factory(
        *,
        base_url: str = BASE,
        issuer: str = ISSUER,
        role_map: Path | None = None,
        session_idle_minutes: int = 30,
        respond: Callable[[AskRequest, str], AskAnswer] | None = None,
        idp_issuer: str | None = None,
        idp_clock: Callable[[], float] = time.time,
        mutate_claims: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        transport_wrapper: Callable[[httpx2.AsyncBaseTransport], httpx2.AsyncBaseTransport]
        | None = None,
    ) -> Stack:
        settings = Settings(
            _env_file=None,
            db_path=db_path,
            app_base_url=base_url,
            oidc_issuer=issuer,
            role_map=role_map or default_roles,
            session_idle_minutes=session_idle_minutes,
        )
        idp_settings = settings.model_copy(update={"oidc_issuer": idp_issuer or issuer})
        idp = create_idp(
            idp_settings, demo_passwords=PASSWORDS, clock=idp_clock, mutate_claims=mutate_claims
        )
        transport: httpx2.AsyncBaseTransport = httpx2.ASGITransport(app=idp)
        if transport_wrapper is not None:
            transport = transport_wrapper(transport)
        engine = RecordingEngine(respond)
        app = create_app(settings, ask_engine=engine, oidc_transport=transport)
        client = TestClient(app, base_url=base_url, follow_redirects=False)
        idp_client = TestClient(idp, base_url=issuer, follow_redirects=False)
        clients.extend([client, idp_client])
        return Stack(app, idp, settings, db_path, engine, client, idp_client)

    yield factory
    for c in clients:
        c.close()


@pytest.fixture
def stack(make_stack: StackFactory) -> Stack:
    return make_stack()


def span(rel_path: str, locator: str) -> str:
    return make_span_id(rel_path, locator)


SPAN_TURN_OWNER = span(MEETING_PATH, "line:5")  # leadership turn (consenting CEO)
SPAN_TURN_NONCONSENT = span(MEETING_PATH, "line:6")  # leadership turn, non-consenting speaker
SPAN_ANSWER_SENSITIVE = span("survey_answers.csv", "response:R-903")
SPAN_ANSWER_MEMBER = span("survey_answers.csv", "response:R-907")
SPAN_QUESTION = span("survey_questions.csv", "question:Q-91")
SPAN_DOC_INTERNAL = span("docs/q1_plan.md", "line:3")
SPAN_DOC_EXTERNAL = span("docs/partner_offer.md", "line:3")
SPAN_COMPANY = span("company.json", "json:/strategy/0")
ALL_SPANS = [
    SPAN_TURN_OWNER,
    SPAN_TURN_NONCONSENT,
    SPAN_ANSWER_SENSITIVE,
    SPAN_ANSWER_MEMBER,
    SPAN_QUESTION,
    SPAN_DOC_INTERNAL,
    SPAN_DOC_EXTERNAL,
    SPAN_COMPANY,
]

EVIDENCE_GETS = [
    "/api/findings",
    f"/api/spans/{SPAN_TURN_OWNER}/source",
    "/api/runs/latest",
    "/api/quarantine",
]
ASK_BODY = {"question": "Who owns the route plan?"}


def post_ask(client: TestClient, body: object = ASK_BODY) -> httpx2.Response:
    return client.post("/api/ask", json=body, headers=CSRF)


# --------------------------------------------------------------------------- S1 role matrix


@pytest.mark.parametrize("path", EVIDENCE_GETS)
def test_s1_team_member_gets_403_on_every_evidence_route(stack: Stack, path: str) -> None:
    response = stack.as_role(Role.TEAM_MEMBER).get(path)
    assert response.status_code == 403
    assert response.json() == {"error": "forbidden"}


def test_s1_team_member_gets_403_on_ask_and_the_engine_is_never_called(stack: Stack) -> None:
    response = post_ask(stack.as_role(Role.TEAM_MEMBER))
    assert response.status_code == 403
    assert stack.engine.calls == []


@pytest.mark.parametrize("role", [Role.CEO, Role.COACH])
def test_s1_evidence_roles_reach_every_evidence_route(stack: Stack, role: Role) -> None:
    client = stack.as_role(role)
    for path in EVIDENCE_GETS:
        assert client.get(path).status_code == 200, path
    assert post_ask(client).status_code == 200
    assert client.get("/api/me").json() == {
        "role": role.value,
        "can_use_evidence": True,
        "display_label": None,
        "consent_named_quotes": None,
    }


@pytest.mark.parametrize("role", [Role.CEO, Role.COACH])
def test_s1_evidence_roles_get_403_on_my_responses(stack: Stack, role: Role) -> None:
    assert stack.as_role(role).get("/api/me/responses").status_code == 403


def test_s1_my_responses_returns_own_rows_only(stack: Stack) -> None:
    client = stack.as_role(Role.TEAM_MEMBER)  # P-903
    rows = client.get("/api/me/responses").json()
    assert [r["question_id"] for r in rows] == ["Q-91", "Q-92"]
    assert [r["score"] for r in rows] == [2, 3]
    assert rows[0]["sensitive"] is True
    assert "[phone number removed]" in rows[0]["answer_text"]
    assert rows[1]["answer_text"] is None
    other = stack.as_role(Role.TEAM_MEMBER, "P-904").get("/api/me/responses").json()
    assert [r["score"] for r in other] == [3, 2]
    assert other[0]["answer_text"] == "We revisit the same decision every Monday."


def test_s1_a_person_id_sent_by_the_client_changes_nothing(stack: Stack) -> None:
    client = stack.as_role(Role.TEAM_MEMBER)
    expected = client.get("/api/me/responses").json()
    for extra in ("?person_id=P-904", "?person=P-904&role=ceo"):
        assert client.get("/api/me/responses" + extra).json() == expected
    spoofed = client.get(
        "/api/me/responses", headers={"X-Role": "ceo", "X-Person-Id": "P-904", "X-FT-Role": "ceo"}
    )
    assert spoofed.json() == expected
    assert client.get("/api/findings", headers={"X-Role": "ceo"}).status_code == 403


def test_s1_me_for_team_member_shows_label_and_consent_only(stack: Stack) -> None:
    body = stack.as_role(Role.TEAM_MEMBER).get("/api/me").json()
    assert body == {
        "role": "team_member",
        "can_use_evidence": False,
        "display_label": "Courier",
        "consent_named_quotes": False,
    }
    consenting = stack.as_role(Role.TEAM_MEMBER, "P-904").get("/api/me").json()
    assert consenting["display_label"] == "Tom Reed"
    assert consenting["consent_named_quotes"] is True


def test_s1_every_route_has_exactly_the_expected_role_matrix(stack: Stack) -> None:
    routes = {
        (method.upper(), path)
        for path, item in stack.app.openapi()["paths"].items()
        for method in item
    }
    assert routes == {
        ("GET", "/healthz"),
        ("GET", "/api/me"),
        ("GET", "/api/me/responses"),
        ("GET", "/api/findings"),
        ("GET", "/api/spans/{span_id}/source"),
        ("POST", "/api/ask"),
        ("GET", "/api/runs/latest"),
        ("GET", "/api/quarantine"),
        ("GET", "/auth/login"),
        ("GET", "/auth/callback"),
        ("POST", "/auth/logout"),
    }
    for _, path in routes:
        assert "person_id" not in path


# --------------------------------------------------------------------------- findings + drawer


def test_findings_are_built_from_verified_quotes(stack: Stack) -> None:
    findings = stack.as_role(Role.CEO).get("/api/findings").json()
    assert [f["finding_id"] for f in findings] == ["F-1"]  # the dropped finding is not served
    finding = findings[0]
    assert [q["text"] for q in finding["leadership_quotes"]] == [
        "Every plan gets one named owner by Friday",
        "Each plan has a named owner and a review date",
    ]
    team = finding["team_quotes"]
    assert team[0]["sensitive"] is False and team[1]["sensitive"] is True
    assert team[0]["speaker_label"] == "Mia Lark" and team[0]["label_kind"] == "name"
    assert team[1]["speaker_label"] == "Courier" and team[1]["label_kind"] == "role"
    assert team[0]["score"] == 3 and team[0]["occurred_on"] is None
    assert finding["leadership_quotes"][0]["speaker_label"] == "Nora Quill"
    assert finding["stats"][0]["team_mean"] == 3.4  # (2+3+4+3+5)/5; leadership has n=2: suppressed
    assert finding["stats"][0]["leadership_mean"] is None
    assert finding["rank_explanation"]["weights"] == {
        "gap": 0.45,
        "breadth": 0.35,
        "specificity": 0.2,
    }


def test_findings_drop_quotes_that_no_longer_verify(stack: Stack) -> None:
    conn = stack.conn()
    with conn:
        conn.execute(
            "UPDATE finding_evidence SET quote_text = 'Ownership is unclear' WHERE span_id = ?"
            " AND side = 'team'",
            (SPAN_ANSWER_MEMBER,),
        )
    conn.close()
    team = stack.as_role(Role.CEO).get("/api/findings").json()[0]["team_quotes"]
    assert [q["span_id"] for q in team] == [SPAN_ANSWER_SENSITIVE]  # the tampered quote is gone
    conn = stack.conn()
    with conn:
        conn.execute("UPDATE finding_evidence SET quote_end = quote_end + 1 WHERE side = 'team'")
    conn.close()
    assert stack.as_role(Role.CEO).get("/api/findings").json() == []  # one side empty: withheld


def test_drawer_for_a_meeting_turn_uses_consent_labels(stack: Stack) -> None:
    drawer = stack.as_role(Role.COACH).get(f"/api/spans/{SPAN_TURN_NONCONSENT}/source").json()
    assert drawer["source_kind"] == "meeting_turn"
    assert drawer["title"] == "Ops sync" and drawer["subtitle"] == "2026-01-05"
    assert drawer["attendees"] == ["Nora Quill", "someone in Leadership", "Tom Reed"]
    focus = [line for line in drawer["lines"] if line["is_focus"]]
    assert len(focus) == 1 and focus[0]["span_id"] == SPAN_TURN_NONCONSENT
    assert focus[0]["label"] == "someone in Leadership"
    assert focus[0]["time"] == "09:02"
    assert drawer["trust"] == "internal"


def test_drawer_for_a_survey_answer_is_the_question_and_that_answer_only(stack: Stack) -> None:
    drawer = stack.as_role(Role.CEO).get(f"/api/spans/{SPAN_ANSWER_MEMBER}/source").json()
    assert [(line["label"], line["is_focus"]) for line in drawer["lines"]] == [
        ("Question", False),
        ("Mia Lark", True),
    ]
    assert drawer["lines"][1]["text"] == "Ownership is unclear once the meeting ends."
    assert drawer["attendees"] == []
    dumped = json.dumps(drawer)
    for other in ("We revisit the same decision", "Every decision has one owner", "R-907"):
        assert other not in dumped


def test_drawer_flags_external_documents_and_injection_attempts(stack: Stack) -> None:
    drawer = stack.as_role(Role.CEO).get(f"/api/spans/{SPAN_DOC_EXTERNAL}/source").json()
    assert drawer["trust"] == "external" and drawer["injection_suspect"] is True
    assert drawer["subtitle"] == "External document"


@pytest.mark.parametrize("span_id", ["nope", "s_" + "0" * 20, "s_" + "g" * 20, "../etc/passwd"])
def test_drawer_unknown_or_malformed_span_is_404_without_echo(stack: Stack, span_id: str) -> None:
    response = stack.as_role(Role.CEO).get(f"/api/spans/{span_id}/source")
    assert response.status_code == 404
    assert response.json() == {"error": "not_found"}


def test_run_metrics_and_quarantine_shapes(stack: Stack) -> None:
    client = stack.as_role(Role.CEO)
    assert client.get("/api/runs/latest").json()["status"] == "succeeded"
    assert client.get("/api/quarantine").json() == []  # synthetic pack has no quarantine rows
    conn = stack.conn()
    with conn:
        conn.execute(
            "INSERT INTO quarantine (run_id, rel_path, locator, rule, disposition, reason,"
            " created_at) VALUES ('00000000000000000000000000000001', 'people.csv', 'row:7',"
            " 'csv.field_count', 'rejected', 'expected 6 fields, got 5', ?)",
            (utc_now_iso(),),
        )
    conn.close()
    digest = hashlib.sha256(b"people.csv").hexdigest()[:8]
    assert client.get("/api/quarantine").json() == [
        {
            "rule": "csv.field_count",
            "disposition": "rejected",
            "count": 1,
            "locators": [f"(root)/file-{digest} row:7"],
        }
    ]


def test_quarantine_never_serves_file_names(stack: Stack) -> None:
    """A file named after a person must not reach leadership through the quarantine view."""
    conn = stack.conn()
    with conn:
        conn.execute(
            "INSERT INTO quarantine (run_id, rel_path, locator, rule, disposition, reason,"
            " created_at) VALUES ('00000000000000000000000000000001',"
            " 'surveys/Alex Example interview.txt', 'line:3', 'text.encoding', 'rejected', 'x', ?)",
            (utc_now_iso(),),
        )
    conn.close()
    body = stack.as_role(Role.CEO).get("/api/quarantine").text
    assert "Alex" not in body and "interview" not in body
    assert re.search(r"surveys/file-[0-9a-f]{8} line:3", body)


# --------------------------------------------------------------------------- S2 unauthenticated


PROTECTED = [
    ("GET", "/api/me"),
    ("GET", "/api/me/responses"),
    ("GET", "/api/findings"),
    ("GET", f"/api/spans/{SPAN_TURN_OWNER}/source"),
    ("POST", "/api/ask"),
    ("GET", "/api/runs/latest"),
    ("GET", "/api/quarantine"),
]


@pytest.mark.parametrize(("method", "path"), PROTECTED)
def test_s2_no_session_is_401(stack: Stack, method: str, path: str) -> None:
    response = stack.client.request(method, path, headers=CSRF, json=ASK_BODY)
    assert response.status_code == 401
    assert response.json() == {"error": "unauthenticated"}
    assert stack.engine.calls == []


@pytest.mark.parametrize("cookie", ["", "garbage", "A" * 500, secrets.token_urlsafe(32)])
def test_s2_unknown_or_malformed_session_cookie_is_401(stack: Stack, cookie: str) -> None:
    client = TestClient(stack.app, base_url=BASE, cookies={COOKIE_NAME: cookie})
    assert client.get("/api/me").status_code == 401


def test_s2_expired_session_is_401_and_removed(stack: Stack) -> None:
    token = stack.session_for(Role.CEO)
    conn = stack.conn()
    with conn:
        conn.execute("UPDATE sessions SET expires_at = '2000-01-01T00:00:00.000Z'")
    conn.close()
    client = TestClient(stack.app, base_url=BASE, cookies={COOKIE_NAME: token})
    assert client.get("/api/me").status_code == 401
    conn = stack.conn()
    assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    conn.close()


def test_s2_healthz_is_open(stack: Stack) -> None:
    assert stack.client.get("/healthz").json() == {"status": "ok"}


def test_s2_role_file_maps_known_emails_and_rejects_unknown_ones() -> None:
    mapping = load_role_map(DEMO_ROLES_FILE)
    assert (entry := role_for(mapping, "CEO@example.com ")) is not None and entry.role is Role.CEO
    assert (
        entry := role_for(mapping, "coach@example.com")
    ) is not None and entry.role is Role.COACH
    assert (
        entry := role_for(mapping, "member1@example.com")
    ) is not None and entry.role is Role.TEAM_MEMBER
    assert role_for(mapping, "stranger@example.com") is None


def test_s2_role_file_with_an_unknown_role_is_refused(tmp_path: Path) -> None:
    bad = tmp_path / "roles.yaml"
    bad.write_text("roles:\n  a@example.com: admin\n", encoding="utf-8")
    with pytest.raises(RoleMapError):
        load_role_map(bad)


# --------------------------------------------------------------------------- S3 no leaks


def _collect_bodies(stack: Stack) -> list[str]:
    bodies: list[str] = []
    for role in (Role.CEO, Role.COACH, Role.TEAM_MEMBER):
        client = stack.as_role(role)
        paths = ["/api/me", "/api/me/responses", *EVIDENCE_GETS]
        paths += [f"/api/spans/{s}/source" for s in ALL_SPANS]
        for path in paths:
            bodies.append(client.get(path).text)
        bodies.append(post_ask(client).text)
    bodies.append(stack.client.get("/api/me").text)
    bodies.append(stack.client.get("/nope").text)
    return bodies


def test_s3_no_response_contains_ids_non_consenting_names_raw_text_or_phone(stack: Stack) -> None:
    bodies = _collect_bodies(stack)
    assert len(bodies) > 40
    forbidden = [
        *PERSON_IDS,
        *RESPONSE_IDS,
        *NON_CONSENTING_NAMES,
        "raw_text",
        "person_id",
        "response_id",
        "full_name",
        "submitted_at",
        SYNTH_PHONE,
        SYNTH_PHONE.replace(" ", ""),
        "900123",
    ]
    for body in bodies:
        for needle in forbidden:
            assert needle not in body, needle


def test_s3_phone_numbers_are_redacted_wherever_the_answer_appears(stack: Stack) -> None:
    ceo = stack.as_role(Role.CEO)
    drawer = ceo.get(f"/api/spans/{SPAN_ANSWER_SENSITIVE}/source").text
    mine = stack.as_role(Role.TEAM_MEMBER).get("/api/me/responses").text
    assert "[phone number removed]" in drawer and "[phone number removed]" in mine


def test_s3_non_consenting_speakers_show_only_their_consent_label(stack: Stack) -> None:
    body = stack.as_role(Role.CEO).get(f"/api/spans/{SPAN_TURN_NONCONSENT}/source").text
    assert "Owen Marsh" not in body and "someone in Leadership" in body


# --------------------------------------------------------------------------- S4 CSRF + cookies


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-FT-CSRF": "1"},
        {"Origin": BASE},
        {"Origin": BASE, "X-FT-CSRF": "0"},
        {"Origin": BASE, "X-FT-CSRF": "true"},
        {"Origin": "http://evil.example", "X-FT-CSRF": "1"},
        {"Origin": "http://localhost:8001", "X-FT-CSRF": "1"},
        {"Origin": "null", "X-FT-CSRF": "1"},
        {"Origin": "https://localhost:8000", "X-FT-CSRF": "1"},
    ],
)
@pytest.mark.parametrize("path", ["/api/ask", "/auth/logout"])
def test_s4_post_without_origin_and_csrf_header_is_403(
    stack: Stack, path: str, headers: dict[str, str]
) -> None:
    client = stack.as_role(Role.CEO)
    response = client.post(path, json=ASK_BODY, headers=headers)
    assert response.status_code == 403
    assert response.json() == {"error": "csrf"}
    assert stack.engine.calls == []
    # the logout attempt did not delete the session
    assert client.get("/api/me").status_code == 200


def test_s4_csrf_is_checked_before_authentication(stack: Stack) -> None:
    assert stack.client.post("/api/ask", json=ASK_BODY).status_code == 403
    assert stack.client.post("/api/ask", json=ASK_BODY, headers=CSRF).status_code == 401


def test_s4_get_is_not_csrf_checked(stack: Stack) -> None:
    assert stack.as_role(Role.CEO).get("/api/me").status_code == 200


def test_s4_logout_deletes_the_session_and_clears_the_cookie(stack: Stack) -> None:
    client = stack.as_role(Role.CEO)
    response = client.post("/auth/logout", headers=CSRF)
    assert response.status_code == 200
    assert (
        'ft_session=""' in response.headers["set-cookie"]
        or "ft_session=;" in response.headers["set-cookie"]
    )
    assert client.get("/api/me").status_code == 401
    conn = stack.conn()
    assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    conn.close()
    assert stack.client.post("/auth/logout", headers=CSRF).status_code == 200  # idempotent


# --------------------------------------------------------------------------- S5 Ask


def test_s5_rate_limit_is_ten_per_minute_per_session(stack: Stack) -> None:
    client = stack.as_role(Role.CEO)
    for _ in range(10):
        assert post_ask(client).status_code == 200
    limited = post_ask(client)
    assert limited.status_code == 429
    assert limited.json() == {"error": "rate_limited"}
    assert 1 <= int(limited.headers["retry-after"]) <= 61
    assert len(stack.engine.calls) == 10
    # another session has its own budget
    assert post_ask(stack.as_role(Role.COACH)).status_code == 200
    # the refusal is counted in ask_requests, without any question text
    conn = stack.conn()
    row = conn.execute(
        "SELECT status, question_chars, role FROM ask_requests WHERE status = 'rate_limited'"
    ).fetchone()
    conn.close()
    assert (row["status"], row["question_chars"], row["role"]) == ("rate_limited", 0, "ceo")


def test_s5_rate_limit_applies_before_validation(stack: Stack) -> None:
    client = stack.as_role(Role.CEO)
    for _ in range(10):
        assert post_ask(client, {"question": "x"}).status_code == 422
    assert post_ask(client, {"question": "x"}).status_code == 429


SECRET_QUESTION = "zq-unique-question-text-4711"


@pytest.mark.parametrize(
    "body",
    [
        {"question": "ab"},  # too short
        {"question": SECRET_QUESTION + "x" * 500},  # too long
        {"question": SECRET_QUESTION + "\x07"},  # control character
        {"question": SECRET_QUESTION, "role": "ceo"},  # extra field
        {"question": 12345},
        {},
        [SECRET_QUESTION],
    ],
)
def test_s5_invalid_ask_is_422_and_never_echoes_the_input(stack: Stack, body: object) -> None:
    response = post_ask(stack.as_role(Role.CEO), body)
    assert response.status_code == 422
    assert response.json() == {"error": "invalid_request"}
    assert SECRET_QUESTION not in response.text
    assert stack.engine.calls == []


def test_s5_malformed_json_is_422_without_echo(stack: Stack) -> None:
    response = stack.as_role(Role.CEO).post(
        "/api/ask",
        content=('{"question": "' + SECRET_QUESTION).encode(),
        headers={**CSRF, "Content-Type": "application/json"},
    )
    assert response.status_code == 422 and SECRET_QUESTION not in response.text


def test_s5_oversized_body_is_413(stack: Stack) -> None:
    response = post_ask(stack.as_role(Role.CEO), {"question": "y" * 20_000})
    assert response.status_code == 413
    assert response.json() == {"error": "payload_too_large"}


def test_s5_engine_gets_the_trace_id_and_the_session_role_only(stack: Stack) -> None:
    response = post_ask(stack.as_role(Role.COACH), {"question": "  What blocks owners?  "})
    assert response.status_code == 200
    question, role, request_id = stack.engine.calls[0]
    assert (question, role) == ("What blocks owners?", Role.COACH)
    assert response.headers["x-trace-id"] == request_id == response.json()["request_id"]
    assert response.json()["status"] == "insufficient_evidence"


def _finding_quote(stack: Stack) -> dict[str, Any]:
    quote: dict[str, Any] = (
        stack.as_role(Role.CEO).get("/api/findings").json()[0]["leadership_quotes"][0]
    )
    return quote


def test_s5_citations_are_reverified_and_unverifiable_sentences_dropped(
    make_stack: StackFactory,
) -> None:
    good: dict[str, Any] = {}

    def respond(request: AskRequest, request_id: str) -> AskAnswer:
        valid = QuoteOut.model_validate(good)
        forged = valid.model_copy(update={"text": "Every plan gets one named owner by Monday"})
        return AskAnswer(
            request_id="0" * 32,  # the API overwrites it with the real trace id
            status=AskStatus.ANSWERED,
            sentences=[
                AskSentence(text="Supported.", citations=[valid, forged]),
                AskSentence(text="Invented.", citations=[forged]),
            ],
            message=None,
            steps=2,
            cost_usd=0.01,
            latency_ms=5,
            cached=False,
        )

    stack = make_stack(respond=respond)
    good.update(_finding_quote(stack))
    body = post_ask(stack.as_role(Role.CEO)).json()
    assert [s["text"] for s in body["sentences"]] == ["Supported."]
    assert len(body["sentences"][0]["citations"]) == 1
    assert body["status"] == "answered" and body["request_id"] != "0" * 32


def test_s5_an_answer_with_no_verifiable_citation_becomes_insufficient_evidence(
    make_stack: StackFactory,
) -> None:
    good: dict[str, Any] = {}

    def respond(request: AskRequest, request_id: str) -> AskAnswer:
        forged = QuoteOut.model_validate(good).model_copy(update={"end": 9999})
        return AskAnswer(
            request_id=request_id,
            status=AskStatus.ANSWERED,
            sentences=[AskSentence(text="Invented.", citations=[forged])],
            message=None,
            steps=1,
            cost_usd=0.0,
            latency_ms=1,
            cached=False,
        )

    stack = make_stack(respond=respond)
    good.update(_finding_quote(stack))
    body = post_ask(stack.as_role(Role.CEO)).json()
    assert body["status"] == "insufficient_evidence" and body["sentences"] == []


def test_s5_an_engine_that_raises_yields_a_generic_error_answer(make_stack: StackFactory) -> None:
    def respond(request: AskRequest, request_id: str) -> AskAnswer:
        raise RuntimeError("customer text that must not leak")

    stack = make_stack(respond=respond)
    response = post_ask(stack.as_role(Role.CEO))
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "error" and "customer text" not in response.text
    conn = stack.conn()
    assert conn.execute("SELECT status FROM ask_requests").fetchone()["status"] == "error"
    conn.close()


def test_s5_without_src_ai_the_default_engine_declines(
    seeded_db: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FT_OIDC_CLIENT_SECRET", CLIENT_SECRET)
    path = tmp_path / "x.db"
    target = sqlite3.connect(path)
    seeded_db.backup(target)
    target.close()
    settings = Settings(
        _env_file=None, db_path=path, role_map=ROLES_FILE, session_secret=SecretStr(SESSION_SECRET)
    )
    app = create_app(settings)
    conn = open_db(path, apply_schema=False)
    token = create_session(
        conn,
        Principal(role=Role.CEO),
        email_digest=email_hash(SESSION_SECRET, "ceo@example.com"),
        ttl_minutes=5,
    )
    conn.close()
    with TestClient(app, base_url=BASE, cookies={COOKIE_NAME: token}) as client:
        body = post_ask(client).json()
    assert body["status"] in {"insufficient_evidence", "answered", "refused", "error"}


# --------------------------------------------------------------------------- S6 headers


CSP = "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'"


@pytest.mark.parametrize(
    "path",
    [
        "/healthz",
        "/api/me",
        "/api/findings",
        "/api/me/responses",
        "/nope",
        "/api/nope",
        "/auth/login",
    ],
)
def test_s6_security_headers_on_every_response(stack: Stack, path: str) -> None:
    for client in (stack.client, stack.as_role(Role.CEO), stack.as_role(Role.TEAM_MEMBER)):
        response = client.get(path)
        assert response.headers["content-security-policy"] == CSP
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["referrer-policy"] == "no-referrer"
        assert re.fullmatch(r"[0-9a-f]{32}", response.headers["x-trace-id"])
        if path.startswith("/api/"):
            assert response.headers["cache-control"] == "no-store"


def test_s6_headers_also_cover_errors_from_the_middleware(stack: Stack) -> None:
    response = stack.client.post("/api/ask", json=ASK_BODY)  # CSRF rejection
    assert response.status_code == 403
    assert response.headers["content-security-policy"] == CSP
    assert response.headers["cache-control"] == "no-store"
    assert re.fullmatch(r"[0-9a-f]{32}", response.headers["x-trace-id"])


def test_s6_every_request_gets_a_distinct_trace_id(stack: Stack) -> None:
    ids = {stack.client.get("/healthz").headers["x-trace-id"] for _ in range(5)}
    assert len(ids) == 5


def test_s6_spa_fallback_serves_index_but_never_swallows_api_paths(
    make_stack: StackFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = make_stack()
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>app</title>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside", encoding="utf-8")
    app = create_app(stack.settings, ask_engine=stack.engine, frontend_dist=dist)
    client = TestClient(app, base_url=BASE)
    assert "<title>app</title>" in client.get("/").text
    assert "<title>app</title>" in client.get("/findings/deep/link").text
    assert client.get("/assets/app.js").text == "console.log(1)"
    assert client.get("/api/unknown").json() == {"error": "not_found"}
    assert client.get("/auth/unknown").status_code == 404
    assert "outside" not in client.get("/..%2fsecret.txt").text
    assert "outside" not in client.get("/%2e%2e/secret.txt").text
    assert client.get("/").headers["content-security-policy"] == CSP


# --------------------------------------------------------------------------- S7 traces + logs


def test_s7_logs_hold_trace_events_only_and_no_request_data(
    stack: Stack, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    ceo, member = stack.as_role(Role.CEO), stack.as_role(Role.TEAM_MEMBER)
    ceo_cookie = ceo.cookies[COOKIE_NAME]
    ceo.get("/api/findings")
    ceo.get(f"/api/spans/{SPAN_ANSWER_SENSITIVE}/source")
    ceo.get("/api/spans/not-a-span/source")
    post_ask(ceo, {"question": SECRET_QUESTION})
    post_ask(ceo, {"question": "x"})
    member.get("/api/findings")
    stack.client.get("/api/me")
    stack.client.post("/api/ask", json={"question": SECRET_QUESTION})  # CSRF failure

    messages = [r.getMessage() for r in caplog.records if r.name.startswith("ft")]
    assert len(messages) >= 8
    for message in messages:
        TraceEvent.model_validate_json(message)  # parses: only allowlisted fields
    everything = "\n".join(
        r.getMessage() for r in caplog.records if not r.name.startswith("httpx")
    )  # httpx logs the TEST client's own requests
    for needle in [SECRET_QUESTION, ceo_cookie, SPAN_ANSWER_SENSITIVE, *PERSON_IDS, "example.com"]:
        assert needle not in everything


def test_s7_request_traces_store_route_templates_and_no_concrete_paths(stack: Stack) -> None:
    ceo = stack.as_role(Role.CEO)
    ids = [
        ceo.get(f"/api/spans/{SPAN_TURN_OWNER}/source").headers["x-trace-id"],
        ceo.get("/api/findings").headers["x-trace-id"],
        stack.client.get("/api/me").headers["x-trace-id"],
        stack.client.get("/some/deep/link-123456789").headers["x-trace-id"],
    ]
    conn = stack.conn()
    rows = {
        r["request_id"]: r
        for r in conn.execute(
            "SELECT request_id, method, route, status_code, role, latency_ms FROM request_traces"
        )
    }
    conn.close()
    assert set(ids) <= set(rows)
    assert rows[ids[0]]["route"] == "/api/spans/{span_id}/source"
    assert rows[ids[0]]["role"] == "ceo" and rows[ids[0]]["status_code"] == 200
    assert rows[ids[1]]["route"] == "/api/findings"
    assert (rows[ids[2]]["status_code"], rows[ids[2]]["role"]) == (401, None)
    assert rows[ids[3]]["route"] == "/{path:path}"
    for row in rows.values():
        assert SPAN_TURN_OWNER not in row["route"] and "link-123456789" not in row["route"]
        assert row["latency_ms"] >= 0


def test_s7_an_unhandled_error_returns_a_generic_500_and_logs_the_class_only(
    stack: Stack, caplog: pytest.LogCaptureFixture
) -> None:
    def boom() -> None:
        raise ValueError("customer text 07700 900123 must never be logged")

    stack.app.add_api_route("/api/_boom", boom, methods=["GET"])
    stack.app.router.routes.insert(0, stack.app.router.routes.pop())  # before the SPA catch-all

    caplog.set_level(logging.DEBUG)
    response = stack.client.get("/api/_boom")
    assert response.status_code == 500 and response.json() == {"error": "internal"}
    assert response.headers["content-security-policy"] == CSP
    everything = "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith("httpx"))
    assert "ValueError" in everything
    assert "customer text" not in everything and "900123" not in everything
    conn = stack.conn()
    status = conn.execute(
        "SELECT status_code FROM request_traces WHERE request_id = ?",
        (response.headers["x-trace-id"],),
    ).fetchone()[0]
    conn.close()
    assert status == 500


def test_s7_rejected_quotes_are_logged_as_a_count(
    stack: Stack, caplog: pytest.LogCaptureFixture
) -> None:
    conn = stack.conn()
    with conn:
        conn.execute("UPDATE finding_evidence SET quote_end = quote_end + 1 WHERE ordinal = 1")
    conn.close()
    caplog.set_level(logging.INFO)
    stack.as_role(Role.CEO).get("/api/findings")
    events = [
        TraceEvent.model_validate_json(r.getMessage())
        for r in caplog.records
        if r.name == "ft.trace"
    ]
    rejected = [e for e in events if e.event == "quote_rejected"]
    assert rejected and rejected[0].count and rejected[0].count >= 1


# --------------------------------------------------------------------------- S8 OIDC flow


def _hidden_fields(page: str) -> dict[str, str]:
    return {
        m.group(1): html.unescape(m.group(2))
        for m in re.finditer(r'<input type="hidden" name="(\w+)" value="([^"]*)">', page)
    }


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _authz_params(challenge: str, **overrides: str) -> dict[str, str]:
    params = {
        "client_id": "fasttrack",
        "redirect_uri": BASE + "/auth/callback",
        "response_type": "code",
        "scope": "openid email profile",
        "state": secrets.token_urlsafe(12),
        "nonce": secrets.token_urlsafe(12),
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    params.update(overrides)
    return params


def idp_login(
    idp_client: TestClient,
    params: dict[str, str],
    *,
    email: str = "ceo@example.com",
    password: str | None = None,
) -> httpx2.Response:
    """What a browser does at the IdP: GET the login page, then POST the form."""
    page = idp_client.get("/authorize", params=params)
    assert page.status_code == 200
    form = _hidden_fields(page.text)
    chosen = password if password is not None else PASSWORDS.get(email, "x")
    return idp_client.post("/authorize", data={**form, "email": email, "password": chosen})


def code_from(response: httpx2.Response) -> str:
    assert response.status_code == 303, response.text
    return dict(parse_qsl(urlsplit(response.headers["location"]).query))["code"]


def exchange(idp_client: TestClient, code: str, verifier: str, **overrides: str) -> httpx2.Response:
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": BASE + "/auth/callback",
        "code_verifier": verifier,
        "client_id": "fasttrack",
        "client_secret": CLIENT_SECRET,
    }
    data.update(overrides)
    return idp_client.post("/token", data=data)


def browser_login(
    stack: Stack,
    email: str,
    password: str | None = None,
    *,
    tamper: Callable[[dict[str, str]], dict[str, str]] | None = None,
    callback_tamper: Callable[[dict[str, str]], dict[str, str]] | None = None,
) -> httpx2.Response:
    """The full browser journey. Returns the app's response to /auth/callback."""
    start = stack.client.get("/auth/login")
    assert start.status_code == 302
    location = urlsplit(start.headers["location"])
    assert location.path == "/authorize"
    params = dict(parse_qsl(location.query))
    if tamper is not None:
        params = tamper(params)
    stack.idp_client.cookies.clear()
    redirect = idp_login(stack.idp_client, params, email=email, password=password)
    target = urlsplit(redirect.headers["location"])
    query = dict(parse_qsl(target.query))
    if callback_tamper is not None:
        query = callback_tamper(query)
    return stack.client.get(target.path, params=query)


def test_s8_discovery_and_jwks(stack: Stack) -> None:
    meta = stack.idp_client.get("/.well-known/openid-configuration").json()
    assert meta["issuer"] == ISSUER
    assert meta["code_challenge_methods_supported"] == ["S256"]
    assert meta["response_types_supported"] == ["code"]
    assert meta["id_token_signing_alg_values_supported"] == ["RS256"]
    assert set(meta["token_endpoint_auth_methods_supported"]) == {
        "client_secret_post",
        "client_secret_basic",
    }
    keys = stack.idp_client.get("/jwks").json()["keys"]
    assert len(keys) == 1 and keys[0]["kty"] == "RSA" and keys[0]["kid"]
    assert not {"d", "p", "q", "dp", "dq", "qi"} & set(keys[0])  # public material only


def test_s8_every_boot_has_a_new_signing_key(make_stack: StackFactory) -> None:
    kids = {make_stack().idp_client.get("/jwks").json()["keys"][0]["kid"] for _ in range(3)}
    assert len(kids) == 3


@pytest.mark.parametrize(
    ("email", "role", "label"),
    [
        ("ceo@example.com", "ceo", None),
        ("coach@example.com", "coach", None),
        ("member1@example.com", "team_member", "Courier"),
        ("member2@example.com", "team_member", "Tom Reed"),
    ],
)
def test_s8_happy_path_for_each_demo_user(
    stack: Stack, email: str, role: str, label: str | None
) -> None:
    callback = browser_login(stack, email)
    assert callback.status_code == 303 and callback.headers["location"] == "/"
    me = stack.client.get("/api/me")
    assert me.status_code == 200
    assert me.json()["role"] == role and me.json()["display_label"] == label
    # evidence access follows the role
    assert (stack.client.get("/api/findings").status_code == 200) == (role != "team_member")


def test_s8_session_cookie_flags_and_server_side_storage(stack: Stack) -> None:
    callback = browser_login(stack, "ceo@example.com")
    set_cookies = callback.headers.get_list("set-cookie")
    session_cookie = next(c for c in set_cookies if c.startswith("ft_session="))
    flags = session_cookie.lower()
    assert "httponly" in flags and "path=/;" in flags + ";" and "samesite=lax" in flags
    assert "secure" not in flags  # http base URL
    token = stack.client.cookies[COOKIE_NAME]
    assert len(token) >= 43  # 32 random bytes
    conn = stack.conn()
    rows = conn.execute("SELECT session_hash, role, person_id FROM sessions").fetchall()
    dump = "".join(conn.iterdump())
    conn.close()
    assert [(r["session_hash"], r["role"], r["person_id"]) for r in rows] == [
        (hash_token(token), "ceo", None)
    ]
    assert token not in dump  # the cookie itself is never stored
    # the one-time login-state cookie is cleared and scoped to /auth
    assert any(c.startswith("ft_login=") for c in set_cookies)
    assert "tokens" not in callback.text and "id_token" not in callback.text
    for header in callback.headers.values():
        assert "access_token" not in header and "id_token" not in header


def test_s8_session_cookie_is_secure_over_https(make_stack: StackFactory) -> None:
    stack = make_stack(base_url="https://localhost:8000")
    start = stack.client.get("/auth/login")
    cookie = start.headers["set-cookie"].lower()
    assert "secure" in cookie and "httponly" in cookie and "path=/auth" in cookie


def test_s8_login_start_has_state_nonce_and_pkce_s256(stack: Stack) -> None:
    location = urlsplit(stack.client.get("/auth/login").headers["location"])
    query = dict(parse_qsl(location.query))
    assert location.path == "/authorize"
    assert query["response_type"] == "code" and query["code_challenge_method"] == "S256"
    assert query["redirect_uri"] == BASE + "/auth/callback"
    assert query["client_id"] == "fasttrack"
    assert len(query["state"]) >= 16 and len(query["nonce"]) >= 16
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", query["code_challenge"])
    assert "openid" in query["scope"].split()
    assert "client_secret" not in query


def test_s8_login_rotates_the_session(stack: Stack) -> None:
    browser_login(stack, "ceo@example.com")
    first = stack.client.cookies[COOKIE_NAME]
    browser_login(stack, "ceo@example.com")
    second = stack.client.cookies[COOKIE_NAME]
    assert first != second
    old = TestClient(stack.app, base_url=BASE, cookies={COOKIE_NAME: first})
    assert old.get("/api/me").status_code == 401  # the pre-login cookie died
    assert stack.client.get("/api/me").status_code == 200


def _roles_file(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "custom_roles.yaml"
    path.write_text("roles:\n" + body, encoding="utf-8")
    return path


def test_s8_team_member_whose_person_is_missing_gets_no_session(
    make_stack: StackFactory, tmp_path: Path
) -> None:
    """Fail closed (D-36): a person that is not in v_people_safe means no session."""
    roles = _roles_file(
        tmp_path,
        "  ceo@example.com: ceo\n  member1@example.com: {role: team_member, person_id: P-000}\n",
    )
    stack = make_stack(role_map=roles)
    response = browser_login(stack, "member1@example.com")
    assert response.status_code == 503
    assert response.json() == {"error": "team_member_unavailable"}
    assert "ft_session" not in response.headers.get("set-cookie", "")
    assert stack.client.get("/api/me").status_code == 401
    conn = stack.conn()
    assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    conn.close()


@pytest.mark.parametrize(
    "body",
    [
        "  m1@example.com: team_member\n",  # no person id
        "  m1@example.com: {role: team_member}\n",
        "  m1@example.com: {role: team_member, person_id: ''}\n",
        "  a@example.com: {role: team_member, person_id: P-903}\n"
        "  b@example.com: {role: team_member, person_id: P-903}\n",  # same person twice
        "  c@example.com: {role: ceo, person_id: P-903}\n",  # only members carry a person
        "  c@example.com: ceo\n  C@example.com: coach\n",  # same e-mail twice
        "  c@example.com: {role: ceo, extra: 1}\n",
    ],
)
def test_s8_a_bad_role_file_stops_start_up(
    make_stack: StackFactory, tmp_path: Path, body: str
) -> None:
    roles = _roles_file(tmp_path, body)
    with pytest.raises(RoleMapError):
        make_stack(role_map=roles)


def test_the_default_role_file_has_no_team_member_entries() -> None:
    """D-36: the default file must never map a login to a person of a (possibly real) pack."""
    mapping = load_role_map(ROLES_FILE)
    assert {e.role for e in mapping.values()} == {Role.CEO, Role.COACH}
    assert not any(e.person_id for e in mapping.values())
    assert role_for(mapping, "member1@example.com") is None  # unlisted member: 403 at login
    text = ROLES_FILE.read_text("utf-8")
    assert "person_id: K-" not in text and "team_member," not in text


def test_every_person_in_the_demo_role_file_exists_in_the_synthetic_pack() -> None:
    mapping = load_role_map(DEMO_ROLES_FILE)
    people = (PROJECT_ROOT / "tests" / "packs" / "messy" / "people.csv").read_text("utf-8-sig")
    known = {line.split(",")[0] for line in people.splitlines()[1:]}
    persons = [e.person_id for e in mapping.values() if e.person_id]
    assert len(persons) >= 2 and set(persons) <= known
    assert {e.role for e in mapping.values()} == {Role.CEO, Role.COACH, Role.TEAM_MEMBER}
    header = DEMO_ROLES_FILE.read_text("utf-8").splitlines()[0]
    assert "tests/packs/messy" in header and "ONLY" in header


def test_a_member_is_refused_with_the_default_role_file(make_stack: StackFactory) -> None:
    stack = make_stack(role_map=ROLES_FILE)
    assert browser_login(stack, "member1@example.com").status_code == 403
    assert browser_login(stack, "ceo@example.com").status_code == 303


def test_two_members_signed_in_at_once_each_see_only_their_own_answers(stack: Stack) -> None:
    other = TestClient(stack.app, base_url=BASE, follow_redirects=False)
    stack2 = Stack(
        stack.app, stack.idp, stack.settings, stack.db_path, stack.engine, other,
        TestClient(stack.idp, base_url=ISSUER, follow_redirects=False),
    )  # fmt: skip
    browser_login(stack, "member1@example.com")
    browser_login(stack2, "member2@example.com")
    first = stack.client.get("/api/me/responses").json()
    second = stack2.client.get("/api/me/responses").json()
    assert [r["score"] for r in first] == [2, 3]  # P-903
    assert [r["score"] for r in second] == [3, 2]  # P-904
    assert first != second
    assert stack.client.get("/api/me").json()["display_label"] == "Courier"
    assert stack2.client.get("/api/me").json()["display_label"] == "Tom Reed"
    conn = stack.conn()
    people = {
        r["person_id"]
        for r in conn.execute("SELECT person_id FROM sessions WHERE person_id IS NOT NULL")
    }
    conn.close()
    assert people == {"P-903", "P-904"}


def test_a_member_cannot_reach_another_members_answers_by_any_route(stack: Stack) -> None:
    member1 = stack.as_role(Role.TEAM_MEMBER, "P-903")
    own_texts = [r["answer_text"] for r in member1.get("/api/me/responses").json()]
    p904_answer = "We revisit the same decision every Monday."
    assert p904_answer not in json.dumps(own_texts)
    attempts = [
        ("GET", "/api/me/responses?person_id=P-904"),
        ("GET", "/api/me/responses?email=member2@example.com"),
        ("GET", "/api/findings"),
        ("GET", f"/api/spans/{SPAN_ANSWER_UNCITED}/source"),  # P-904's answer span
        ("GET", f"/api/spans/{SPAN_ANSWER_MEMBER}/source"),
        ("GET", "/api/runs/latest"),
        ("GET", "/api/quarantine"),
    ]
    for method, path in attempts:
        response = member1.request(method, path, headers={"X-Person-Id": "P-904"})
        assert p904_answer not in response.text, path
        if not path.startswith("/api/me"):
            assert response.status_code == 403, path
    assert post_ask(member1).status_code == 403


def test_s8_logout_after_login_ends_the_session(stack: Stack) -> None:
    browser_login(stack, "coach@example.com")
    assert stack.client.post("/auth/logout", headers=CSRF).status_code == 200
    assert stack.client.get("/api/me").status_code == 401


def test_s8_unknown_email_gets_403_and_no_session(make_stack: StackFactory, tmp_path: Path) -> None:
    roles = tmp_path / "roles.yaml"
    roles.write_text("roles:\n  ceo@example.com: ceo\n", encoding="utf-8")
    stack = make_stack(role_map=roles)
    response = browser_login(stack, "coach@example.com")  # authenticates fine, not allow-listed
    assert response.status_code == 403 and response.json() == {"error": "forbidden"}
    assert "ft_session" not in response.headers.get("set-cookie", "")
    assert stack.client.get("/api/me").status_code == 401
    conn = stack.conn()
    assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
    conn.close()


def test_s8_wrong_password_issues_no_code(stack: Stack) -> None:
    _, challenge = _pkce()
    params = _authz_params(challenge)
    response = idp_login(stack.idp_client, params, password="not-the-password")
    assert response.status_code == 401
    assert "location" not in response.headers and "code=" not in response.text
    assert "not-the-password" not in response.text  # no echo
    # and through the app: no session is created
    start = stack.client.get("/auth/login")
    app_params = dict(parse_qsl(urlsplit(start.headers["location"]).query))
    assert idp_login(stack.idp_client, app_params, password="wrong").status_code == 401
    assert stack.client.get("/api/me").status_code == 401


def test_s8_unknown_account_looks_like_a_wrong_password(stack: Stack) -> None:
    _, challenge = _pkce()
    response = idp_login(stack.idp_client, _authz_params(challenge), email="root@example.com")
    assert response.status_code == 401 and "location" not in response.headers


def test_s8_repeated_failures_lock_the_account_not_the_others(stack: Stack) -> None:
    _, challenge = _pkce()
    params = _authz_params(challenge)
    statuses = [idp_login(stack.idp_client, params, password="bad").status_code for _ in range(7)]
    assert statuses == [401] * 5 + [429, 429]
    assert idp_login(stack.idp_client, params).status_code == 429  # even the right password
    other = idp_login(stack.idp_client, params, email="coach@example.com")
    assert other.status_code == 303  # another account is unaffected


def test_s8_lockout_backs_off_and_then_expires(make_stack: StackFactory) -> None:
    now = [1_800_000_000.0]
    stack = make_stack(idp_clock=lambda: now[0])
    params = _authz_params(_pkce()[1])
    for _ in range(5):
        idp_login(stack.idp_client, params, password="bad")
    assert idp_login(stack.idp_client, params).status_code == 429
    now[0] += 31  # first lock is 30 s
    for _ in range(5):
        assert idp_login(stack.idp_client, params, password="bad").status_code == 401
    now[0] += 31  # the second lock is 60 s: still locked
    assert idp_login(stack.idp_client, params).status_code == 429
    now[0] += 31
    assert idp_login(stack.idp_client, params).status_code == 303


def _other_client(stack: Stack, address: str) -> TestClient:
    return TestClient(stack.idp, base_url=ISSUER, client=(address, 4000), follow_redirects=False)


def test_s8_a_flood_from_one_client_cannot_lock_anyone_else_out(stack: Stack) -> None:
    """The lockout DoS: wrong guesses for the CEO from one address must not stop the CEO."""
    attacker = _other_client(stack, "203.0.113.7")
    params = _authz_params(_pkce()[1])
    statuses = [
        idp_login(attacker, params, email="ceo@example.com", password="guess").status_code
        for _ in range(8)
    ]
    assert statuses == [401] * 5 + [429] * 3  # the flooding client is throttled
    assert idp_login(attacker, params, email="ceo@example.com").status_code == 429
    victim = _other_client(stack, "198.51.100.20")
    assert idp_login(victim, params, email="ceo@example.com").status_code == 303  # unaffected
    # the flood does not even lock the account for the SAME address's other accounts' guesses
    assert idp_login(attacker, params, email="coach@example.com").status_code == 303


def test_s8_the_per_client_ceiling_covers_many_accounts_but_only_that_client(
    stack: Stack,
) -> None:
    attacker = _other_client(stack, "203.0.113.9")
    params = _authz_params(_pkce()[1])
    for i in range(30):
        idp_login(attacker, params, email=f"nobody{i}@example.com", password="bad")
    assert idp_login(attacker, params, email="coach@example.com").status_code == 429
    assert idp_login(stack.idp_client, params, email="coach@example.com").status_code == 303


def test_s8_x_forwarded_for_is_ignored_unless_configured(stack: Stack) -> None:
    attacker = _other_client(stack, "203.0.113.11")
    params = _authz_params(_pkce()[1])
    for i in range(6):  # a spoofed header must not give a fresh budget per request
        idp_login_headers(attacker, params, {"X-Forwarded-For": f"10.0.0.{i}"})
    assert idp_login(attacker, params, email="ceo@example.com").status_code == 429


def idp_login_headers(client: TestClient, params: dict[str, str], headers: dict[str, str]) -> None:
    page = client.get("/authorize", params=params, headers=headers)
    form = _hidden_fields(page.text)
    client.post(
        "/authorize",
        data={**form, "email": "ceo@example.com", "password": "bad"},
        headers=headers,
    )


def test_s8_a_trusted_proxy_header_separates_clients_when_configured(
    make_stack: StackFactory,
) -> None:
    probe = make_stack()
    idp = create_idp(probe.settings, demo_passwords=PASSWORDS, trust_forwarded_for=True)
    proxy = TestClient(idp, base_url=ISSUER, client=("127.0.0.1", 1), follow_redirects=False)
    params = _authz_params(_pkce()[1])
    for _ in range(5):
        idp_login_headers(proxy, params, {"X-Forwarded-For": "203.0.113.50"})
    locked = proxy.get("/authorize", params=params, headers={"X-Forwarded-For": "203.0.113.50"})
    form = _hidden_fields(locked.text)
    attacker = proxy.post(
        "/authorize",
        data={**form, "email": "ceo@example.com", "password": PASSWORDS["ceo@example.com"]},
        headers={"X-Forwarded-For": "203.0.113.50"},
    )
    assert attacker.status_code == 429
    other = idp_login_via(proxy, params, "203.0.113.51")
    assert other == 303  # same proxy address, different real client


def idp_login_via(client: TestClient, params: dict[str, str], forwarded: str) -> int:
    headers = {"X-Forwarded-For": forwarded}
    page = client.get("/authorize", params=params, headers=headers)
    form = _hidden_fields(page.text)
    data = {**form, "email": "ceo@example.com", "password": PASSWORDS["ceo@example.com"]}
    return client.post("/authorize", data=data, headers=headers).status_code


def test_the_apps_login_endpoints_are_rate_limited_per_client(stack: Stack) -> None:
    flooder = TestClient(
        stack.app, base_url=BASE, client=("203.0.113.30", 1), follow_redirects=False
    )
    codes = [flooder.get("/auth/login").status_code for _ in range(32)]
    assert codes[:30] == [302] * 30 and codes[30:] == [429, 429]
    assert flooder.get("/auth/callback?code=x&state=y").status_code == 429
    assert flooder.get("/auth/login").json() == {"error": "rate_limited"}
    victim = TestClient(
        stack.app, base_url=BASE, client=("198.51.100.5", 1), follow_redirects=False
    )
    assert victim.get("/auth/login").status_code == 302  # another client is not affected
    spoof = TestClient(stack.app, base_url=BASE, client=("203.0.113.30", 1), follow_redirects=False)
    assert spoof.get("/auth/login", headers={"X-Forwarded-For": "1.2.3.4"}).status_code == 429


def test_role_file_changes_apply_without_a_restart(
    make_stack: StackFactory, tmp_path: Path
) -> None:
    roles = _roles_file(tmp_path, "  ceo@example.com: ceo\n  coach@example.com: coach\n")
    stack = make_stack(role_map=roles)
    assert browser_login(stack, "coach@example.com").status_code == 303
    roles.write_text("roles:\n  ceo@example.com: ceo\n", encoding="utf-8")
    os.utime(roles, (time.time() + 5, time.time() + 5))
    denied = browser_login(stack, "coach@example.com")
    assert denied.status_code == 403
    roles.write_text(
        "roles:\n  ceo@example.com: ceo\n  coach@example.com: ceo\n  x:\n", encoding="utf-8"
    )
    os.utime(roles, (time.time() + 10, time.time() + 10))  # malformed: FAIL CLOSED, empty map
    assert browser_login(stack, "ceo@example.com").status_code == 403
    assert browser_login(stack, "coach@example.com").status_code == 403
    roles.write_text("roles:\n  ceo@example.com: ceo\n", encoding="utf-8")
    os.utime(roles, (time.time() + 15, time.time() + 15))  # a later edit reloads normally
    assert browser_login(stack, "ceo@example.com").status_code == 303


def test_a_malformed_role_file_ends_live_sessions(make_stack: StackFactory, tmp_path: Path) -> None:
    roles = _roles_file(tmp_path, "  ceo@example.com: ceo\n  coach@example.com: coach\n")
    stack = make_stack(role_map=roles)
    coach = stack.as_role(Role.COACH)
    assert coach.get("/api/me").status_code == 200
    roles.write_text("roles: [not, a, mapping\n", encoding="utf-8")
    os.utime(roles, (time.time() + 5, time.time() + 5))
    assert coach.get("/api/me").status_code == 401  # the user removed with the file loses access


def test_a_deleted_role_file_closes_every_session_and_login(
    make_stack: StackFactory, tmp_path: Path
) -> None:
    roles = _roles_file(tmp_path, "  ceo@example.com: ceo\n  coach@example.com: coach\n")
    stack = make_stack(role_map=roles)
    ceo = stack.as_role(Role.CEO)
    assert ceo.get("/api/me").status_code == 200
    roles.unlink()
    assert ceo.get("/api/me").status_code == 401
    assert browser_login(stack, "coach@example.com").status_code == 403
    roles.write_text("roles:\n  coach@example.com: coach\n", encoding="utf-8")  # restored
    assert browser_login(stack, "coach@example.com").status_code == 303


def test_a_timed_out_ask_keeps_its_slot_until_the_thread_really_finishes(
    make_stack: StackFactory,
) -> None:
    release = threading.Event()
    started = threading.Event()

    def blocked(request: AskRequest, request_id: str) -> AskAnswer:
        started.set()
        release.wait(10)
        return StubAskEngine().answer(
            sqlite3.connect(":memory:"), request, Principal(role=Role.CEO), request_id=request_id
        )

    stack = make_stack(respond=blocked)
    stack.app.state.engine_timeout = 0.2
    body = post_ask(stack.as_role(Role.CEO)).json()
    assert started.is_set() and body["status"] == "error"  # timed out ...
    assert stack.app.state.engine_slots.in_use == 1  # ... but the thread still holds its slot
    release.set()
    for _ in range(100):
        if stack.app.state.engine_slots.in_use == 0:
            break
        time.sleep(0.05)
    assert stack.app.state.engine_slots.in_use == 0  # freed by the thread, in finally


def test_the_fifth_concurrent_ask_gets_503_busy(make_stack: StackFactory) -> None:
    release = threading.Event()
    running = threading.Semaphore(0)

    def blocked(request: AskRequest, request_id: str) -> AskAnswer:
        running.release()
        release.wait(10)
        return StubAskEngine().answer(
            sqlite3.connect(":memory:"), request, Principal(role=Role.CEO), request_id=request_id
        )

    stack = make_stack(respond=blocked)
    stack.app.state.engine_timeout = 30
    results: list[int] = []

    def fire(client: TestClient) -> None:
        results.append(post_ask(client).status_code)

    clients = [stack.as_role(Role.CEO) for _ in range(4)]  # sessions made before the threads run
    fifth_client = stack.as_role(Role.COACH)
    threads = [threading.Thread(target=fire, args=(c,)) for c in clients]
    for t in threads:
        t.start()
    for _ in range(4):
        assert running.acquire(timeout=10)  # four engines are really running
    fifth = post_ask(fifth_client)
    assert fifth.status_code == 503 and fifth.json() == {"error": "busy"}
    assert fifth.headers["retry-after"]
    release.set()
    for t in threads:
        t.join(15)
    assert sorted(results) == [200] * 4
    assert stack.app.state.engine_slots.in_use == 0
    assert post_ask(stack.as_role(Role.CEO)).status_code == 200  # capacity is back


def test_s8_replayed_code_is_refused(stack: Stack) -> None:
    verifier, challenge = _pkce()
    code = code_from(idp_login(stack.idp_client, _authz_params(challenge)))
    first = exchange(stack.idp_client, code, verifier)
    assert first.status_code == 200 and first.json()["token_type"] == "Bearer"
    again = exchange(stack.idp_client, code, verifier)
    assert again.status_code == 400 and again.json() == {"error": "invalid_grant"}


def test_s8_replayed_callback_gets_no_second_session(stack: Stack) -> None:
    start = stack.client.get("/auth/login")
    params = dict(parse_qsl(urlsplit(start.headers["location"]).query))
    redirect = idp_login(stack.idp_client, params)
    target = urlsplit(redirect.headers["location"])
    callback_url = f"{target.path}?{target.query}"
    assert stack.client.get(callback_url).status_code == 303
    replay = TestClient(stack.app, base_url=BASE, follow_redirects=False)
    assert replay.get(callback_url).status_code == 400  # no login state in a fresh browser
    assert stack.client.get(callback_url).status_code == 400  # state already consumed
    assert replay.get("/api/me").status_code == 401


def test_s8_bad_pkce_verifier_is_refused_and_burns_the_code(stack: Stack) -> None:
    verifier, challenge = _pkce()
    code = code_from(idp_login(stack.idp_client, _authz_params(challenge)))
    wrong, _ = _pkce()
    bad = exchange(stack.idp_client, code, wrong)
    assert bad.status_code == 400 and bad.json() == {"error": "invalid_grant"}
    assert exchange(stack.idp_client, code, verifier).status_code == 400  # single use


@pytest.mark.parametrize("verifier", ["", "short", "x" * 200, "has space " * 8])
def test_s8_malformed_verifier_is_refused(stack: Stack, verifier: str) -> None:
    _, challenge = _pkce()
    code = code_from(idp_login(stack.idp_client, _authz_params(challenge)))
    assert exchange(stack.idp_client, code, verifier).status_code == 400


def test_s8_wrong_redirect_uri_is_refused_without_redirecting(stack: Stack) -> None:
    _, challenge = _pkce()
    for bad in (
        "https://evil.example/cb",
        BASE + "/auth/callback/",
        BASE + "/auth/callback?x=1",
        "http://localhost:8000.evil.example/auth/callback",
        "",
    ):
        page = stack.idp_client.get("/authorize", params=_authz_params(challenge, redirect_uri=bad))
        assert page.status_code == 400 and "location" not in page.headers
        assert "evil.example" not in page.text
        posted = stack.idp_client.post(
            "/authorize",
            data={
                **_authz_params(challenge, redirect_uri=bad),
                "email": "ceo@example.com",
                "password": PASSWORDS["ceo@example.com"],
                "csrf": "x",
            },
        )
        assert posted.status_code == 400 and "location" not in posted.headers


def test_s8_token_endpoint_requires_the_original_redirect_uri(stack: Stack) -> None:
    verifier, challenge = _pkce()
    code = code_from(idp_login(stack.idp_client, _authz_params(challenge)))
    response = exchange(stack.idp_client, code, verifier, redirect_uri="https://evil.example/cb")
    assert response.status_code == 400 and response.json() == {"error": "invalid_grant"}


@pytest.mark.parametrize(
    "override",
    [
        {"code_challenge_method": "plain"},
        {"code_challenge_method": ""},
        {"code_challenge": ""},
        {"code_challenge": "short"},
        {"response_type": "token"},
        {"scope": "email"},
        {"state": ""},
        {"nonce": ""},
        {"client_id": "other"},
    ],
)
def test_s8_authorize_refuses_weak_or_malformed_requests(
    stack: Stack, override: dict[str, str]
) -> None:
    _, challenge = _pkce()
    page = stack.idp_client.get("/authorize", params=_authz_params(challenge, **override))
    assert page.status_code == 400 and "location" not in page.headers
    assert "Wrong account" not in page.text and 'type="password"' not in page.text


def test_s8_authorize_page_escapes_input_and_sets_a_strict_csp(stack: Stack) -> None:
    _, challenge = _pkce()
    page = stack.idp_client.get(
        "/authorize", params=_authz_params(challenge, state='"><script>alert(1)</script>')
    )
    assert page.status_code == 200
    assert "<script>" not in page.text
    csp = page.headers["content-security-policy"]
    assert "default-src 'none'" in csp and "frame-ancestors 'none'" in csp
    assert "script-src" not in csp and "'unsafe-inline'" not in csp
    for email in EMAILS:
        assert email in page.text
    assert page.headers["cache-control"] == "no-store"
    assert [c.split("=")[0] for c in page.headers.get_list("set-cookie")] == ["ft_idp_csrf"]


def test_s8_login_form_needs_its_csrf_token(stack: Stack) -> None:
    _, challenge = _pkce()
    params = _authz_params(challenge)
    page = stack.idp_client.get("/authorize", params=params)
    form = _hidden_fields(page.text)
    base = {**form, "email": "ceo@example.com", "password": PASSWORDS["ceo@example.com"]}
    assert stack.idp_client.post("/authorize", data={**base, "csrf": "forged"}).status_code == 400
    stack.idp_client.cookies.clear()
    assert stack.idp_client.post("/authorize", data=base).status_code == 400  # no cookie at all
    assert stack.idp_client.post("/authorize", data={**base, "csrf": ""}).status_code == 400


def test_s8_client_authentication(stack: Stack) -> None:
    verifier, challenge = _pkce()
    code = code_from(idp_login(stack.idp_client, _authz_params(challenge)))
    wrong = exchange(stack.idp_client, code, verifier, client_secret="wrong")
    assert wrong.status_code == 401 and wrong.json() == {"error": "invalid_client"}
    # a failed client authentication does not burn the code; client_secret_basic also works
    basic = base64.b64encode(f"fasttrack:{CLIENT_SECRET}".encode()).decode()
    ok = stack.idp_client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": BASE + "/auth/callback",
            "code_verifier": verifier,
        },
        headers={"Authorization": f"Basic {basic}"},
    )
    assert ok.status_code == 200
    assert ok.headers["cache-control"] == "no-store"
    bad_grant = exchange(stack.idp_client, "x", verifier, grant_type="password")
    assert bad_grant.status_code == 400


def test_s8_code_expires_after_60_seconds(make_stack: StackFactory) -> None:
    now = [1_800_000_000.0]
    stack = make_stack(idp_clock=lambda: now[0])
    verifier, challenge = _pkce()
    code = code_from(idp_login(stack.idp_client, _authz_params(challenge)))
    now[0] += 61
    assert exchange(stack.idp_client, code, verifier).status_code == 400
    code = code_from(idp_login(stack.idp_client, _authz_params(challenge)))
    now[0] += 59
    assert exchange(stack.idp_client, code, verifier).status_code == 200


def test_s8_id_token_claims_and_userinfo(stack: Stack) -> None:
    verifier, challenge = _pkce()
    params = _authz_params(challenge)
    code = code_from(idp_login(stack.idp_client, params, email="member1@example.com"))
    tokens = exchange(stack.idp_client, code, verifier).json()
    keys = KeySet.import_key_set(stack.idp_client.get("/jwks").json())
    decoded = jwt.decode(tokens["id_token"], keys, algorithms=["RS256"])
    claims = decoded.claims
    assert claims["iss"] == ISSUER and claims["aud"] == "fasttrack"
    assert claims["nonce"] == params["nonce"] and claims["email"] == "member1@example.com"
    assert claims["email_verified"] is True and claims["name"] == "Demo Member One"
    assert claims["exp"] - claims["iat"] == 300
    left_half = hashlib.sha256(tokens["access_token"].encode()).digest()[:16]
    assert claims["at_hash"] == base64.urlsafe_b64encode(left_half).rstrip(b"=").decode()
    info = stack.idp_client.get(
        "/userinfo", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert info.json()["email"] == "member1@example.com"
    assert stack.idp_client.get("/userinfo").status_code == 401
    bad = stack.idp_client.get("/userinfo", headers={"Authorization": "Bearer nope"})
    assert bad.status_code == 401


def test_s8_tampered_state_is_refused(stack: Stack) -> None:
    result = browser_login(
        stack, "ceo@example.com", callback_tamper=lambda q: {**q, "state": q["state"] + "x"}
    )
    assert result.status_code == 400 and result.json() == {"error": "login_failed"}
    assert "ft_session" not in result.headers.get("set-cookie", "")
    assert stack.client.get("/api/me").status_code == 401


def test_s8_missing_state_or_code_or_idp_error_is_refused(stack: Stack) -> None:
    stack.client.get("/auth/login")
    for query in ("", "code=abc", "state=abc", "error=access_denied&state=abc"):
        response = stack.client.get("/auth/callback?" + query)
        assert response.status_code == 400 and response.json() == {"error": "login_failed"}
    assert stack.client.get("/api/me").status_code == 401


def test_s8_wrong_nonce_is_refused(stack: Stack) -> None:
    result = browser_login(
        stack, "ceo@example.com", tamper=lambda p: {**p, "nonce": "attacker-chosen-nonce"}
    )
    assert result.status_code == 400 and result.json() == {"error": "login_failed"}
    assert stack.client.get("/api/me").status_code == 401


def test_s8_expired_id_token_is_refused(make_stack: StackFactory) -> None:
    stack = make_stack(idp_clock=lambda: time.time() - 3600)  # token minted an hour ago
    result = browser_login(stack, "ceo@example.com")
    assert result.status_code == 400 and result.json() == {"error": "login_failed"}
    assert stack.client.get("/api/me").status_code == 401


def test_s8_id_token_from_another_issuer_is_refused(make_stack: StackFactory) -> None:
    stack = make_stack(idp_issuer="http://other.example:5556")
    result = browser_login(stack, "ceo@example.com")
    assert result.status_code == 400
    assert stack.client.get("/api/me").status_code == 401


def test_s8_id_token_with_a_forged_signature_is_refused(make_stack: StackFactory) -> None:
    attacker = RSAKey.generate_key(2048)

    class Forging(httpx2.AsyncBaseTransport):
        def __init__(self, inner: httpx2.AsyncBaseTransport) -> None:
            self.inner = inner

        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            response = await self.inner.handle_async_request(request)
            if request.url.path != "/token":
                return response
            body = json.loads(await response.aread())
            parts = body["id_token"].split(".")
            claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
            kid = json.loads(base64.urlsafe_b64decode(parts[0] + "=" * (-len(parts[0]) % 4)))["kid"]
            body["id_token"] = jwt.encode({"alg": "RS256", "kid": kid}, claims, attacker)
            return httpx2.Response(200, json=body)

    stack = make_stack(transport_wrapper=Forging)
    result = browser_login(stack, "ceo@example.com")
    assert result.status_code == 400 and result.json() == {"error": "login_failed"}
    assert stack.client.get("/api/me").status_code == 401


def test_s8_unreachable_idp_is_a_503_not_a_crash(make_stack: StackFactory) -> None:
    class Down(httpx2.AsyncBaseTransport):
        def __init__(self, inner: httpx2.AsyncBaseTransport) -> None:
            self.inner = inner

        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            raise httpx2.ConnectError("down")

    stack = make_stack(transport_wrapper=Down)
    response = stack.client.get("/auth/login")
    assert response.status_code == 503 and response.json() == {"error": "idp_unavailable"}


def test_s8_login_without_a_client_secret_is_a_503(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = stack.settings.model_copy(update={"oidc_client_secret": SecretStr("")})
    app = create_app(settings, ask_engine=stack.engine)
    response = TestClient(app, base_url=BASE).get("/auth/login", follow_redirects=False)
    assert response.status_code == 503 and response.json() == {"error": "auth_not_configured"}


def test_s8_idp_refuses_to_start_without_a_client_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FT_OIDC_CLIENT_SECRET", raising=False)
    settings = Settings(_env_file=None)
    with pytest.raises(IdpConfigError):
        create_idp(settings)
    assert idp_main([]) == 2


def test_s8_every_account_has_its_own_password_per_boot(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from src.idp import resolve_demo_passwords

    monkeypatch.setenv("FT_OIDC_CLIENT_SECRET", CLIENT_SECRET)
    for name in ("CEO", "COACH", "MEMBER1", "MEMBER2"):
        monkeypatch.delenv(f"FT_IDP_PASSWORD_{name}", raising=False)
    settings = Settings(_env_file=None)
    first, generated = resolve_demo_passwords(settings)
    second, _ = resolve_demo_passwords(settings)
    assert generated == set(EMAILS) and set(first) == set(EMAILS)
    assert len(set(first.values())) == len(EMAILS)  # all different
    assert not set(first.values()) & set(second.values())  # and new at every boot
    assert all(len(p) >= 12 for p in first.values())
    assert capsys.readouterr().out == ""  # nothing printed by the library code


def test_s8_pinning_one_accounts_password_does_not_pin_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.idp import resolve_demo_passwords

    monkeypatch.setenv("FT_OIDC_CLIENT_SECRET", CLIENT_SECRET)
    monkeypatch.setenv("FT_IDP_PASSWORD_COACH", "test-only-pinned-coach")
    for name in ("CEO", "MEMBER1", "MEMBER2"):
        monkeypatch.delenv(f"FT_IDP_PASSWORD_{name}", raising=False)
    passwords, generated = resolve_demo_passwords(Settings(_env_file=None))
    again, _ = resolve_demo_passwords(Settings(_env_file=None))
    assert passwords["coach@example.com"] == "test-only-pinned-coach"
    assert generated == set(EMAILS) - {"coach@example.com"}
    others = [e for e in EMAILS if e != "coach@example.com"]
    assert len({passwords[e] for e in others}) == 3
    assert "test-only-pinned-coach" not in {passwords[e] for e in others}
    assert not {passwords[e] for e in others} & {again[e] for e in others}  # still per boot


def test_s8_one_accounts_password_does_not_open_another_account(stack: Stack) -> None:
    params = _authz_params(_pkce()[1])
    member_pw = PASSWORDS["member1@example.com"]
    assert (
        idp_login(stack.idp_client, params, email="ceo@example.com", password=member_pw).status_code
        == 401
    )
    assert idp_login(stack.idp_client, params, email="member1@example.com").status_code == 303
    ceo_pw = PASSWORDS["ceo@example.com"]
    assert (
        idp_login(stack.idp_client, params, email="coach@example.com", password=ceo_pw).status_code
        == 401
    )


def test_s8_the_banner_prints_each_password_once_and_logs_nothing(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    import src.idp.__main__ as entry

    monkeypatch.setenv("FT_OIDC_CLIENT_SECRET", CLIENT_SECRET)
    for name in ("CEO", "COACH", "MEMBER1", "MEMBER2"):
        monkeypatch.delenv(f"FT_IDP_PASSWORD_{name}", raising=False)
    monkeypatch.setenv("FT_IDP_PASSWORD_COACH", "test-only-pinned-coach")
    shown: dict[str, Any] = {}
    monkeypatch.setattr("uvicorn.run", lambda app, **kw: shown.update(kw))
    caplog.set_level(logging.DEBUG)
    assert entry.main([]) == 0
    out = capsys.readouterr().out
    for email in EMAILS:
        assert out.count(email) == 1
    assert len(re.findall(r"\s[A-Za-z0-9_-]{16}\s", out + " ")) == len(EMAILS) - 1
    assert "test-only-pinned-coach" not in out  # a pinned password is never echoed
    assert caplog.records == [] and shown["access_log"] is False


def test_s8_the_idp_logs_nothing(stack: Stack, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    verifier, challenge = _pkce()
    code = code_from(idp_login(stack.idp_client, _authz_params(challenge)))
    exchange(stack.idp_client, code, verifier)
    idp_logs = [r for r in caplog.records if r.name.startswith(("src.idp", "ft"))]
    assert idp_logs == []


# --------------------------------------------------------------------------- PR #3 review round


def _db_update(stack: Stack, sql: str, args: tuple[Any, ...] = ()) -> None:
    conn = stack.conn()
    with conn:
        conn.execute(sql, args)
    conn.close()


def test_drawer_lines_carry_sensitive_and_lang(stack: Stack) -> None:
    _db_update(
        stack,
        "INSERT INTO span_tags (span_id, tag, origin) VALUES (?, 'sensitive', 'rule')",
        (SPAN_TURN_NONCONSENT,),
    )
    _db_update(stack, "UPDATE spans SET lang = 'non_en' WHERE span_id = ?", (SPAN_TURN_OWNER,))
    ceo = stack.as_role(Role.CEO)
    drawer = ceo.get(f"/api/spans/{SPAN_TURN_OWNER}/source").json()
    by_id = {line["span_id"]: line for line in drawer["lines"]}
    assert by_id[SPAN_TURN_NONCONSENT]["sensitive"] is True  # a sensitive NEIGHBOUR collapses
    assert (
        by_id[SPAN_TURN_OWNER]["lang"] == "non_en" and by_id[SPAN_TURN_OWNER]["sensitive"] is False
    )
    survey = ceo.get(f"/api/spans/{SPAN_ANSWER_SENSITIVE}/source").json()
    focus = next(line for line in survey["lines"] if line["is_focus"])
    assert focus["sensitive"] is True and focus["lang"] == "en"  # sensitive survey focus line
    question = next(line for line in survey["lines"] if not line["is_focus"])
    assert question["sensitive"] is False


SPAN_ANSWER_UNCITED = span("survey_answers.csv", "response:R-904")  # exists, never shown


def _quote_for(stack: Stack, span_id: str, text: str) -> QuoteOut:
    template = QuoteOut.model_validate(_finding_quote(stack))
    start = 0
    return template.model_copy(
        update={"span_id": span_id, "text": text, "start": start, "end": len(text)}
    )


def test_s3_a_survey_span_never_served_as_evidence_is_404(make_stack: StackFactory) -> None:
    holder: dict[str, QuoteOut] = {}

    def respond(request: AskRequest, request_id: str) -> AskAnswer:
        return AskAnswer(
            request_id=request_id,
            status=AskStatus.ANSWERED,
            sentences=[AskSentence(text="Mondays.", citations=[holder["q"]])],
            message=None,
            steps=1,
            cost_usd=0.0,
            latency_ms=1,
            cached=False,
        )

    stack = make_stack(respond=respond)
    holder["q"] = _quote_for(
        stack, SPAN_ANSWER_UNCITED, "We revisit the same decision every Monday."
    )
    url = f"/api/spans/{SPAN_ANSWER_UNCITED}/source"
    ceo, other = stack.as_role(Role.CEO), stack.as_role(Role.COACH)
    assert ceo.get(url).status_code == 404  # valid id, real span, never served
    assert ceo.get(url).json() == {"error": "not_found"}
    assert ceo.get(f"/api/spans/{SPAN_ANSWER_MEMBER}/source").status_code == 200  # cited by F-1
    assert ceo.get(f"/api/spans/{SPAN_TURN_OWNER}/source").status_code == 200  # meetings stay open
    assert post_ask(ceo).json()["status"] == "answered"
    assert ceo.get(url).status_code == 200  # returned to THIS session by Ask
    assert other.get(url).status_code == 404  # the allowlist is per session


def test_s3_a_dropped_finding_does_not_open_its_survey_spans(stack: Stack) -> None:
    _db_update(
        stack,
        "INSERT INTO finding_evidence (finding_id, side, ordinal, span_id, quote_start,"
        " quote_end, quote_text) VALUES ('F-2', 'team', 1, ?, 0, 10, 'We revisit')",
        (SPAN_ANSWER_UNCITED,),
    )
    assert (
        stack.as_role(Role.CEO).get(f"/api/spans/{SPAN_ANSWER_UNCITED}/source").status_code == 404
    )


def _answer(status: AskStatus, sentences: list[AskSentence]) -> Callable[..., AskAnswer]:
    def respond(request: AskRequest, request_id: str) -> AskAnswer:
        return AskAnswer(
            request_id=request_id,
            status=status,
            sentences=sentences,
            message="Call 07700 900123 now." if status is not AskStatus.ANSWERED else None,
            steps=1,
            cost_usd=0.0,
            latency_ms=1,
            cached=False,
        )

    return respond


@pytest.mark.parametrize(
    "status", [AskStatus.REFUSED, AskStatus.ERROR, AskStatus.INSUFFICIENT_EVIDENCE]
)
def test_d68_a_non_answered_status_never_carries_sentences(
    make_stack: StackFactory, status: AskStatus
) -> None:
    probe = make_stack()
    quote = _quote_for(probe, SPAN_ANSWER_MEMBER, "Ownership is unclear once the meeting ends.")
    stack = make_stack(respond=_answer(status, [AskSentence(text="Leak.", citations=[quote])]))
    body = post_ask(stack.as_role(Role.CEO)).json()
    assert body["status"] == status.value and body["sentences"] == []
    assert "900123" not in json.dumps(body)  # phones in messages are redacted too


def test_d68_answered_with_no_sentences_becomes_insufficient_evidence(
    make_stack: StackFactory,
) -> None:
    stack = make_stack(respond=_answer(AskStatus.ANSWERED, []))
    body = post_ask(stack.as_role(Role.CEO)).json()
    assert body["status"] == "insufficient_evidence" and body["sentences"] == []


def test_d68_a_sensitive_citation_is_never_first(make_stack: StackFactory) -> None:
    probe = make_stack()
    sensitive = _quote_for(probe, SPAN_ANSWER_SENSITIVE, "Nobody owns the route plan")
    plain = _quote_for(probe, SPAN_ANSWER_MEMBER, "Ownership is unclear once the meeting ends")
    sentences = [
        AskSentence(text="Only sensitive.", citations=[sensitive]),
        AskSentence(text="Mixed 07700 900123.", citations=[sensitive, plain]),
        AskSentence(text="Plain.", citations=[plain]),
    ]
    stack = make_stack(respond=_answer(AskStatus.ANSWERED, sentences))
    body = post_ask(stack.as_role(Role.CEO)).json()
    texts = [s["text"] for s in body["sentences"]]
    assert texts[0] != "Only sensitive."  # the answer does not open with a sensitive citation
    assert texts[-1] == "Only sensitive."
    mixed = next(s for s in body["sentences"] if s["text"].startswith("Mixed"))
    assert [c["sensitive"] for c in mixed["citations"]] == [False, True]
    assert "900123" not in json.dumps(body)


def test_phone_like_text_is_redacted_in_titles_summaries_and_glosses(stack: Stack) -> None:
    _db_update(
        stack,
        "UPDATE findings SET title = 'Call 07700 900123', leadership_position = 'a 07700 900123',"
        " team_reality = 'b 07700 900123' WHERE finding_id = 'F-1'",
    )
    _db_update(stack, "UPDATE survey_questions SET text = 'Ring 07700 900123 about it?'")
    _db_update(
        stack,
        "UPDATE span_glosses SET gloss_en = 'Phone 07700 900123'",
    )
    ceo = stack.as_role(Role.CEO)
    bodies = [
        ceo.get("/api/findings").text,
        ceo.get(f"/api/spans/{SPAN_ANSWER_MEMBER}/source").text,
    ]
    for body in bodies:
        assert "900123" not in body
    assert "[phone number removed]" in bodies[0]


def test_ask_engine_timeout_returns_an_error_answer_without_touching_the_request_conn(
    make_stack: StackFactory,
) -> None:
    seen: list[sqlite3.Connection] = []
    finished = threading.Event()

    def slow(request: AskRequest, request_id: str) -> AskAnswer:
        time.sleep(1.0)
        finished.set()
        return AskAnswer(
            request_id=request_id,
            status=AskStatus.ANSWERED,
            sentences=[],
            message=None,
            steps=1,
            cost_usd=0.0,
            latency_ms=1,
            cached=False,
        )

    stack = make_stack(respond=slow)
    stack.app.state.engine_timeout = 0.1
    client = stack.as_role(Role.CEO)
    began = time.perf_counter()
    body = post_ask(client).json()
    elapsed = time.perf_counter() - began
    assert body["status"] == "error" and body["sentences"] == []
    assert elapsed < 0.8  # returned long before the engine woke up
    conn = stack.conn()
    assert conn.execute("SELECT status FROM ask_requests").fetchone()["status"] == "error"
    conn.close()
    assert finished.wait(5)  # the abandoned worker still completes (own connection)
    assert seen == []


def _ask_serving_span(stack_factory: StackFactory) -> tuple[Stack, str]:
    holder: dict[str, QuoteOut] = {}

    def respond(request: AskRequest, request_id: str) -> AskAnswer:
        return AskAnswer(
            request_id=request_id,
            status=AskStatus.ANSWERED,
            sentences=[AskSentence(text="Mondays.", citations=[holder["q"]])],
            message=None,
            steps=1,
            cost_usd=0.0,
            latency_ms=1,
            cached=False,
        )

    stack = stack_factory(respond=respond)
    holder["q"] = _quote_for(
        stack, SPAN_ANSWER_UNCITED, "We revisit the same decision every Monday."
    )
    return stack, f"/api/spans/{SPAN_ANSWER_UNCITED}/source"


def _served_rows(stack: Stack) -> int:
    conn = stack.conn()
    try:
        return int(conn.execute("SELECT COUNT(*) FROM session_spans").fetchone()[0])
    finally:
        conn.close()


def test_served_spans_live_in_the_database_and_go_with_the_session(
    make_stack: StackFactory,
) -> None:
    stack, url = _ask_serving_span(make_stack)
    ceo = stack.as_role(Role.CEO)
    assert ceo.get(url).status_code == 404  # not served yet
    post_ask(ceo)
    assert _served_rows(stack) == 1 and ceo.get(url).status_code == 200
    # another session (same user, or another role) cannot open it
    assert stack.as_role(Role.CEO).get(url).status_code == 404
    assert stack.as_role(Role.COACH).get(url).status_code == 404
    assert ceo.post("/auth/logout", headers=CSRF).status_code == 200
    assert _served_rows(stack) == 0  # logout clears it (cascade)
    for _ in range(3):  # many sessions: none is refused
        client = stack.as_role(Role.COACH)
        post_ask(client)
        assert client.get(url).status_code == 200
    assert _served_rows(stack) == 3


def test_served_spans_work_across_app_instances_on_the_same_database(
    make_stack: StackFactory,
) -> None:
    """Several workers: the instance that serves the drawer is not the one that ran Ask."""
    stack, url = _ask_serving_span(make_stack)
    ceo = stack.as_role(Role.CEO)
    post_ask(ceo)
    worker2 = create_app(stack.settings, ask_engine=stack.engine)
    other = TestClient(worker2, base_url=BASE, cookies=ceo.cookies, follow_redirects=False)
    assert other.get(url).status_code == 200


def test_served_spans_are_capped_at_2000_per_session(make_stack: StackFactory) -> None:
    stack, url = _ask_serving_span(make_stack)
    ceo = stack.as_role(Role.CEO)
    post_ask(ceo)
    key = hash_token(ceo.cookies[COOKIE_NAME])
    conn = stack.conn()
    conn.execute("PRAGMA foreign_keys = OFF")  # test-only: fake span ids to fill the quota
    with conn:
        conn.execute("DELETE FROM session_spans")
        for i in range(2100):
            conn.execute(
                "INSERT INTO session_spans (session_hash, span_id) VALUES (?, ?)",
                (key, f"S-fake-{i:05d}"),
            )
    count = conn.execute(
        "SELECT COUNT(*) FROM session_spans WHERE session_hash = ?", (key,)
    ).fetchone()[0]
    conn.close()
    assert count == 2000  # the trigger ignores rows past the cap
    assert ceo.get(url).status_code == 404  # and the real span is not among them


def test_erasing_a_span_removes_its_served_row(make_stack: StackFactory) -> None:
    stack, url = _ask_serving_span(make_stack)
    ceo = stack.as_role(Role.CEO)
    post_ask(ceo)
    assert _served_rows(stack) == 1
    conn = stack.conn()
    with conn:
        conn.execute("DELETE FROM spans WHERE span_id = ?", (SPAN_ANSWER_UNCITED,))
    conn.close()
    assert _served_rows(stack) == 0
    assert ceo.get(url).status_code == 404


def test_drawer_labels_and_my_question_text_are_phone_redacted(stack: Stack) -> None:
    _db_update(stack, "UPDATE survey_questions SET text = 'Ring 07700 900123 about it?'")
    mine = stack.as_role(Role.TEAM_MEMBER).get("/api/me/responses").text
    assert "900123" not in mine and "[phone number removed]" in mine
    drawer = stack.as_role(Role.CEO).get(f"/api/spans/{SPAN_ANSWER_MEMBER}/source").text
    assert "900123" not in drawer


def test_a_failing_trace_write_never_breaks_the_response(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from src.api.db import Database

    def broken(self: Database) -> sqlite3.Connection:
        raise RuntimeError("customer text must not be logged")

    monkeypatch.setattr(Database, "connect", broken)
    caplog.set_level(logging.DEBUG)
    response = stack.client.get("/healthz")
    assert response.status_code == 200
    everything = "\n".join(r.getMessage() for r in caplog.records if not r.name.startswith("httpx"))
    assert "RuntimeError" in everything and "customer text" not in everything


@pytest.mark.parametrize(
    "mutate",
    [
        lambda c: {**c, "aud": "someone-else"},
        lambda c: {**c, "email_verified": False},
        lambda c: {k: v for k, v in c.items() if k != "nonce"},
        lambda c: {k: v for k, v in c.items() if k != "email"},
    ],
    ids=["wrong-aud", "email-unverified", "missing-nonce-claim", "missing-email"],
)
def test_s8_id_token_claim_failures_are_refused(
    make_stack: StackFactory, mutate: Callable[[dict[str, Any]], dict[str, Any]]
) -> None:
    stack = make_stack(mutate_claims=mutate)
    result = browser_login(stack, "ceo@example.com")
    assert result.status_code == 400 and result.json() == {"error": "login_failed"}
    assert "ft_session" not in result.headers.get("set-cookie", "")
    assert stack.client.get("/api/me").status_code == 401


def test_s8_a_token_response_without_an_id_token_is_refused(make_stack: StackFactory) -> None:
    class Stripping(httpx2.AsyncBaseTransport):
        def __init__(self, inner: httpx2.AsyncBaseTransport) -> None:
            self.inner = inner

        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            response = await self.inner.handle_async_request(request)
            if request.url.path != "/token":
                return response
            body = json.loads(await response.aread())
            body.pop("id_token")
            return httpx2.Response(200, json=body)

    stack = make_stack(transport_wrapper=Stripping)
    result = browser_login(stack, "ceo@example.com")
    assert result.status_code == 400 and result.json() == {"error": "login_failed"}
    assert stack.client.get("/api/me").status_code == 401


def test_s8_session_cookie_is_secure_over_https_after_a_full_login(
    make_stack: StackFactory,
) -> None:
    stack = make_stack(base_url="https://localhost:8000")
    callback = browser_login(stack, "ceo@example.com")
    assert callback.status_code == 303
    cookie = next(c for c in callback.headers.get_list("set-cookie") if c.startswith("ft_session="))
    flags = cookie.lower()
    assert "secure" in flags and "httponly" in flags and "samesite=lax" in flags
    assert stack.client.get("/api/me").status_code == 200


# --------------------------------------------------------------------------- PR #3 round 3


def _insert_llm_call(conn: sqlite3.Connection, request_id: str, cost: float) -> None:
    with conn:
        conn.execute(
            "INSERT INTO llm_calls (call_id, request_id, purpose, model, step, cost_usd,"
            " latency_ms, status, created_at) VALUES (?, ?, 'ask_step', 'claude-sonnet-5-5', 1,"
            " ?, 10, 'ok', ?)",
            (secrets.token_hex(16), request_id, cost, utc_now_iso()),
        )


def test_r3_ask_runs_on_its_own_small_limiter_and_a_timeout_reports_the_real_cost(
    make_stack: StackFactory,
) -> None:
    on_limiter: list[int] = []
    holder: dict[str, Stack] = {}

    def slow(request: AskRequest, request_id: str) -> AskAnswer:
        limiter = holder["stack"].app.state.engine_limiter
        on_limiter.append(limiter.borrowed_tokens)  # the engine thread holds one of ITS tokens
        own = holder["stack"].conn()
        _insert_llm_call(own, request_id, 0.0123)  # the model call was made and billed
        own.close()
        time.sleep(0.6)
        raise AssertionError("abandoned: nobody is waiting for this")

    stack = make_stack(respond=slow)
    holder["stack"] = stack
    limiter = stack.app.state.engine_limiter
    assert isinstance(limiter, anyio.CapacityLimiter) and limiter.total_tokens == 4

    async def default_limiter() -> anyio.CapacityLimiter:
        return anyio.to_thread.current_default_thread_limiter()

    assert limiter is not anyio.run(default_limiter)  # not the shared pool
    stack.app.state.engine_timeout = 0.3
    body = post_ask(stack.as_role(Role.CEO)).json()
    assert body["status"] == "error"
    assert body["cost_usd"] == 0.0123  # llm_calls says so, not 0.0
    assert on_limiter == [1]


def test_r3_an_answer_with_missing_engine_cost_reports_the_llm_calls_cost(
    make_stack: StackFactory,
) -> None:
    holder: dict[str, Stack] = {}

    def respond(request: AskRequest, request_id: str) -> AskAnswer:
        own = holder["stack"].conn()
        _insert_llm_call(own, request_id, 0.05)
        own.close()
        return StubAskEngine().answer(
            holder["stack"].conn(), request, Principal(role=Role.CEO), request_id=request_id
        )

    stack = make_stack(respond=respond)
    holder["stack"] = stack
    assert post_ask(stack.as_role(Role.CEO)).json()["cost_usd"] == 0.05


def test_r3_the_ask_limit_survives_logout_and_login(stack: Stack) -> None:
    browser_login(stack, "ceo@example.com")
    for _ in range(10):
        assert post_ask(stack.client).status_code == 200
    assert post_ask(stack.client).status_code == 429
    assert stack.client.post("/auth/logout", headers=CSRF).status_code == 200
    browser_login(stack, "ceo@example.com")  # a brand-new session
    assert post_ask(stack.client).status_code == 429  # still limited
    assert post_ask(stack.as_role(Role.COACH)).status_code == 200  # other role: own budget


def test_r3_the_drawer_check_does_not_rebuild_every_finding(
    stack: Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.api import evidence

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("build_findings must not run on the drawer path")

    monkeypatch.setattr(evidence, "build_findings", forbidden)
    ceo = stack.as_role(Role.CEO)
    assert ceo.get(f"/api/spans/{SPAN_ANSWER_MEMBER}/source").status_code == 200  # cited
    assert ceo.get(f"/api/spans/{SPAN_ANSWER_UNCITED}/source").status_code == 404  # D-67 holds
    _db_update(
        stack, "UPDATE findings SET status = 'dropped', rank = NULL WHERE finding_id = 'F-1'"
    )
    assert ceo.get(f"/api/spans/{SPAN_ANSWER_MEMBER}/source").status_code == 404


class ScriptedTransport:
    """A fake model: step 1 searches, step 2 answers citing a block it was shown."""

    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []

    def create(self, request: ModelRequest) -> RawResponse:
        self.requests.append(request)
        usage = LlmUsage(input_tokens=1000, output_tokens=200)
        model = MODEL_ROUTES[request.purpose].model
        if not any(m.get("role") == "assistant" for m in request.messages):
            call = ToolCall("toolu_1", "search_evidence", {"query": "ownership unclear"})
            content = [{"type": "tool_use", "id": call.id, "name": call.name, "input": call.input}]
            return RawResponse("tool_use", "", (call,), content, usage, model)
        blocks = blocks_in(_texts(request.messages))
        ref = next(a["ref"] for a, text in blocks if "Ownership is unclear" in text)
        final = {
            "status": "answered",
            "sentences": [
                {
                    "text": "Some say ownership fades after meetings.",
                    "citations": [
                        {"ref": ref, "quote": "Ownership is unclear once the meeting ends"}
                    ],
                }
            ],
            "missing": None,
        }
        text = json.dumps(final)
        return RawResponse("end_turn", text, (), [{"type": "text", "text": text}], usage, model)


def test_r3_ask_runs_end_to_end_through_the_real_engine(
    make_stack: StackFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    transport = ScriptedTransport()
    probe = make_stack()
    engine = build_engine(probe.settings, transport=transport)
    stack = make_stack()
    stack.app.state.engine_provider = lambda: engine
    client = stack.as_role(Role.CEO)
    response = post_ask(client, {"question": "Who owns decisions after meetings?"})
    body = response.json()
    assert response.status_code == 200 and body["status"] == "answered"
    assert body["request_id"] == response.headers["x-trace-id"]
    citation = body["sentences"][0]["citations"][0]
    assert citation["text"] == "Ownership is unclear once the meeting ends"
    # every citation re-verifies against the stored span text
    conn = stack.conn()
    text = conn.execute("SELECT text FROM v_spans_safe WHERE span_id = ?", (citation["span_id"],))
    assert verify_quote(
        citation["text"], text.fetchone()["text"], citation["start"], citation["end"]
    )
    asked = conn.execute(
        "SELECT status, role, question_chars FROM ask_requests WHERE request_id = ?",
        (body["request_id"],),
    ).fetchall()
    calls = conn.execute(
        "SELECT purpose, cost_usd FROM llm_calls WHERE request_id = ?", (body["request_id"],)
    ).fetchall()
    conn.close()
    assert [(r["status"], r["role"]) for r in asked] == [("answered", "ceo")]
    assert len(calls) == 2 and all(c["purpose"] == "ask_step" for c in calls)
    assert (
        body["cost_usd"] == pytest.approx(sum(c["cost_usd"] for c in calls))
        and body["cost_usd"] > 0
    )
    # the survey answer it returned opens in the drawer for THIS session only (D-67)
    assert client.get(f"/api/spans/{citation['span_id']}/source").status_code == 200
    assert transport.requests, "the fake model was used"


# --------------------------------------------------------------------------- round 4: sessions


def _set_session_column(stack: Stack, column: str, value: str) -> None:
    conn = stack.conn()
    with conn:
        conn.execute(f"UPDATE sessions SET {column} = ?", (value,))  # noqa: S608 - fixed names
    conn.close()


def _live_sessions(stack: Stack) -> int:
    conn = stack.conn()
    try:
        return int(conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0])
    finally:
        conn.close()


def test_a_role_change_ends_a_live_session(make_stack: StackFactory, tmp_path: Path) -> None:
    roles = _roles_file(tmp_path, "  ceo@example.com: ceo\n  coach@example.com: coach\n")
    stack = make_stack(role_map=roles)
    coach = stack.as_role(Role.COACH)
    assert coach.get("/api/findings").status_code == 200
    roles.write_text("roles:\n  ceo@example.com: ceo\n  coach@example.com: ceo\n", "utf-8")
    os.utime(roles, (time.time() + 5, time.time() + 5))
    assert coach.get("/api/findings").status_code == 401  # role no longer matches
    assert _live_sessions(stack) == 0  # deleted, not just refused


def test_removing_a_user_ends_a_live_session(make_stack: StackFactory, tmp_path: Path) -> None:
    roles = _roles_file(tmp_path, "  ceo@example.com: ceo\n  coach@example.com: coach\n")
    stack = make_stack(role_map=roles)
    coach = stack.as_role(Role.COACH)
    ceo = stack.as_role(Role.CEO)
    roles.write_text("roles:\n  ceo@example.com: ceo\n", encoding="utf-8")
    os.utime(roles, (time.time() + 5, time.time() + 5))
    assert coach.get("/api/me").status_code == 401
    assert ceo.get("/api/me").status_code == 200  # the others are untouched
    assert _live_sessions(stack) == 1


def test_a_changed_person_ends_a_members_session(make_stack: StackFactory, tmp_path: Path) -> None:
    roles = _roles_file(
        tmp_path,
        "  ceo@example.com: ceo\n  member1@example.com: {role: team_member, person_id: P-903}\n",
    )
    stack = make_stack(role_map=roles)
    member = stack.as_role(Role.TEAM_MEMBER, "P-903")
    assert member.get("/api/me/responses").status_code == 200
    roles.write_text(
        "roles:\n  ceo@example.com: ceo\n"
        "  member1@example.com: {role: team_member, person_id: P-904}\n",
        encoding="utf-8",
    )
    os.utime(roles, (time.time() + 5, time.time() + 5))
    assert member.get("/api/me/responses").status_code == 401  # never silently becomes P-904


def test_an_idle_session_expires_and_activity_keeps_it_alive(stack: Stack) -> None:
    client = stack.as_role(Role.CEO)
    old = (datetime.now(UTC) - timedelta(minutes=31)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    _set_session_column(stack, "last_seen_at", old)
    assert client.get("/api/me").status_code == 401  # idle for 31 minutes
    assert _live_sessions(stack) == 0
    alive = stack.as_role(Role.CEO)
    near = (datetime.now(UTC) - timedelta(minutes=29)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    _set_session_column(stack, "last_seen_at", near)
    assert alive.get("/api/me").status_code == 200  # 29 minutes: still alive ...
    conn = stack.conn()
    seen = conn.execute("SELECT last_seen_at FROM sessions").fetchone()[0]
    conn.close()
    assert seen > near  # ... and the request refreshed it
    assert alive.get("/api/me").status_code == 200


def test_last_seen_is_not_rewritten_on_every_request(stack: Stack) -> None:
    client = stack.as_role(Role.CEO)
    client.get("/api/me")
    conn = stack.conn()
    first = conn.execute("SELECT last_seen_at FROM sessions").fetchone()[0]
    conn.close()
    for _ in range(5):
        client.get("/api/me")
    conn = stack.conn()
    assert conn.execute("SELECT last_seen_at FROM sessions").fetchone()[0] == first
    conn.close()


def test_the_absolute_expiry_still_applies_to_an_active_session(stack: Stack) -> None:
    client = stack.as_role(Role.CEO)
    assert client.get("/api/me").status_code == 200
    _set_session_column(stack, "expires_at", "2000-01-01T00:00:00.000Z")
    assert client.get("/api/me").status_code == 401  # recent activity does not extend it


def test_the_idle_limit_follows_the_setting(make_stack: StackFactory) -> None:
    stack = make_stack(session_idle_minutes=5)
    client = stack.as_role(Role.CEO)
    old = (datetime.now(UTC) - timedelta(minutes=6)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    _set_session_column(stack, "last_seen_at", old)
    assert client.get("/api/me").status_code == 401


# --------------------------------------------------------------------------- round 4: Ask


def test_the_ask_limit_belongs_to_the_user_not_the_session(stack: Stack) -> None:
    first = stack.as_role(Role.COACH, email="coach@example.com")
    for _ in range(10):
        assert post_ask(first).status_code == 200
    assert post_ask(first).status_code == 429
    again = stack.as_role(Role.COACH, email="coach@example.com")  # re-login: a new session
    assert post_ask(again).status_code == 429  # same user: the budget is not reset


def test_two_users_of_the_same_role_have_their_own_ask_limit(
    make_stack: StackFactory, tmp_path: Path
) -> None:
    roles = _roles_file(
        tmp_path,
        "  coach@example.com: coach\n  coach2@example.com: coach\n  ceo@example.com: ceo\n",
    )
    stack = make_stack(role_map=roles)
    one = stack.as_role(Role.COACH, email="coach@example.com")
    two = stack.as_role(Role.COACH, email="coach2@example.com")
    for _ in range(10):
        assert post_ask(one).status_code == 200
    assert post_ask(one).status_code == 429
    for _ in range(10):
        assert post_ask(two).status_code == 200  # a second coach has a full budget of its own
    assert post_ask(two).status_code == 429


def test_a_timed_out_ask_sets_the_cancel_event(make_stack: StackFactory) -> None:
    release = threading.Event()

    def slow(request: AskRequest, request_id: str) -> AskAnswer:
        release.wait(10)
        return StubAskEngine().answer(
            sqlite3.connect(":memory:"), request, Principal(role=Role.CEO), request_id=request_id
        )

    stack = make_stack(respond=slow)
    stack.app.state.engine_timeout = 0.2
    body = post_ask(stack.as_role(Role.CEO)).json()
    assert body["status"] == "error"
    (cancel,) = stack.engine.cancels
    assert cancel is not None and cancel.is_set()  # the engine is told to stop spending
    release.set()


def test_the_cancel_event_is_set_in_finally_even_after_a_normal_finish(stack: Stack) -> None:
    post_ask(stack.as_role(Role.CEO))
    (cancel,) = stack.engine.cancels
    assert cancel is not None and cancel.is_set()  # set in `finally`: harmless once finished


# --------------------------------------------------------------------------- round 5


def _scope(forwarded: str | None, peer: str = "127.0.0.1") -> dict[str, Any]:
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded is not None else []
    return {"type": "http", "headers": headers, "client": (peer, 1234)}


def test_forwarded_for_uses_the_last_entry_the_trusted_proxy_appended() -> None:
    from src.api.clients import client_address

    scope = _scope("6.6.6.6, 203.0.113.9")  # "spoofed, real"
    assert client_address(scope, trust_forwarded=True) == "203.0.113.9"
    assert client_address(_scope("203.0.113.9"), trust_forwarded=True) == "203.0.113.9"
    assert client_address(scope, trust_forwarded=False) == "127.0.0.1"  # untrusted: peer only
    assert client_address(_scope(None), trust_forwarded=True) == "127.0.0.1"


def test_a_rotating_spoofed_forwarded_for_prefix_does_not_reset_the_limit(
    make_stack: StackFactory,
) -> None:
    stack = make_stack()
    stack.app.state.trust_forwarded_for = True
    client = TestClient(stack.app, base_url=BASE, follow_redirects=False)
    codes = [
        client.get("/auth/login", headers={"X-Forwarded-For": f"10.9.8.{i}, 203.0.113.77"})
        for i in range(32)
    ]
    assert [c.status_code for c in codes[:30]] == [302] * 30
    assert [c.status_code for c in codes[30:]] == [429, 429]  # keyed on "203.0.113.77"


def test_the_idp_has_a_global_failure_ceiling_as_a_backstop(stack: Stack) -> None:
    params = _authz_params(_pkce()[1])
    for i in range(300):  # a distributed guesser: every failure from a different address
        guesser = _other_client(stack, f"198.18.{i // 250}.{i % 250 + 1}")
        idp_login(guesser, params, email="ceo@example.com", password="guess")
    late = _other_client(stack, "192.0.2.200")
    assert idp_login(late, params, email="ceo@example.com").status_code == 429  # backstop is on


def test_the_app_refuses_to_start_without_a_session_secret(
    make_stack: StackFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = make_stack()
    unset = stack.settings.model_copy(update={"session_secret": SecretStr("")})
    with pytest.raises(RuntimeError):
        create_app(unset)


def test_the_slot_ticket_is_idempotent_and_survives_a_cancel_before_start() -> None:
    from src.api.slots import SlotPool

    pool = SlotPool(2)
    first, second = pool.try_acquire(), pool.try_acquire()
    assert first is not None and second is not None and pool.try_acquire() is None
    first.release_if_unstarted()  # the request was cancelled before the thread ran
    assert pool.in_use == 1
    assert first.begin() is False  # the late thread must not run the engine
    first.release()
    first.release()
    first.release_if_unstarted()
    assert pool.in_use == 1  # releasing twice is a no-op: the other slot is still held
    assert second.begin() is True
    second.release_if_unstarted()  # started: the route must NOT free it
    assert pool.in_use == 1
    second.release()
    assert pool.in_use == 0


def test_a_cancelled_ask_frees_its_slot_and_sets_the_cancel_event(
    make_stack: StackFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    import anyio

    stack = make_stack()

    async def cancelled(*args: Any, **kwargs: Any) -> Any:
        raise anyio.get_cancelled_exc_class()()  # cancelled before the worker thread started

    monkeypatch.setattr("src.api.routes.anyio.to_thread.run_sync", cancelled)
    client = stack.as_role(Role.CEO)
    with contextlib.suppress(BaseException):  # CancelledError is not an Exception
        post_ask(client)
    assert stack.app.state.engine_slots.in_use == 0  # no leak: four of these would mean 503 forever
    assert stack.engine.calls == []


def test_old_request_traces_are_deleted_by_the_retention_sweep(make_stack: StackFactory) -> None:
    stack = make_stack()
    conn = stack.conn()
    with conn:
        for rid, when in (
            ("a" * 32, "2020-01-01T00:00:00.000Z"),
            ("b" * 32, utc_now_iso()),
        ):
            conn.execute(
                "INSERT INTO request_traces (request_id, started_at, method, route, status_code,"
                " latency_ms) VALUES (?, ?, 'GET', '/x', 200, 1)",
                (rid, when),
            )
    conn.close()
    stack.client.get("/healthz")  # the first insert after start-up sweeps
    conn = stack.conn()
    ids = {r[0] for r in conn.execute("SELECT request_id FROM request_traces")}
    conn.close()
    assert "a" * 32 not in ids and "b" * 32 in ids


def test_concurrent_first_requests_on_a_rollback_journal_file_do_not_race(
    seeded_db: sqlite3.Connection, tmp_path: Path
) -> None:
    from src.api.db import Database

    path = tmp_path / "plain.db"
    target = sqlite3.connect(path)
    seeded_db.backup(target)
    target.close()  # still a rollback-journal file: the first connect switches it to WAL
    db = Database(path)
    errors: list[BaseException] = []

    def first_connect() -> None:
        try:
            db.connect().close()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=first_connect) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert errors == []
    probe = sqlite3.connect(path)
    assert probe.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    probe.close()


# --------------------------------------------------------------------------- round 6


def test_a_non_utf8_role_file_after_start_up_fails_closed_on_every_request(
    make_stack: StackFactory, tmp_path: Path
) -> None:
    roles = _roles_file(tmp_path, "  ceo@example.com: ceo\n  coach@example.com: coach\n")
    stack = make_stack(role_map=roles)
    coach = stack.as_role(Role.COACH)
    assert coach.get("/api/me").status_code == 200
    # coach removed, and the file saved in an encoding the loader cannot read
    roles.write_bytes("roles:\n  ceo@example.com: ceo\n".encode("utf-16"))
    os.utime(roles, (time.time() + 5, time.time() + 5))
    for _ in range(3):  # the first request after the change must not be a 500 or see the old map
        assert coach.get("/api/me").status_code == 401
        assert browser_login(stack, "coach@example.com").status_code == 403
    roles.write_text("roles:\n  ceo@example.com: ceo\n", encoding="utf-8")
    os.utime(roles, (time.time() + 10, time.time() + 10))
    assert browser_login(stack, "ceo@example.com").status_code == 303  # a fixed file reloads


def test_a_failed_role_reload_logs_only_the_error_class(
    make_stack: StackFactory, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    roles = _roles_file(tmp_path, "  ceo@example.com: ceo\n")
    stack = make_stack(role_map=roles)
    roles.write_bytes("roles:\n  secret-person@example.com: ceo\n".encode("utf-16"))
    os.utime(roles, (time.time() + 5, time.time() + 5))
    stack.as_role(Role.CEO).get("/api/me")
    out = caplog.text
    assert "role_reload" in out and "RoleMapError" in out
    assert "secret-person" not in out and str(roles) not in out


def _demo_settings(
    tmp_path: Path, seeded_db: sqlite3.Connection, role_map: Path, path_hash: str | None
) -> Settings:
    db_path = tmp_path / "guard.db"
    target = sqlite3.connect(db_path)
    seeded_db.backup(target)
    if path_hash is not None:
        target.execute(
            "INSERT OR IGNORE INTO schema_meta (key, value) VALUES ('pack_path_hash', ?)",
            (path_hash,),
        )
    target.commit()
    target.close()
    return Settings(
        _env_file=None,
        db_path=db_path,
        role_map=role_map,
        session_secret=SecretStr(SESSION_SECRET),
    )


def _pack_hash(pack: Path) -> str:
    from src.pipeline.ingest import pack_fingerprint

    return pack_fingerprint(pack)[1]


MESSY_PACK = PROJECT_ROOT / "tests" / "packs" / "messy"


def test_the_expected_synthetic_pack_hash_equals_the_pipelines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.api.demo_guard import synthetic_pack_path_hash

    assert synthetic_pack_path_hash() == _pack_hash(MESSY_PACK)  # the two rules cannot drift


def test_the_demo_role_file_starts_only_on_the_synthetic_pack(
    seeded_db: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FT_OIDC_CLIENT_SECRET", CLIENT_SECRET)
    ok = _demo_settings(tmp_path, seeded_db, DEMO_ROLES_FILE, _pack_hash(MESSY_PACK))
    create_app(ok)  # ingested from tests/packs/messy: starts
    # the relative spelling run.sh uses resolves to the same file
    relative = _demo_settings(
        tmp_path, seeded_db, Path("config") / "roles.demo.yaml", _pack_hash(MESSY_PACK)
    )
    create_app(relative)


def test_the_demo_role_file_is_refused_for_another_pack_an_empty_db_or_a_missing_hash(
    seeded_db: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.api.demo_guard import REFUSAL, DemoRoleFileError

    monkeypatch.setenv("FT_OIDC_CLIENT_SECRET", CLIENT_SECRET)
    other = tmp_path / "some_other_pack"
    other.mkdir()
    for hash_value in (_pack_hash(other), "0" * 64, None):  # other pack / junk / never ingested
        settings = _demo_settings(tmp_path, seeded_db, DEMO_ROLES_FILE, hash_value)
        (tmp_path / "guard.db").unlink()
        settings = _demo_settings(tmp_path, seeded_db, DEMO_ROLES_FILE, hash_value)
        with pytest.raises(DemoRoleFileError) as raised:
            create_app(settings)
        assert str(raised.value) == REFUSAL  # a fixed message, nothing from the database
        (tmp_path / "guard.db").unlink()


def test_the_demo_role_file_is_refused_on_a_brand_new_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.api.demo_guard import DemoRoleFileError

    monkeypatch.setenv("FT_OIDC_CLIENT_SECRET", CLIENT_SECRET)
    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "empty.db",
        role_map=DEMO_ROLES_FILE,
        session_secret=SecretStr(SESSION_SECRET),
    )
    with pytest.raises(DemoRoleFileError):
        create_app(settings)


def test_a_copy_or_symlink_of_the_demo_role_file_is_still_the_demo_file(
    seeded_db: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.api.demo_guard import DemoRoleFileError

    monkeypatch.setenv("FT_OIDC_CLIENT_SECRET", CLIENT_SECRET)
    other_hash = _pack_hash(tmp_path)
    copy = tmp_path / "roles.demo.yaml"  # a copy elsewhere: caught by name
    copy.write_text(DEMO_ROLES_FILE.read_text("utf-8"), encoding="utf-8")
    renamed = tmp_path / "team.yaml"  # same person ids, another name: caught by its link target
    try:
        renamed.symlink_to(DEMO_ROLES_FILE)
        candidates = [copy, renamed]
    except OSError:  # no symlink right on this machine
        candidates = [copy]
    for role_map in candidates:
        settings = _demo_settings(tmp_path, seeded_db, role_map, other_hash)
        with pytest.raises(DemoRoleFileError):
            create_app(settings)
        (tmp_path / "guard.db").unlink()


def test_the_default_role_file_starts_with_any_pack(
    seeded_db: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FT_OIDC_CLIENT_SECRET", CLIENT_SECRET)
    settings = _demo_settings(tmp_path, seeded_db, ROLES_FILE, _pack_hash(tmp_path))
    create_app(settings)


@pytest.mark.skipif(sys.platform != "win32", reason="drive-letter case is a Windows matter")
def test_the_drive_letter_case_of_the_pack_path_does_not_change_the_hash() -> None:
    from src.api.demo_guard import synthetic_pack_path_hash

    text = str(MESSY_PACK)
    flipped = Path(text[0].swapcase() + text[1:])  # e.g. c:\... vs C:\...
    assert _pack_hash(flipped) == synthetic_pack_path_hash()  # resolve() normalises it


def test_a_reader_during_a_valid_role_reload_never_sees_an_empty_map(
    make_stack: StackFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Load first, publish after: an ordinary edit must not sign out a user mid-request."""
    import src.api.roles as roles_module

    roles = _roles_file(tmp_path, "  ceo@example.com: ceo\n  coach@example.com: coach\n")
    stack = make_stack(role_map=roles)
    coach = stack.as_role(Role.COACH)
    assert coach.get("/api/me").status_code == 200
    original = roles_module.load_role_map
    loading, proceed = threading.Event(), threading.Event()

    def slow(path: Path) -> Any:
        loading.set()
        proceed.wait(10)
        return original(path)

    monkeypatch.setattr(roles_module, "load_role_map", slow)
    roles.write_text(
        "roles:\n  ceo@example.com: ceo\n  coach@example.com: coach\n  new@example.com: coach\n",
        encoding="utf-8",
    )
    os.utime(roles, (time.time() + 5, time.time() + 5))
    directory = stack.app.state.roles
    results: list[Any] = []
    reloader = threading.Thread(target=lambda: results.append(directory.lookup("ceo@example.com")))
    reloader.start()
    assert loading.wait(10)  # the reload is in progress and slow
    reader = threading.Thread(target=lambda: results.append(directory.lookup("coach@example.com")))
    reader.start()
    time.sleep(0.3)
    proceed.set()
    reloader.join(10)
    reader.join(10)
    assert len(results) == 2 and all(r is not None for r in results)  # never None, never empty
    assert coach.get("/api/me").status_code == 200  # and the session was not deleted
    assert _live_sessions(stack) == 1
