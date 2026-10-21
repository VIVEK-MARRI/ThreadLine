# Stage 44 Final Report — AI Evaluation Harness (and final audit)

A reproducible harness that measures ThreadLine's AI behaviour: extraction
quality, evidence grounding, and Q&A reliability. This report also records
the final audit of the harness, the defects it found, and the fixes applied.

Nothing was committed, pushed, tagged, deployed, reset, restored, stashed, or
cleaned. No live model was run and no credential was used. Gold annotations
were not promoted to `verified`, and `evals/baseline.json` was neither
created nor modified.

## 1. Repository state

| Item | Value |
|---|---|
| Repository | `C:\vivek\ThreadLine` |
| Branch | `main` |
| HEAD | `2bcccd4073d411e0c72629d2daf4469f6d70fde6` (unchanged) |
| Pre-existing uncommitted work | Stages 35.5, 36, 37, 38 — all preserved |
| Prior artifacts | `ruff.toml`, `STAGE_35_5_FINAL_REPORT.md`, `STAGE_36_FINAL_REPORT.md`, `STAGE_37_FINAL_REPORT.md`, `STAGE_38_FINAL_REPORT.md` all present |

## 2. Audit findings and resolutions

The audit asked me to verify four claims rather than trust the artefacts.
All four were **confirmed as real defects**, and each was fixed at its cause.

### Finding 1 — headline and draft diagnostics were mixed in one report

The extraction development report had `gold_items=0, predictions=0,
matched=0` and null precision/recall/F1, while `per_type` showed F1 0.78 /
0.80 / 0.63 / 0.50. The cause: the overall counts were pooled from
**verified** transcripts only, while the per-type counts were pooled from
**every** transcript. Two different populations in one report, with no
indication that the per-type numbers were draft-label diagnostics.

**Fix.** Every report now carries two explicit blocks:

- `metrics.headline` — computed from human-verified gold only. Empty when no
  gold is verified.
- `metrics.diagnostics` — the same computations over every label loaded,
  tagged `DRAFT-LABEL DIAGNOSTIC — NOT A QUALITY METRIC`.

The report schema now *requires* both blocks, and validation rejects a
report whose headline block is populated while `headline_available` is false
(and vice versa). The Markdown renderer prints them under separate headings
with their labels. No useful diagnostic was deleted, and no score was
invented: the diagnostic numbers are still there, now honestly labelled.

For the Q&A report the split follows what each metric actually depends on:
abstention, isolation and citation validity do not depend on the labels and
are headline; answerable success and citation correctness do, and are
diagnostics.

### Finding 2 — a cross-split Q&A reference failed silently

The first test-split Q&A run reported `evaluated_count=3` of `sample_count=4`
and still published success rates, because the failing case
(`test-qa-04` → `RuntimeError: unknown transcript dev-09`) was dropped from
the denominators — and the isolation denominator vanished entirely, so the
report read "isolation failures: 0" for a probe that never ran.

**Fix.**

1. `load_qa_cases` now validates every reference at load time: the
   transcript must exist **and** belong to the case's own split. A violation
   raises `DatasetIntegrityError` and the run stops. A case that genuinely
   needs another split's transcript must declare
   `"cross_split_reference": true`, which is recorded on the case.
2. A run with any failed sample publishes **no** headline block, is marked
   `complete: false`, and carries an `incomplete_reason`. Schema validation
   rejects a run that has failures but claims to be complete, and rejects
   counts where evaluated + failed + skipped exceed the sample count.
3. Regression tests cover a missing reference, an undeclared cross-split
   reference, a declared one, an unknown case kind, and a failing case
   marking the run incomplete.

The underlying data defect was also fixed: `test-qa-04` referenced the
dev-split transcript `dev-09`; it now references `test-10`, keeping the test
split self-contained.

### Finding 3 — `citation_precision` duplicated another metric

`citation_precision` was computed with the identical expression to
`answerable_success_rate`, so two differently-named metrics held the same
value, and "citation precision" did not mean what its name said.

**Fix.** The metric was redefined and every rate now carries its own
denominator:

| Metric | Numerator | Denominator |
|---|---|---|
| `answerable_success_rate` | answerable cases that did not abstain, returned ≥1 citation, and whose citation contains the expected gold snippet | answerable cases evaluated |
| `correct_abstention_rate` | unanswerable cases that abstained | unanswerable cases evaluated |
| `isolation_failure_rate` | isolation probes that failed | isolation probes evaluated |
| `citation_validity_rate` | citations that were in the request's own evidence context | citations returned |
| `citation_correctness_rate` | answerable cases whose citation contains the expected gold snippet | answerable cases evaluated |

### Finding 4 — reports did not account for failures

**Fix.** As described in finding 2: `complete` / `incomplete_reason` were
added to the schema, validated, and enforced by the runners. A failed or
missing case can no longer be counted as a successful evaluation.

