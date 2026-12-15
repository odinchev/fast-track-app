"""The paging alert check: `python -m src.ops.alerts check [--db PATH] [--rules PATH]`.

Exit 0 when no rule fires, 1 when any rule pages, 2 when the check cannot run. Prints one line
per rule with its value and threshold, never customer data.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from src.contracts import Settings, open_db
from src.ops.metrics import ask_summary, request_error_rate

ROOT = Path(__file__).resolve().parents[2]
RULES_PATH = ROOT / "ops" / "alerts.yaml"
BASELINE_PATH = ROOT / "evals" / "baseline.json"


@dataclass(frozen=True)
class Result:
    rule_id: str
    value: float | None  # None: no data in the window, so the rule cannot fire
    threshold: float

    @property
    def pages(self) -> bool:
        return self.value is not None and self.value > self.threshold


def _iso(moment: datetime) -> str:
    return f"{moment:%Y-%m-%dT%H:%M:%S}.{moment.microsecond // 1000:03d}Z"


def _quote_rejections(conn: sqlite3.Connection, since: str, _: dict[str, Any]) -> float | None:
    row = conn.execute(
        "SELECT COALESCE(SUM(count), 0) FROM quote_rejections WHERE rejected_at >= ?", (since,)
    ).fetchone()
    return float(row[0])


def _request_error_rate(conn: sqlite3.Connection, since: str, _: dict[str, Any]) -> float | None:
    return request_error_rate(conn, since)


def _ask_error_rate(conn: sqlite3.Connection, since: str, _: dict[str, Any]) -> float | None:
    return ask_summary(conn, since).error_rate


def _ask_p95_ms(conn: sqlite3.Connection, since: str, _: dict[str, Any]) -> float | None:
    p95 = ask_summary(conn, since).p95_ms
    return None if p95 is None else float(p95)


def _run_cost_ratio(conn: sqlite3.Connection, _: str, baseline: dict[str, Any]) -> float | None:
    """Latest run's cost per loaded record over the baseline's (D-86).

    Per record, so a larger company does not page just for being larger, while a runaway loop,
    retries or a price change still do. Without `run_records` in the baseline: plain cost ratio.
    """
    ops = baseline.get("ops", {})
    base_cost = float(ops.get("run_cost_usd", 0) or 0)
    base_records = int(ops.get("run_records", 0) or 0)
    row = conn.execute(
        "SELECT cost_usd, records_loaded FROM ingest_runs"
        " WHERE derive_status IN ('succeeded', 'partial')"
        " ORDER BY started_at DESC, run_id DESC LIMIT 1"
    ).fetchone()
    if row is None or base_cost <= 0:
        return None
    if base_records <= 0:
        return float(row[0]) / base_cost
    if not row[1]:
        return None
    return (float(row[0]) / int(row[1])) / (base_cost / base_records)


METRICS: dict[str, Callable[[sqlite3.Connection, str, dict[str, Any]], float | None]] = {
    "quote_rejections": _quote_rejections,
    "request_error_rate": _request_error_rate,
    "ask_error_rate": _ask_error_rate,
    "ask_p95_ms": _ask_p95_ms,
    "run_cost_ratio": _run_cost_ratio,
}


def check(
    conn: sqlite3.Connection,
    rules_doc: dict[str, Any],
    baseline: dict[str, Any],
    now: datetime | None = None,
) -> list[Result]:
    moment = now or datetime.now(UTC)
    since = _iso(moment - timedelta(minutes=int(rules_doc.get("window_minutes", 15))))
    results = []
    for rule in rules_doc["rules"]:
        metric = METRICS[rule["metric"]]  # an unknown metric is a config error: fail loudly
        results.append(
            Result(rule["id"], metric(conn, since, baseline), float(rule["page_if_above"]))
        )
    return results


def _out(line: str) -> None:
    sys.stdout.write(line + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.ops.alerts")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("check", help="evaluate the paging rules; exit 1 = page")
    run.add_argument("--db", type=Path, default=None)
    run.add_argument("--rules", type=Path, default=RULES_PATH)
    run.add_argument("--baseline", type=Path, default=BASELINE_PATH)
    args = parser.parse_args(argv)

    db_path = args.db or Settings().db_path
    if not Path(db_path).exists():
        _out(json.dumps({"status": "error", "error": "database_not_found"}))
        return 2
    rules_doc = yaml.safe_load(args.rules.read_text(encoding="utf-8"))
    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    conn = open_db(db_path)
    try:
        results = check(conn, rules_doc, baseline)
    finally:
        conn.close()
    for r in results:
        value = "no data" if r.value is None else f"{r.value:g}"
        state = "PAGE" if r.pages else "ok"
        _out(f"{state:4}  {r.rule_id}: {value} (page if > {r.threshold:g})")
    paging = [r.rule_id for r in results if r.pages]
    _out(json.dumps({"status": "page" if paging else "ok", "paging": paging}))
    return 1 if paging else 0


if __name__ == "__main__":
    sys.exit(main())
