"""Telemetry summaries shared by the run panel (`/api/runs/latest`) and the alert check."""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

# Ask requests the engine never ran are not latency samples.
_NOT_ANSWERED = ("rate_limited",)


def nearest_rank(values: Sequence[int], q: float) -> int | None:
    """The nearest-rank percentile (q in 0..100) of `values`, or None when there are none."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(q / 100 * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


@dataclass(frozen=True)
class AskSummary:
    requests: int  # engine-handled requests (rate-limited excluded)
    errors: int
    p50_ms: int | None
    p95_ms: int | None

    @property
    def error_rate(self) -> float | None:
        return self.errors / self.requests if self.requests else None


def ask_summary(conn: sqlite3.Connection, since_iso: str | None = None) -> AskSummary:
    """Ask volume, errors and latency percentiles, optionally since an ISO-8601 UTC time."""
    sql = "SELECT status, latency_ms FROM ask_requests WHERE status NOT IN (?)"
    params: list[str] = list(_NOT_ANSWERED)
    if since_iso is not None:
        sql += " AND asked_at >= ?"
        params.append(since_iso)
    rows = conn.execute(sql, params).fetchall()
    latencies = [int(r[1]) for r in rows]
    return AskSummary(
        requests=len(rows),
        errors=sum(1 for r in rows if r[0] == "error"),
        p50_ms=nearest_rank(latencies, 50),
        p95_ms=nearest_rank(latencies, 95),
    )


def request_error_rate(conn: sqlite3.Connection, since_iso: str) -> float | None:
    """Share of HTTP requests since `since_iso` that ended in a server error (5xx), or None."""
    total, errors = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(status_code >= 500), 0) FROM request_traces"
        " WHERE started_at >= ?",
        (since_iso,),
    ).fetchone()
    return errors / total if total else None
