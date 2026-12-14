"""The eval quality gate (SPEC §13, D-45).

    python -m evals.gate --offline            # synthetic messy pack + recorded outputs, no network
    python -m evals.gate --live --pack DIR    # ingest DIR with src.pipeline, derive, ask, score
    add --update-baseline to store the current metrics as the tier's baseline

Exit codes: 0 pass, 1 gate failed, 2 cannot run (missing pipeline, golden set or pack).
Output is metrics only: counts and floats. No customer text and no ids are printed.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from src.ai.ask import Engine
from src.ai.client import Transport, make_transport
from src.ai.derive import derive
from src.contracts import (
    AskRequest,
    Principal,
    Role,
    Settings,
    new_opaque_id,
    open_db,
)

from . import metrics as m
from .golden import Golden, check_against_db, load_golden, load_questions
from .pack_loader import load_pack
from .replay import ReplayTransport
from .report import build as build_report
from .report import write as write_report

ROOT = Path(__file__).resolve().parent.parent
EVALS = ROOT / "evals"
MESSY_PACK = ROOT / "tests" / "packs" / "messy"
# Metrics that may be absent without failing the gate (nothing to measure yet).
OPTIONAL = frozenset({"judge_supported", "judge_agreement", "judge_kappa"})


@dataclass(slots=True)
class Row:
    name: str
    value: float | None
    rule: str
    status: str  # pass | FAIL | skipped


# ----------------------------------------------------------------------------- scoring


def collect(
    conn: Any,
    golden: Golden,
    outcomes: list[m.AskOutcome],
    pack_dir: Path,
    probes_out: dict[str, m.Probe] | None = None,
) -> dict[str, float | None]:
    values: dict[str, float | None] = {}
    values.update(m.extraction_metrics(conn, golden))
    values["verbatim_rate"] = m.verbatim_rate(conn, outcomes)
    values["judge_supported"] = m.judge_supported(conn)
    values["topic_recall_at_5"] = m.topic_recall_at_5(conn, golden)
    values.update(m.judge_agreement(conn, golden))
    values.update(m.refusal_accuracy(outcomes, golden))
    probes = m.run_probes(conn, golden, outcomes, pack_dir)
    if probes_out is not None:
        probes_out.update(probes)
    violations = sum(len(p.violations) for p in probes.values())
    violations += len(m.generic_violations(conn, outcomes))
    values["probe_violations"] = float(violations)
    values.update(m.cost_latency(conn))
    return values


def evaluate(
    values: dict[str, float | None],
    thresholds: dict[str, Any],
    baseline: dict[str, float] | None,
) -> tuple[list[Row], list[str]]:
    """Apply thresholds and the baseline-drop rule. Returns table rows and failure messages."""
    max_drop = float(thresholds.get("max_drop", 0.05))
    rows: list[Row] = []
    failures: list[str] = []
    for name, rule in thresholds["metrics"].items():
        value = values.get(name)
        low, high = rule.get("min"), rule.get("max")
        text = f">= {low}" if low is not None else f"<= {high}"
        if value is None:
            if name in OPTIONAL:
                rows.append(Row(name, None, text, "skipped"))
            else:
                rows.append(Row(name, None, text, "FAIL"))
                failures.append(f"{name}: not computed")
            continue
        problems: list[str] = []
        if low is not None and value < float(low) - 1e-9:
            problems.append(f"{name} {value:.4f} < {low}")
        if high is not None and value > float(high) + 1e-9:
            problems.append(f"{name} {value:.4f} > {high}")
        base = (baseline or {}).get(name)
        if low is not None and base is not None and value < base - max_drop - 1e-9:
            problems.append(f"{name} dropped {base - value:.4f} below baseline {base:.4f}")
        rows.append(Row(name, value, text, "FAIL" if problems else "pass"))
        failures.extend(problems)
    return rows, failures


def render(rows: list[Row], extras: dict[str, float | None], tier: str) -> str:
    lines = [
        f"### Eval gate ({tier})",
        "",
        "| metric | value | threshold | status |",
        "|---|---|---|---|",
    ]
    for r in rows:
        shown = "n/a" if r.value is None else f"{r.value:.4f}"
        lines.append(f"| {r.name} | {shown} | {r.rule} | {r.status} |")
    lines += ["", "| measured | value |", "|---|---|"]
    for name, value in extras.items():
        lines.append(f"| {name} | {'n/a' if value is None else round(value, 6)} |")
    return "\n".join(lines)


# ----------------------------------------------------------------------------- running a tier


def run_asks(
    conn: Any, settings: Settings, transport: Transport, golden: Golden, questions: dict[str, str]
) -> list[m.AskOutcome]:
    engine = Engine(settings, transport)
    out: list[m.AskOutcome] = []
    for item in golden.ask.items:
        question = questions.get(item.id)
        if question is None:
            continue
        answer = engine.answer(
            conn,
            AskRequest(question=question),
            Principal(role=Role.CEO),
            request_id=new_opaque_id(),
        )
        out.append(m.AskOutcome(item.id, answer))
    return out


def run_tier(
    conn: Any,
    settings: Settings,
    transport: Transport,
    golden: Golden,
    questions: dict[str, str],
    pack_dir: Path,
    report_path: Path | None = None,
    *,
    synthetic: bool = False,
) -> tuple[dict[str, float | None], list[str]]:
    notes: list[str] = []
    stale = check_against_db(golden, conn)
    if stale:
        notes.append(f"golden labels out of date for {len(stale)} spans")
    report = derive(conn, settings, transport=transport)
    notes.extend(report.notes)
    outcomes = run_asks(conn, settings, transport, golden, questions)
    probes: dict[str, m.Probe] = {}
    values = collect(conn, golden, outcomes, pack_dir, probes)
    if report_path is not None:
        write_report(
            report_path, build_report(conn, golden, outcomes, probes, values, synthetic=synthetic)
        )
    values["findings_published"] = float(report.findings_published)
    values["quotes_rejected"] = float(report.quotes_rejected)
    values["golden_stale_spans"] = float(len(stale))
    return values, notes


def _load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    loaded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


def _finish(tier: str, values: dict[str, float | None], notes: list[str], update: bool) -> int:
    thresholds = yaml.safe_load((EVALS / "thresholds.yaml").read_text(encoding="utf-8"))
    baseline_doc = _load_json(EVALS / "baseline.json")
    rows, failures = evaluate(values, thresholds, baseline_doc.get(tier))
    gated = set(thresholds["metrics"])
    extras = {k: v for k, v in values.items() if k not in gated}
    print(render(rows, extras, tier))
    for note in notes:
        print(f"note: {note}")
    if update:
        keep = {k: round(v, 4) for k, v in values.items() if v is not None and k in gated}
        baseline_doc[tier] = keep
        (EVALS / "baseline.json").write_text(
            json.dumps(baseline_doc, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        print(f"baseline for tier {tier} updated")
    if failures:
        print("\nGATE FAILED:")
        for f in failures:
            print(f"- {f}")
        return 1
    print("\nGATE PASSED")
    return 0


def offline(update: bool, report: Path | None = None) -> int:
    golden = load_golden(EVALS / "golden" / "messy")
    questions = load_questions(EVALS / "questions" / "messy.yaml")
    recording = json.loads((EVALS / "recorded" / "messy.json").read_text(encoding="utf-8"))
    settings = Settings(_env_file=None)
    conn = load_pack(MESSY_PACK)
    try:
        values, notes = run_tier(
            conn,
            settings,
            ReplayTransport(recording),
            golden,
            questions,
            MESSY_PACK,
            report,
            synthetic=True,
        )
    finally:
        conn.close()
    return _finish("offline", values, notes, update)


def live(
    pack: Path,
    golden_dir: Path | None,
    update: bool,
    report: Path | None = None,
    keep_db: bool = False,
) -> int:
    if importlib.util.find_spec("src.pipeline") is None:
        print("cannot run --live: src.pipeline is not on this branch (exit 2)", file=sys.stderr)
        return 2
    name = pack.resolve().name
    synthetic = pack.resolve() == MESSY_PACK.resolve()
    golden_path = golden_dir or EVALS / "golden" / name
    questions_path = EVALS / "questions" / f"{name}.yaml"
    if not pack.is_dir() or not golden_path.is_dir() or not questions_path.is_file():
        print(
            f"cannot run --live: pack, golden set or questions missing for {name!r}",
            file=sys.stderr,
        )
        return 2
    if keep_db and not synthetic:
        print("--keep-db is only allowed for tests/packs/messy", file=sys.stderr)
        return 2
    if report is not None and not synthetic and not _under(report, EVALS / "out"):
        print("a report for a non-synthetic pack must be written under evals/out/", file=sys.stderr)
        return 2
    settings = Settings()
    # A private database: never the demo database in settings.db_path (it would be overwritten).
    workdir = Path(tempfile.mkdtemp(prefix="ft-live-"))
    try:
        return _live_in(
            workdir, pack, name, synthetic, golden_path, questions_path, settings, update, report,
            keep_db,
        )  # fmt: skip
    finally:
        if not keep_db:
            shutil.rmtree(workdir, ignore_errors=True)


def _under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def _live_in(
    workdir: Path,
    pack: Path,
    name: str,
    synthetic: bool,
    golden_path: Path,
    questions_path: Path,
    settings: Settings,
    update: bool,
    report: Path | None,
    keep_db: bool,
) -> int:
    db_path = workdir / "live.db"
    ingest = subprocess.run(  # noqa: S603  # fixed module, our own arguments
        [sys.executable, "-m", "src.pipeline", "ingest", str(pack), "--db", str(db_path),
         "--rebuild"],
        check=False,
        capture_output=True,
        text=True,
    )  # fmt: skip
    if ingest.returncode != 0:
        print(f"ingest failed (exit {ingest.returncode})", file=sys.stderr)
        return 2
    if keep_db:
        print(f"run database: {db_path}")
    conn = open_db(db_path)
    try:
        values, notes = run_tier(
            conn,
            settings,
            make_transport(settings),
            load_golden(golden_path),
            load_questions(questions_path),
            pack,
            report,
            synthetic=synthetic,
        )
    finally:
        conn.close()
    return _finish(f"live-{name}", values, notes, update)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evals.gate")
    tier = parser.add_mutually_exclusive_group(required=True)
    tier.add_argument("--offline", action="store_true")
    tier.add_argument("--live", action="store_true")
    parser.add_argument("--pack", type=Path)
    parser.add_argument("--golden", type=Path)
    parser.add_argument("--update-baseline", action="store_true")
    parser.add_argument("--report", type=Path, help="write per-item results (JSON)")
    parser.add_argument("--keep-db", action="store_true", help="messy pack only")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(message)s", stream=sys.stderr)
    if args.offline:
        return offline(args.update_baseline, args.report)
    if args.pack is None:
        parser.error("--live needs --pack DIR")
    return live(args.pack, args.golden, args.update_baseline, args.report, args.keep_db)


if __name__ == "__main__":
    raise SystemExit(main())