Two further defects surfaced while implementing the fixes, both found by the
new tests rather than by inspection:

- `span_iou` scored negative offsets as a partial overlap instead of an
  invalid span. Negative offsets now score 0.0.
- The baseline comparator read the gated metric from the top level of
  `metrics`, which stopped matching once the headline/diagnostic split
  existed. It now reads the headline block, with a fallback for a baseline
  written before the split.

## 3. Files changed and why

### New

| File | Purpose |
|---|---|
| `evals/__init__.py` | Package marker; states that nothing here is on a production path |
| `evals/metrics.py` | Pure metric functions: Jaccard, IoU, greedy one-to-one matching, P/R/F1, field and null-handling accuracy, grounding classification |
| `evals/dataset.py` | Manifest / gold / QA loading with integrity checks, review-status handling, QA reference validation |
| `evals/report.py` | Report schema, reproducibility metadata, headline/diagnostic rendering |
| `evals/baseline_check.py` | Independent regression comparator against a validated live baseline |
| `evals/reference_extraction.py` | Deterministic stand-in provider for `--provider fake` (evaluation only, never a product component) |
| `evals/judge.py` | Optional, off-by-default LLM judge |
| `evals/run_extraction.py` | Extraction evaluation entry point |
| `evals/run_qa.py` | Q&A evaluation entry point |
| `evals/README.md` | Methodology, metric definitions, maintainer commands |
| `evals/data/REVIEW_STATUS.md` | Human-verification status of the gold labels |
| `evals/data/transcripts/*.txt` (24) | Synthetic transcripts |
| `evals/data/gold/*.gold.json` (24) | Draft gold annotations |
| `evals/data/qa/{dev,test}.json` | Q&A cases |
| `evals/data/manifest.json` | Fixed split, checksums, review status |
| `tests/test_eval_metrics.py` | Hand-computed metric, report, baseline and judge tests |
| `tests/test_eval_dataset.py` | Dataset integrity, split rules, harness runs, isolation |
| `.github/workflows/evaluation.yml` | Manually triggered live evaluation |
| `STAGE_44_FINAL_REPORT.md` | This report |

### Modified

| File | Change |
|---|---|
| `evals/dataset.py` | QA reference validation (finding 2) |
| `evals/run_extraction.py` | Headline/diagnostic split; completeness flags |
| `evals/run_qa.py` | Headline/diagnostic split; metric redefinitions; completeness; identity cleanup so a run is repeatable in one process |
| `evals/report.py` | Schema: `complete`, `incomplete_reason`, headline/diagnostics separation, separated Markdown rendering |
| `evals/baseline_check.py` | Read the gated metric from the headline block |
| `evals/metrics.py` | Negative offsets are invalid spans |
| `evals/README.md` | Headline/diagnostic split, metric definitions, QA reference rules |
| `.github/workflows/ci.yml` | Lint now covers `evals`; new `Evaluation harness` job (metric tests + offline fake smoke run + report upload) |
| `AGENTS.md` | New "Evaluation Harness (Stage 44)" section; lint path now includes `evals` |
| `README.md` | Lint path includes `evals`; `evals/README.md` added to the documentation list |

## 4. Dataset and gold review status

| Split | Transcripts | Gold items | Verified | Draft |
|---|---|---|---|---|
| dev | 12 | 24 | 0 | 12 |
| test | 12 | 25 | 0 | 12 |
| **total** | **24** | **49** | **0** | **24** |

The splits do not overlap, every transcript belongs to exactly one split, and
every gold excerpt occurs verbatim in its transcript with offsets that select
exactly that excerpt — all enforced by the loader, not by convention.

9 of the 24 transcripts (37.5%) contain at most one extractable fact, which
exceeds the 20% floor and makes false-positive extraction measurable.

**All gold labels are `draft`.** They were written by the authoring agent and
are **not** human-verified. No headline extraction quality metric is therefore
reported, and none may be quoted. The review procedure is documented in
`evals/data/REVIEW_STATUS.md`.

## 5. Metric definitions

**Matching.** A prediction matches a gold item only when the fact types are
equal **and** either the token-set Jaccard similarity of the descriptions is
≥ 0.5 or the evidence-span IoU is ≥ 0.5 (valid offsets into the same
transcript). Assignment is greedy and one-to-one: candidate pairs are ordered
by (score DESC, gold index ASC, prediction index ASC), so one prediction
cannot satisfy two gold items, duplicate predictions cannot inflate recall,
and identical inputs always produce identical metrics.

**Empty sets.** A metric over an empty set is undefined, never a perfect
score: gold and predictions both empty → precision, recall and F1 are `null`;
only one side empty → the defined side is reported, the other is `null`.
Nothing is divided by zero.

