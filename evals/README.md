# ThreadLine evaluation harness

A reproducible way to measure ThreadLine's AI behaviour — extraction
quality, evidence grounding, and question-answering reliability — instead of
merely confirming that the code runs.

The harness lives outside `app/` on purpose. **Nothing in `evals/` is
imported by the backend, the frontend or the API**, and no evaluation code
sits on a production request path.

## Contents

```text
evals/
  data/
    transcripts/      24 synthetic meeting transcripts
    gold/            draft gold extraction annotations (one JSON per transcript)
    qa/              question-answering cases (one JSON per split)
    manifest.json    fixed dev/test split, checksums, review status
    REVIEW_STATUS.md human-verification status of the gold labels
  metrics.py         pure, deterministic metric functions
  dataset.py         manifest / gold / QA loading and integrity checks
  report.py          report schema, reproducibility metadata, Markdown rendering
  baseline_check.py  independent regression comparator
  reference_extraction.py  deterministic stand-in provider (evaluation only)
  judge.py           optional, off-by-default LLM judge
  run_extraction.py  extraction evaluation entry point
  run_qa.py          question-answering evaluation entry point
  reports/           generated reports (timestamped)
  baseline.json      reserved for a genuine live baseline (maintainer-created)
```

## Quick start (offline, deterministic, no API key)

```bash
python -m evals.run_extraction --provider fake --split dev
python -m evals.run_extraction --provider fake --split test
python -m evals.run_qa --provider fake --split dev
python -m evals.run_qa --provider fake --split test
```

All four commands run entirely offline. On Windows, use the repository
virtual environment interpreter (`.venv\Scripts\python.exe`) if `python` is
not on your PATH.

> **A fake-provider run is labelled `PLUMBING ONLY — NOT A MODEL-QUALITY
> RESULT`.** It proves the harness computes and reports metrics. It says
> nothing about the quality of any model, and it must never become a
> baseline.

## Headline metrics versus diagnostics

Every report separates two things, and they are never mixed:

| Block | Computed from | May be quoted as quality? |
|---|---|---|
| `headline` | human-verified gold only | **yes** — this is the only block that may be quoted |
| `diagnostics` | every label the harness loaded, including unverified drafts | **no** — labelled `DRAFT-LABEL DIAGNOSTIC — NOT A QUALITY METRIC` |

With the labels as shipped (all `draft`), the extraction report has an **empty
headline block** and prints `headline quality metrics: UNAVAILABLE`. The
diagnostics block still carries the counts, per-type breakdown and field
accuracies, because they are genuinely useful for debugging the harness —
but they are computed against labels nobody has checked, so they are marked
as diagnostics and must never be quoted as a quality result.

The Q&A report splits the same way, and the split follows what each metric
actually depends on:

- **headline** (label-independent): correct-abstention rate, cross-organisation
  isolation failure rate, and citation validity. These are measured from the
  question and the response alone.
- **diagnostics** (label-dependent): answerable-question success rate and
  citation correctness, which need the expected gold snippet and are therefore
  only as trustworthy as the labels.

A run that had any failed sample publishes **no** headline block at all: the
denominators would not cover the split. Such a report is marked
`complete: false` with an `incomplete_reason`, and its partial numbers live in
the diagnostics block.

## Q&A metric definitions and denominators

