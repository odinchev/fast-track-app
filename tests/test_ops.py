"""Observability (SPEC §19, D-49): run-panel latency, per-answer price flag, the paging check."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from src.contracts import Role, open_db, utc_now_iso
from src.ops import alerts
from src.ops.metrics import ask_summary, nearest_rank
from tests.test_security_rbac import (  # noqa: F401 - fixtures
    Stack,
    make_stack,
    post_ask,
    stack,
)

RULES = yaml.safe_load((alerts.RULES_PATH).read_text(encoding="utf-8"))
BASELINE: dict[str, Any] = {"ops": {"run_cost_usd": 0.10, "run_records": 100}}


def _ask(conn: sqlite3.Connection, n: int, status: str, latency_ms: int, at: str) -> None:
    for i in range(n):
        conn.execute(
            "INSERT INTO ask_requests (request_id, asked_at, role, question_chars, status,"
            " latency_ms) VALUES (?, ?, 'ceo', 10, ?, ?)",
            (f"{status}-{latency_ms}-{i}-{at}", at, status, latency_ms),
        )
    conn.commit()


def _requests(conn: sqlite3.Connection, n: int, status_code: int, at: str) -> None:
    for i in range(n):
        conn.execute(
            "INSERT INTO request_traces (request_id, started_at, method, route, status_code,"
            " latency_ms) VALUES (?, ?, 'GET', '/api/findings', ?, 5)",
            (f"{status_code}-{i}-{at}", at, status_code),
        )
    conn.commit()


def _run(conn: sqlite3.Connection, cost: float, records: int = 100) -> None:
    conn.execute(
        "INSERT INTO ingest_runs (run_id, pack_label, started_at, status, derive_status, cost_usd,"
        " records_loaded) VALUES ('r1', 'synthetic', ?, 'succeeded', 'succeeded', ?, ?)",
        (utc_now_iso(), cost, records),
    )
    conn.commit()


@pytest.fixture
def tele(tmp_path: Path) -> sqlite3.Connection:
    return open_db(tmp_path / "ops.db")


def _paging(conn: sqlite3.Connection) -> set[str]:
    return {r.rule_id for r in alerts.check(conn, RULES, BASELINE) if r.pages}


def test_nearest_rank_percentiles() -> None:
    assert nearest_rank([], 95) is None
    assert nearest_rank([7], 50) == 7
    values = list(range(1, 101))
    assert nearest_rank(values, 50) == 50
    assert nearest_rank(values, 95) == 95
    assert nearest_rank([300, 100, 200], 95) == 300


def test_rules_file_names_only_known_metrics() -> None:
    assert {r["metric"] for r in RULES["rules"]} <= set(alerts.METRICS)
    assert RULES["window_minutes"] == 15


def test_quiet_store_does_not_page(tele: sqlite3.Connection) -> None:
    _run(tele, 0.12)
    _ask(tele, 20, "answered", 3_000, utc_now_iso())
    assert _paging(tele) == set()


def test_each_rule_pages(tele: sqlite3.Connection) -> None:
    now = utc_now_iso()
    _run(tele, 0.25)  # 2.5x the baseline
    _ask(tele, 18, "answered", 2_000, now)
    _ask(tele, 2, "error", 25_000, now)  # 10 % errors, p95 above 20 s
    _ask(tele, 50, "rate_limited", 0, now)  # never a latency or error sample
    _requests(tele, 18, 200, now)
    _requests(tele, 2, 500, now)  # 10 % server errors across all routes
    tele.execute(
        "INSERT INTO quote_rejections (request_id, rejected_at, route, count)"
        " VALUES ('t', ?, '/api/findings', 1)",
        (now,),
    )
    tele.commit()
    assert _paging(tele) == {
        "quote_verification_failed",
        "error_rate",
        "ask_error_rate",
        "ask_latency_p95",
        "run_cost",
    }


def test_error_rate_counts_only_server_errors_in_the_window(tele: sqlite3.Connection) -> None:
    now = utc_now_iso()
    old = datetime.now(UTC) - timedelta(minutes=16)
    _requests(tele, 95, 200, now)
    _requests(tele, 40, 403, now)  # refusals are the server working, not failing
    _requests(tele, 5, 503, now)
    _requests(tele, 50, 500, f"{old:%Y-%m-%dT%H:%M:%S}.000Z")  # outside the 15 minutes
    assert "error_rate" not in _paging(tele)  # 5 of 140 is under 5 %
    _requests(tele, 3, 500, now)
    assert "error_rate" in _paging(tele)  # 8 of 143 is over 5 %


def test_run_cost_is_compared_per_loaded_record(tele: sqlite3.Connection) -> None:
    _run(tele, 0.50, records=1_000)  # 5x the baseline's cost, 10x its size: cheaper per record
    assert "run_cost" not in _paging(tele)
    tele.execute("UPDATE ingest_runs SET records_loaded = 200")  # 2.5x per record: a runaway
    tele.commit()
    assert "run_cost" in _paging(tele)
    plain = {"ops": {"run_cost_usd": 0.10}}  # a baseline without a size: plain cost ratio
    assert alerts._run_cost_ratio(tele, "", plain) == pytest.approx(5.0)


def test_old_events_fall_out_of_the_window(tele: sqlite3.Connection) -> None:
    old = datetime.now(UTC) - timedelta(minutes=16)
    stamp = f"{old:%Y-%m-%dT%H:%M:%S}.000Z"
    _ask(tele, 5, "error", 30_000, stamp)
    tele.execute(
        "INSERT INTO quote_rejections (request_id, rejected_at, route, count)"
        " VALUES ('t', ?, '/api/ask', 3)",
        (stamp,),
    )
    tele.commit()
    assert _paging(tele) == set()
    assert ask_summary(tele).errors == 5  # the run panel still counts all time


def test_cli_exit_codes_and_output_hold_no_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "cli.db"
    conn = open_db(db)
    _run(conn, 0.05)
    conn.close()
    assert alerts.main(["check", "--db", str(db)]) == 0
    conn = open_db(db)
    _ask(conn, 1, "error", 1_000, utc_now_iso())
    conn.close()
    assert alerts.main(["check", "--db", str(db)]) == 1
    out = capsys.readouterr().out
    assert json.loads(out.strip().splitlines()[-1])["paging"] == ["ask_error_rate"]
    assert alerts.main(["check", "--db", str(tmp_path / "missing.db")]) == 2


def test_run_panel_reports_ask_percentiles(stack: Stack) -> None:  # noqa: F811 - fixture
    conn = stack.conn()
    _ask(conn, 19, "answered", 1_000, utc_now_iso())
    _ask(conn, 1, "answered", 9_000, utc_now_iso())
    conn.close()
    body = stack.as_role(Role.CEO).get("/api/runs/latest").json()
    assert body["ask_answers"] >= 20
    assert body["ask_p50_ms"] == 1_000
    assert body["ask_p95_ms"] == 1_000  # nearest rank: the 19th of 20 samples
    assert body["ask_p95_ms"] <= 9_000


def test_answer_carries_trace_id_and_price_flag(stack: Stack) -> None:  # noqa: F811 - fixture
    response = post_ask(stack.as_role(Role.CEO))
    body = response.json()
    assert response.headers["x-trace-id"] == body["request_id"]
    assert body["price_known"] is True
    conn = stack.conn()
    conn.execute(
        "INSERT INTO llm_calls (call_id, request_id, purpose, model, cost_usd, price_known,"
        " latency_ms, status, created_at) VALUES ('c1', ?, 'ask_step', 'unknown-model', 0, 0,"
        " 1, 'ok', ?)",
        (body["request_id"], utc_now_iso()),
    )
    conn.commit()
    conn.close()
    from src.api.routes import _price_known

    conn = stack.conn()
    assert _price_known(conn, body["request_id"]) is False
    conn.close()