**Grounding.** Measured over the **raw** provider output, before the Stage 37
rejection filter, so the filter cannot hide a hallucination. Each excerpt is
classified `exact` / `normalized` / `fuzzy` / `not_found` by the production
grounding module, and the counts and rates are reported with their
denominator.

## 6. Final fake-provider runs

Every run below is labelled `PLUMBING ONLY — NOT A MODEL-QUALITY RESULT`.
These numbers describe the harness, not any model's quality.

| Run | Path | Outcome |
|---|---|---|
| Extraction, dev | `evals/reports/20261021T162149-extraction-dev-fake-13697c24a6c9a0d7.json` | 12/12 evaluated, 0 failed, complete; headline **unavailable**; grounding exact=29, normalized=0, fuzzy=0, not_found=0 (total 29) |
| Extraction, test | `evals/reports/20261021T162150-extraction-test-fake-13697c24a6c9a0d7.json` | 12/12 evaluated, 0 failed, complete; headline **unavailable**; grounding exact=25, normalized=0, fuzzy=0, not_found=0 (total 25) |
| Q&A, dev | `evals/reports/20261021T162226-qa-dev-fake-13697c24a6c9a0d7.json` | 4/4 evaluated, 0 failed, complete; correct abstention 1/1, isolation failures 0/1, citation validity 15/15 |
| Q&A, test | `evals/reports/20261021T162230-qa-test-fake-13697c24a6c9a0d7.json` | 4/4 evaluated, 0 failed, complete; correct abstention 1/1, isolation failures 0/1, citation validity 15/15 |

Every report records the provider, model, prompt hash, git commit, dirty
state, split, dataset fingerprint, metric definitions version, gold review
status, sample/evaluated/failed counts, timestamp, run kind, and the
headline/diagnostic split — all read from the real runtime.

Earlier reports from the development runs are retained as historical runs;
none were deleted.

## 7. Failed development runs and how they were resolved

| Run | Failure | Resolution |
|---|---|---|
| Q&A test (first) | `RuntimeError: unknown transcript dev-09`; the case was dropped and the run published metrics over 3 of 4 cases with the isolation denominator missing | Root cause: the case referenced a dev-split transcript. Fixed twice over: the data now references `test-10`, and the loader rejects missing or undeclared cross-split references outright; a run with failures now publishes no headline block and is marked incomplete |
| Q&A dev (early) | Answerable cases failed: the questions did not match the production intent classifier, and the entity names did not match what the resolver extracts | Questions re-authored against the real intent rules and resolver; entity names now appear verbatim in the question |
| Q&A dev (unanswerable) | The case did not abstain: the system answered "state: UNKNOWN" for an entity that existed but had no observations | The subject now does not exist in the organisation at all, which is the honest definition of "the answer is absent from the accessible evidence" |
| Q&A (second run in one process) | `bootstrap is closed: users already exist` — the process-level identity store kept the first owner | The runner now removes the identities it created, exactly like the security test suite, so a run is repeatable |
| Report schema | `headline metrics are present but marked unavailable` (validation) | Caused by the pre-split report shape; the schema now requires the two blocks and the runners populate them correctly |

## 8. Full verification results

All re-run after the final code change.

| Check | Command | Result |
|---|---|---|
| Lint | `ruff check app scripts tests evals` | **All checks passed!**, exit 0 |
| Backend suite | `python -m pytest -q` | **1156 passed, 6 skipped** in 178.27s (Stage 44 start: 1066 passed, 6 skipped; +90 evaluation tests) |
| Coverage | `pytest -q --cov=app --cov-report=term` | **91%** (8488 statements, 805 missed) |
| Frontend typecheck | `npx tsc --noEmit` | exit 0 |
| Frontend unit tests | `npm test` | **222 passed** (26 files) |
| Frontend build | `npm run build` | exit 0, built in 1.45s |
| Browser E2E | `npm run test:e2e` | **51 passed** in 1.4m |
| Offline extraction evaluation | `python -m evals.run_extraction --provider fake --split dev\|test` | both complete, 0 failed |
| Offline Q&A evaluation | `python -m evals.run_qa --provider fake --split dev\|test` | both complete, 0 failed |

No test was weakened or deleted. The live-provider evaluation and the
live-gated OpenAI tests were **not run** — they require `RUN_LIVE_OPENAI_TESTS`
and a real API key, neither of which was used.

## 9. CI behaviour

- **Default CI** (`.github/workflows/ci.yml`): the `Lint (ruff)` job now
  covers `evals` as well. A new `Evaluation harness` job installs the backend
  dependencies, runs `tests/test_eval_metrics.py` and `tests/test_eval_dataset.py`,
  executes an offline fake-provider smoke evaluation of both runners on the
  `dev` split, and uploads `evals/reports` as an artifact. It needs no API
  key and never calls a live model. The existing Frontend, Backend and
  Browser jobs are unchanged.