| Metric | Numerator | Denominator |
|---|---|---|
| `answerable_success_rate` | answerable cases that did not abstain, returned at least one citation, and where a cited item contains the expected gold snippet | answerable cases evaluated |
| `correct_abstention_rate` | unanswerable cases that abstained | unanswerable cases evaluated |
| `isolation_failure_rate` | isolation probes that failed (did not abstain, or the other organisation's evidence was returned or cited) | isolation probes evaluated |
| `citation_validity_rate` | citations that were in the request's own evidence context | citations returned |
| `citation_correctness_rate` | answerable cases where a cited item contains the expected gold snippet | answerable cases evaluated |

Every rate is reported next to the count it was computed over, so a number can
never be read without its population.

## Q&A case data references

A Q&A case must reference a transcript that exists **in its own split**. The
loader enforces this: a missing reference, or a reference into the other
split, raises a `DatasetIntegrityError` and the run stops. A case that
deliberately spans splits must say so:

```json
{
  "case_id": "…",
  "cross_split_reference": true,
  "transcript_id": "dev-01"
}
```

This exists because a silently dropped case would otherwise shrink the
denominators and let a broken run look like a successful one.

## What is measured

### Extraction (`run_extraction.py`)

Measured against the **raw provider output**, before the Stage 37 rejection
filter. The product's own filter would hide the model's ungrounded excerpts
and bias the hallucination rate, so the harness inspects what the provider
actually returned and classifies each excerpt itself using the production
grounding implementation (`app.extraction.grounding`).

| Metric | Definition |
|---|---|
| Precision | matched predictions / all predictions |
| Recall | matched gold items / all gold items |
| F1 | harmonic mean of precision and recall |
| Per-type P/R/F1 | the same, computed per fact type (issue, task, decision, risk) |
| Owner / deadline / severity accuracy | exact comparison after normalisation, over matched items whose type carries the field |
| Null-handling accuracy | of matched items whose gold field is absent, the share whose prediction is absent too (no fabrication) |
| Grounding classification | counts and rates of `exact`, `normalized`, `fuzzy`, `not_found` over every raw excerpt, with the denominator |
| Strict-mode rejections | how many raw excerpts the Stage 37 strict filter would reject |

### Matching rule

A prediction matches a gold item only when **both** hold:

1. the fact types are equal, and
2. at least one of
   - token-set Jaccard similarity of the descriptions is ≥ 0.5, or
   - evidence-span IoU is ≥ 0.5, using valid offsets into the same transcript.

Assignment is greedy and one-to-one: one prediction can satisfy at most one
gold item, and duplicate predictions cannot inflate recall. Candidate pairs
are ordered by (score DESC, gold index ASC, prediction index ASC), so
identical inputs always produce identical metrics.

### Empty sets

A metric over an empty set is **undefined**, never a perfect score. When
there is no gold and no prediction, precision, recall and F1 are `null` and
the case is counted as undefined. When only one side is empty, the defined
side is reported and the other is `null`. Nothing is ever divided by zero.

### Q&A (`run_qa.py`)

The cases are driven through the **real HTTP boundary**: the real FastAPI
app, real authentication, real organisation-scoped repositories, real
retrieval services and the real Stage 38 citation gate. Tenant isolation is
never simulated by a standalone evaluator.

| Metric | Definition |
|---|---|
| Answerable success rate | share of answerable cases that did not abstain, returned ≥ 1 validated citation, and where a cited item contains the expected gold snippet |
| Correct-abstention rate | share of unanswerable cases that abstained |
| Isolation failure count/rate | cases answerable only from another organisation where the requester did not abstain, or where the other organisation's evidence was returned or cited |
| Citation precision | share of answered cases whose citations were valid (a citation is valid when it is in the request's context) |

**Citation validity is not semantic faithfulness.** A validated citation
proves the evidence was available in the request context; it does not prove
the generated claim is entailed by that evidence. Measuring that belongs to a
later stage, and is what the optional LLM judge is for.

## The synthetic dataset

24 transcripts: 12 `dev` and 12 `test`, fixed in `data/manifest.json`, with
no transcript appearing in both splits. Every transcript is synthetic: no
real, personal or customer meeting data is used.

Difficulty is deliberate: interruptions and cross-talk, hedges and
conditionals, ownership reassignment, owners named by role, relative
deadlines, topics discussed without decisions, names that look like
entities but are not, conflicting dates and owners across turns, meetings
with few or no extractable facts (so false positives can be measured), and
one long transcript near the extraction input limit.

Gold annotations are checked for integrity when loaded: every excerpt must
occur **verbatim** in its transcript and the recorded offsets must select
exactly that excerpt. A dataset that fails these checks raises a
`DatasetIntegrityError` instead of producing a number.

## Gold review status — read this before trusting a number

Gold labels carry an explicit review status:

| Status | Meaning |
|---|---|
| `draft` | written by the authoring agent; **not** human-verified |
| `in_review` | submitted for maintainer review |
| `verified` | a maintainer has confirmed the labels |
| `rejected` | withdrawn from the dataset |

**Only `verified` annotations enter the headline quality metrics.** The
labels shipped with this harness are `draft`, so a fresh checkout reports:

```
headline quality metrics: UNAVAILABLE
```

with the per-sample rows shown as diagnostics against draft labels only. An
empty verified set is never mistaken for perfect performance.

### How a maintainer promotes labels to verified

1. Read the transcript and the gold file together:
   `evals/data/transcripts/<id>.txt` and `evals/data/gold/<id>.gold.json`.
2. Correct anything wrong — the excerpt must be a verbatim span, the
   offsets must select exactly that span, and the fact type, owner, deadline
   and severity must match what the transcript actually supports.
3. Set `"review_status": "verified"` in the gold file **and** in the
   matching entry in `data/manifest.json`.
4. Re-run the extraction evaluation; the headline metrics appear as soon as
   at least one transcript in the split is verified.

`data/REVIEW_STATUS.md` records the current state of the review.

## Creating the first genuine baseline

The baseline is created by the maintainer, from a real evaluation, after the
labels have been reviewed. The harness never writes `evals/baseline.json`.

```bash
# 1. Review and promote the gold labels (see above).
# 2. Configure the real provider:
#      Windows PowerShell
$env:OPENAI_API_KEY = "<your key>"
$env:EXTRACTION_PROVIDER = "openai"
$env:NL_PROVIDER = "openai"
#      POSIX
#      export OPENAI_API_KEY=... EXTRACTION_PROVIDER=openai NL_PROVIDER=openai

# 3. Run the genuine evaluation on the split you want to baseline.
python -m evals.run_extraction --provider openai --split test
python -m evals.run_qa --provider openai --split test

# 4. Archive the generated report under evals/reports/ and copy it to
#    evals/baseline.json.  It must be a run whose "run_kind" is "live".
```

`evals/baseline.json` is then compared against later runs by
`evals/baseline_check.py`: the gate fails when overall extraction F1 or
answerable-QA success drops by more than the margin (default 0.05). When no
valid baseline exists, the comparison is reported as **not applicable** —
never as a pass, and never fabricated.

## Optional LLM judge (not wired)

`evals/judge.py` defines a reserved judge contract, but no runner exposes
`--judge` or calls it today: no judge result is produced by the harness.
If wired later, it must stay opt-in, diagnostics-only, never part of a
headline metric, and never a source of ground truth. Only synthetic
transcripts may ever be sent.

## Reproducibility

Every report records the provider, the model identifier actually used, the
prompt version or hash, the git commit and whether the working tree was
dirty, the split, the dataset id and fingerprint, the gold review status,
the sample and evaluated counts, the evaluation timestamp, whether the run
was live or plumbing-only, the metric definitions version, and any skipped or
failed samples with reasons. The values come from the real runtime, not from
hard-coded expectations.

## Adding to CI

The default CI workflow runs the metric unit tests and a tiny fake-provider
smoke test — offline, deterministic and fast. Live evaluation is a separate,
manually triggered workflow (`.github/workflows/evaluation.yml`) so an
expensive model run never happens on every push.
