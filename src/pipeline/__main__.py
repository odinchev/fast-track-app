"""CLI: `python -m src.pipeline ingest <pack>` and `python -m src.pipeline erase <person_id>`.

Output is a JSON summary with counts and codes only (no customer text), plus one TraceEvent
line on stderr. Exit codes: 0 ok, 2 usage, 3 unknown person, 4 verification failed
(ingest: 1 when the run failed, e.g. a required file is missing).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from src.contracts import Settings, TraceEvent, utc_now_iso
from src.pipeline import erase, runner

EXIT_UNKNOWN_PERSON = 3
EXIT_VERIFICATION_FAILED = 4


def _db_path(arg: str | None) -> Path:
    return Path(arg) if arg else Settings().db_path


def _emit(summary: dict[str, object]) -> None:
    print(json.dumps(summary, sort_keys=True))


def _trace(event: str, outcome: str, started: float, count: int | None = None) -> None:
    line = TraceEvent(
        event=event,  # type: ignore[arg-type]
        ts=utc_now_iso(),
        outcome=outcome,
        duration_ms=int((time.monotonic() - started) * 1000),
        count=count,
    )
    print(line.to_log(), file=sys.stderr)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m src.pipeline")
    sub = parser.add_subparsers(dest="command", required=True)
    p_ingest = sub.add_parser("ingest", help="load a data pack into the database")
    p_ingest.add_argument("pack", type=Path)
    p_ingest.add_argument("--db", default=None)
    p_ingest.add_argument("--rebuild", action="store_true")
    p_erase = sub.add_parser("erase", help="erase one person and everything derived from them")
    p_erase.add_argument("person_id")
    p_erase.add_argument("--db", default=None)
    p_erase.add_argument("--yes", action="store_true")
    p_erase.add_argument("--no-rederive", action="store_true")
    return parser


def _cmd_ingest(args: argparse.Namespace) -> int:
    started = time.monotonic()
    outcome = runner.ingest(args.pack, _db_path(args.db), rebuild=args.rebuild)
    _emit(outcome.summary)
    _trace("ingest", str(outcome.summary.get("status", "error")), started)
    return outcome.exit_code


def _cmd_erase(args: argparse.Namespace) -> int:
    started = time.monotonic()
    db_path = _db_path(args.db)
    if not db_path.is_file():
        _emit({"status": "error", "error": "database_not_found"})
        return runner.EXIT_USAGE
    if not args.yes:
        print(
            "This permanently erases one person. Type 'yes' to continue: ", end="", file=sys.stderr
        )
        sys.stderr.flush()
        if sys.stdin.readline().strip().lower() != "yes":
            _emit({"status": "aborted"})
            return runner.EXIT_USAGE
    try:
        result = erase.erase_person(db_path, args.person_id)
    except erase.SchemaChangedError:
        _emit({"status": "error", "error": "database_schema_changed"})
        _trace("erasure", "schema_changed", started)
        return runner.EXIT_USAGE
    except erase.UnknownPersonError:
        _emit({"status": "error", "error": "unknown_person"})
        _trace("erasure", "unknown_person", started)
        return EXIT_UNKNOWN_PERSON
    if result.verification != "passed":
        _emit(result.as_dict())
        _trace("erasure", "verification_failed", started)
        return EXIT_VERIFICATION_FAILED
    result.rederive = "skipped_by_flag" if args.no_rederive else erase.rederive(db_path)
    _emit(result.as_dict())
    _trace("erasure", "ok", started, count=sum(result.rows_deleted.values()))
    return runner.EXIT_OK


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "ingest":
            return _cmd_ingest(args)
        return _cmd_erase(args)
    except Exception as exc:  # noqa: BLE001 - str(exc) can hold customer text: never print it
        _emit({"status": "error", "error": "internal"})
        line = TraceEvent(event="error", ts=utc_now_iso(), error_type=type(exc).__name__)
        print(line.to_log(), file=sys.stderr)
        return runner.EXIT_FAILED


if __name__ == "__main__":
    raise SystemExit(main())