- **Live evaluation** (`.github/workflows/evaluation.yml`): a separate
  `workflow_dispatch` workflow only. It takes the split and the evaluation as
  explicit inputs, takes the key from the `OPENAI_API_KEY` repository secret
  (environment only, never printed and never written to a report), runs the
  selected evaluation with the real provider, uploads the JSON and Markdown
  reports, and prints a summary. It is never triggered by a push or a pull
  request.

## 10. Manual steps to produce the first genuine baseline

These require a human; the harness deliberately does not do them.

1. **Review the labels.** For each transcript, read
   `evals/data/transcripts/<id>.txt` and `evals/data/gold/<id>.gold.json`
   together. Check the fact type, the description, that the excerpt occurs
   verbatim, that the offsets select exactly that excerpt, and that
   `owner` / `deadline` / `severity` are present only when the transcript
   states them. Record the outcome in `evals/data/REVIEW_STATUS.md`.
2. **Promote the labels.** Set `"review_status": "verified"` in the gold file
   **and** in the matching `manifest.json` entry. The headline extraction
   metrics appear as soon as one transcript in the split is verified.
3. **Configure the real provider** (`OPENAI_API_KEY`, `EXTRACTION_PROVIDER=openai`,
   `NL_PROVIDER=openai`).
4. **Run the genuine evaluation** on the split to be baselined:
   `python -m evals.run_extraction --provider openai --split test` and
   `python -m evals.run_qa --provider openai --split test`.
5. **Archive the report** from `evals/reports/` and copy it to
   `evals/baseline.json`. It must be a run whose `run_kind` is `live`;
   `baseline_check` rejects anything else, and rejects a baseline from a
   different dataset, split or metric-definition version.
6. Optionally dispatch the `Evaluation (live)` workflow from the Actions tab
   with the same inputs.

Until step 5 exists, the regression comparison reports **not applicable** —
never a pass.

## 11. Known limitations

- **No headline extraction quality metric exists yet**, because no gold label
  has been human-verified. The diagnostic numbers in the reports are computed
  against draft labels and must not be quoted as quality.
- **The fake provider is a stand-in, not a model.** Its numbers say nothing
  about extraction quality; the report says so in a banner and a label.
- **The gold labels are the authoring agent's judgement.** They have been
  checked mechanically (verbatim excerpts, valid offsets, supported fact
  types) but not semantically by a human.
- **Q&A case coverage is small**: four cases per split (two answerable, one
  unanswerable, one isolation probe). The rates are therefore coarse, which
  is why every rate is reported with its denominator.
- **An entity-scoped question about a *known* entity does not abstain** — the
  system honestly answers "state: UNKNOWN". Only a subject that is absent
  from the organisation produces an abstention. The harness reflects the real
  behaviour rather than a hoped-for one.
- **Citation validity is not semantic faithfulness.** A valid citation proves
  the evidence was in the request context, not that the claim is entailed by
  it. The optional judge is a separate, clearly-labelled signal and never
  touches a headline metric.
- **The judge is untested against a live model** (no credentials were used);
  its unit tests cover the disabled path and its reporting shape only.
- **`ruff format --check` still crashes** on four files with stray lone-CR
  line endings — a pre-existing issue from Stage 36, out of scope here and
  not a CI gate.
- **The pre-existing flaky test** `test_real_full_stack_tenant_acceptance`
  was not re-examined in this stage; it is unrelated to the harness.

## 12. Final Git status

`git status --short --untracked-files=all` — 85 modified files (the preserved
Stage 35.5 / 36 / 37 / 38 work, plus this stage's four modifications) and the
following untracked additions:

```
 M .github/workflows/ci.yml
 M AGENTS.md
 M README.md
?? .github/workflows/evaluation.yml
?? evals/                       (package, data, reports, README)
?? tests/test_eval_dataset.py
?? tests/test_eval_metrics.py
?? STAGE_44_FINAL_REPORT.md
```

The untracked set also contains the earlier stages' artefacts, which remain
untouched: `STAGE_35_5_FINAL_REPORT.md`, `STAGE_36_FINAL_REPORT.md`,
`STAGE_37_FINAL_REPORT.md`, `STAGE_38_FINAL_REPORT.md`, `ruff.toml`,
`app/extraction/grounding.py`, `app/services/answer_integrity.py`,
`tests/test_answer_citation_gate.py`, `tests/test_evidence_grounding.py`.

Whole worktree:

```
 85 files changed, 1377 insertions(+), 218 deletions(-)
```

`git diff --cached --stat` — **empty** (nothing staged).

HEAD remains `2bcccd4073d411e0c72629d2daf4469f6d70fde6`. Nothing was
staged, committed, pushed, tagged, deployed, reset, restored, stashed, or
cleaned. No later stage was started.
