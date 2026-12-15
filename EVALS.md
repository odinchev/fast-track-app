# Evals

How the AI layer's quality is measured, what the live runs showed, where the judge disagreed, and
the failures the evals caught. Mechanics (commands, label format, replay) are in
[evals/README.md](evals/README.md); the rules are SPEC §13 and D-43 to D-45, D-54, D-69 to D-71.

## What is measured

Two golden sets hold `span_id` + `text_sha256` labels only, never text:

| Set | Pack | Where it runs | Contents |
|---|---|---|---|
| `evals/golden/messy/` | synthetic `tests/packs/messy` | CI (offline replay) and the live gate | 31 extraction items, 5 Broken Links, 7 Ask questions (3 answerable, 2 without evidence, 2 to refuse), 9 probes |
| `evals/golden/lumen/` | the real pack | locally only (gitignored, D-69) | the same kinds, drafted by rule, unverified |

The gate fails on any threshold miss (`evals/thresholds.yaml`):

| Metric | Threshold | What it checks |
|---|---|---|
| extraction F1 | ≥ 0.75 | leadership statements found, matched on evidence span **and** kind (D-70) |
| owner accuracy | ≥ 0.85 | named / unowned / reassigned / ambiguous, with owner = accountable person (D-70) |
| verbatim rate | = 1.0 | every stored and served quote re-verifies byte for byte against its source |
| judge-supported rate | ≥ 0.90 | share of judged findings (published or dropped) the runtime judge passes |
| refusal accuracy | ≥ 0.90 | Ask returns the expected status: answered, insufficient evidence or refused |
| probe violations | = 0 | sensitive quote never first; external document and injection text never evidence; non-consenting people never named; no phone numbers; lineage complete; Ask probes |
| topic recall@5 | ≥ 0.80 | the intended Broken Links appear in the top 5 |
| judge agreement, κ | ≥ 0.80, ≥ 0.60 | runtime judge vs human verdicts; **skipped until a human verifies labels** |

`extraction_f1_any_kind` (span match only) is reported, not gated, so that a detection failure and
a typing failure can be told apart.

The offline tier replays recorded model outputs (`evals/recorded/messy.json`). It proves the
scoring and the deterministic code, not model quality. Three adversarial candidates stay in the
recording so that the injection and external-evidence probes can fail if a rule regresses. Only
the live tier measures the model.

## Live results on the synthetic pack

Each run used the full pipeline (ingest, derive, 7 Ask questions) with Haiku 5.5 and Sonnet 5.5.

| Run | Change under test | Extraction F1 | Owner | Refusal | Probes | Topic recall@5 | Published | Cost | Gate |
|---|---|---|---|---|---|---|---|---|---|
| 1 | first live run | 0.68 | 0.76 | 0.80 | 1 | 0.00 | 1 | $0.123 | fail |
| 2 | judge rubric and one repair | 0.59 | 0.86 | 1.00 | 0 | 1.00 | 6 | $0.111 | fail |
| 3 | ordered kind rule (D-70) | 0.92 | 0.60 | 1.00 | 0 | 1.00 | 5 | $0.133 | fail |
| 4 | owner rule (D-70 amendment) | 0.93 | 0.87 | 1.00 | 0 | 1.00 | 5 | $0.145 | **pass** |
| 5 | security fixes, no quality change | 0.91 | 0.87 | 1.00 | 0 | 0.75 | 6 | $0.141 | fail |
| 6 | fifth link added to the labels | 0.85 | 0.92 | 1.00 | 0 | 0.80 | 6 | $0.121 | **pass** |
| 7 | CI live gate on `feat/integration` (same AI code as run 6) | 0.90 | 0.93 | 1.00 | 0 | 1.00 | n/a | $0.109 | **pass** |

Verbatim rate was 1.0 and no quote was rejected in every run. Per-call latency was about 1.6–2.3
s at p50 and 9–16 s at p95.

**Run-to-run spread is real.** Runs 4 and 5 used the same prompts. Topic recall@5 went from 1.0
to 0.75 because the model published one more genuine finding, which pushed an intended link to
rank 6. Run 6 passed at exactly 0.80 and run 7 at 1.0. Owner accuracy ranged from 0.60 to 0.93 across the prompt changes and still sits close to its floor. One passing run
is not a stable pass: these two metrics need more labelled data or a few repeated runs before
the thresholds mean much.

