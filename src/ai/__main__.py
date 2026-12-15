"""`python -m src.ai derive [--db P]`: run the model pipeline and print a JSON summary.

The summary is `contracts.DeriveReport` (counts, cost, timings): no customer text. Exit codes:
0 ok (a partial run is flagged in `notes`, so run.sh still serves), 2 no ingest run, 1 any other
failure (reported by exception type only: str(exc) and tracebacks can hold customer text).
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import logging
import sys
from pathlib import Path

from src.contracts import Settings, TraceEvent, open_db, utc_now_iso

from .derive import DeriveError, derive


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m src.ai")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("derive", help="extract, analyse, synthesise, judge and rank")
    run.add_argument("--db", type=Path, default=None)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    # Only TraceEvent lines may reach the log (CLAUDE.md rule 6): the HTTP libraries and the SDK
    # log request lines at INFO, so they stay at WARNING.
    for noisy in ("httpx", "httpx2", "httpcore", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    settings = Settings()
    conn = open_db(args.db or settings.db_path)
    try:
        report = derive(conn, settings)
    except DeriveError:
        print(json.dumps({"error": "no_ingest_run"}))
        return 2
    except Exception as exc:  # noqa: BLE001 - str(exc) can hold customer text: never print it
        print(
            TraceEvent(event="error", ts=utc_now_iso(), error_type=type(exc).__name__).to_log(),
            file=sys.stderr,
        )
        print("derive failed (internal error)", file=sys.stderr)
        return 1
    finally:
        conn.close()
    logging.getLogger("ft.trace").info(
        TraceEvent(
            event="derive",
            ts=utc_now_iso(),
            run_id=report.run_id,
            outcome="partial" if report.notes else "ok",
            duration_ms=report.wall_ms,
            count=report.findings_published,
            cost_usd=report.cost_usd,
        ).to_log()
    )
    print(json.dumps(dataclasses.asdict(report)))
    return 0  # a partial run is reported in `notes` and ingest_runs.derive_status, not by exit code


if __name__ == "__main__":
    raise SystemExit(main())
