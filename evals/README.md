# Evals

Quality gate for the AI layer (`src/ai`). Two tiers share one scorer.

| Tier | Command | Data | Network |
|---|---|---|---|
| offline | `uv run python -m evals.gate --offline` | synthetic pack `tests/packs/messy`, recorded outputs in `evals/recorded/messy.json` | none |
| live | `uv run python -m evals.gate --live --pack DIR [--golden DIR]` | any pack, real model | yes (costs money) |

`--live` exits 2 with a message when `src.pipeline` is not importable or the pack, golden directory
or questions file is missing. Otherwise it runs `python -m src.pipeline ingest DIR --db $FT_DB_PATH
--rebuild`, derives, asks the golden questions and scores. Tier keys in `baseline.json` are
`offline` and `live-<packname>`.

## Golden labels (D-44)

`evals/golden/<pack>/*.yaml` hold ids and hashes only. Every string is a token (no spaces), so no
sentence can be stored; `golden.assert_token_only` enforces this and `tests/test_ai.py` re-checks it.

* A span reference is `{path, locator, span_id, text_sha256}`.
  `span_id = contracts.make_span_id(path, locator)` (SPEC §4.6). `text_sha256` is the SHA-256 of the
  **redacted** span text, the same value as `spans.text_sha256`. Assumption: the real pipeline and
  the offline loader redact identically, so the hashes agree. `check_against_db` reports stale labels
  (ids only) and the gate prints their count as `golden_stale_spans`.
* Every label is `status: draft` until a human flips it to `human_verified`. Judge agreement and
  kappa are computed from `human_verified` labels only and are skipped (not failed) when there are
  none.
* `messy` labels the synthetic pack and was drafted from `tests/packs/messy.EXPECTED.md`.
* `lumen` labels the real pack. It contains ids and hashes only. It was drafted from the pack's
  structure and a rule (low-score free-text answers on the linked questions), not from reading
  answers, and nobody has verified it. Real-pack text is never copied into this repository.
* `evals/questions/<pack>.yaml` are our own invented Ask questions. They carry no client facts.

Regenerate drafts with `uv run python -m evals.draft_golden messy --pack tests/packs/messy`.

## Metrics and thresholds

`thresholds.yaml` holds the floors and the maximum allowed drop against `baseline.json` (0.05).
Metrics: extraction F1 and owner accuracy, verbatim rate of every served quote, judge-supported rate,
refusal accuracy, topic recall at 5, probe violations (must be 0), and judge agreement and kappa.
Update the baseline only on purpose: `python -m evals.gate --offline --update-baseline`.

## Offline tier

* `pack_loader.py` is a small stand-in for the pipeline, used only here (never imported from
  `src`). It fills the same schema tables so `derive` and Ask run unchanged. It is not evidence about
  the real pipeline; the live tier is.
* `replay.py` is a `Transport` that serves `recorded/messy.json`, built by `record_messy.py`.
  Recordings are synthetic. A quote may be written as `{"quote": Q}` (the ref is found in the
  prompt), `{"find": S, "quote": Q}` (located by S, emitted as Q) or `{"ref": R, ...}` (literal, to
  test rejection). Deliberately bad outputs are included (external-document evidence, a non-verbatim
  quote, a judge-fail candidate) and the gate proves they never surface.

## Deviations from the spec to be aware of

* Specificity is computed server-side from owner, due date and review rather than taken from the
  model.
* A candidate whose runtime judge call fails or is unavailable is dropped (`judge_unavailable`).
* External documents are skipped in extraction and are not searchable in Ask.
* Dropped but two-sided candidates keep verified evidence rows so the evals can judge them.
* The optional server-side refusal fallback is not used (not available on `messages.create` in the
  pinned SDK).

## Recording and gate details (review round 4)

* `evals/recorded/messy.json` is analysis and synthesis re-recorded from a real run
  (`python -m evals.record_from_run RUN_DB`, which refuses any database not built from the
  committed `tests/packs/messy`: label, file set and file hashes are checked) plus the
  hand-authored adversarial candidates from `record_messy.py`: external vendor text and an
  injection answer cited as evidence, a non-verbatim quote, and a candidate the judge must fail.
  Nothing adversarial may be published and the probes must stay at 0 violations.
* `--live` works in a temporary directory that is always removed. `--keep-db` (messy pack only)
  keeps it and prints its path. A report for any other pack must be written under `evals/out/`.