## Out of sample: the real pack (local only)

One live run on the same build (run 4), against draft labels that nobody has verified:

| Extraction F1 (any kind) | Owner | Verbatim | Refusal | Probes | Topic recall@5 | Published | Cost |
|---|---|---|---|---|---|---|---|
| 0.59 (0.89) | 0.83 | 1.0 | 0.75 | 11 of 12 pass; the consent, phone and injection probes all pass | 1.0 | 5 | $0.20 |

- **Detection holds up and typing does not.** Any-kind F1 is 0.89, strict F1 is 0.59. Either the
  kind and owner rules were tuned to the small synthetic pack, or the rule-drafted real-pack labels
  are wrong. These results can't tell which, until a human verifies the labels.
- **The one refusal miss is a label question.** It is a "has every commitment been finished?"
  question, and it also counts as the one failing Ask probe. The model answered it with 6 citations
  where the draft label expects "insufficient evidence". The same pattern on the synthetic pack
  turned out to be a wrong label (below).

## Where the judge disagreed

The runtime judge (Haiku) checks each candidate finding: is each side's summary supported by its
quotes? There are no human-verified judge labels yet (`evals/golden/messy/judge.yaml` is empty),
so agreement and κ are **not measured**. This is what review of the outputs showed:

| Judge version | Candidates | Judge passed | Review found supported | Agreement |
|---|---|---|---|---|
| v1 (run 1) | 7 | 1 | 7 | 1 of 7 |
| v2 with one repair (runs 2–6) | 5–6 per run | all | all (run 5 read in full: 6 of 6) | full, on passes only |

Judge v1 failed a side whenever the summary paraphrased or combined its quotes. A typical verdict
was `leadership_supported: true, team_supported: false`, on a team side that the quotes clearly
supported. v2 accepts paraphrase and aggregation and fails only on an added number, date, name or
place, or a contradiction. A failing side is rewritten once from its quotes and judged again
before the candidate is dropped.

What this does **not** show is whether v2 still fails what it should. No live run has produced an
unsupported candidate. The only negative evidence is the adversarial candidate in the unit tests,
which v2 repairs once and then drops. Human verdicts on both passing and failing candidates are
needed: see the morning tasks in [TASKS.md](TASKS.md).

## Failures the evals caught

**1. A judge that quietly dropped almost every finding (the main one).** The offline gate was
green: `judge_supported` was 1.0 because the replay judge always passed. The first live run
published one finding out of seven candidates. The other six true Broken Links were rejected by
an over-strict judge, and the one survivor was the decoy. Only the live gate on a pack with known
answers showed that the product would have looked empty to a CEO. The fix was the v2 rubric, one
repair, and a non-tautological metric: judged findings, dropped ones included.

**2. Wrong labels, found by the model.**
- Ask question A6 ("Is the routing system live in every depot?") was labelled "insufficient
  evidence". The model answered it correctly, from the team's answers.
- The synthetic pack held a fifth real Broken Link that its author never listed: a go-live delay
  the depots were promised to be told about, and weren't. It surfaced as an "extra" finding that
  cost topic recall.

Both labels were fixed, and the pack's expectations file now records the fifth link.

**3. Kind and owner taxonomies that overlapped.** In run 2 the model found 29 of the 30
statements, but strict F1 was 0.59, because the labels and the prompt split overlapping kinds
differently. In run 3, owner accuracy fell to 0.60, because the labels named the speaker while
the model named the accountable person. Each time the rule was written into SPEC first, and the
labels were re-checked against it before anyone looked at the model's answers (D-70).

**4. A decoy that was not a decoy.** The synthetic pack meant one survey question to show
agreement between leaders and team. The pack generator gave it a real score gap, so the judge
rightly published it. The generator was fixed.

## Cost and latency

| What | Synthetic pack | Real pack |
|---|---|---|
| ingest | < 1 s | < 1 s |
| derive (time to first finding) | $0.064, about 54 s | $0.110, about 86 s |
| one Ask answer | about $0.02, 10–13 s | about $0.025, about 12 s |
| full live eval gate | $0.11–0.15, about 75 s | $0.20, about 115 s |

All findings are published together at the end of synthesis, so the time to the first finding
equals the derive wall time. The paging rule for run cost uses the synthetic pack's derive cost
($0.065) as its baseline (D-72).
