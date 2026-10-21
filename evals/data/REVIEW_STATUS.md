# Gold annotation review status

The gold extraction annotations in `evals/data/gold/` are **draft**. They were
written by the authoring agent and have **not** been verified by a human.

## Current state

| Split | Transcripts | Gold items | Verified | In review | Draft |
|---|---|---|---|---|---|
| dev | 12 | 24 | 0 | 0 | 12 |
| test | 12 | 25 | 0 | 0 | 12 |
| **total** | **24** | **49** | **0** | **0** | **24** |

## What this means for the numbers

Until a maintainer promotes labels to `verified`:

- the extraction evaluation reports **no headline quality metric** — it prints
  `headline quality metrics: UNAVAILABLE` and explains why;
- the per-sample rows are still produced, as **diagnostics against draft
  labels**, and are labelled as such in the report;
- the grounding counts (exact / normalized / fuzzy / not found) and the Q&A
  behaviour metrics are unaffected, because they do not depend on the gold
  labels being correct.

This is deliberate. An empty verified set must never be mistaken for perfect
performance, and draft-label scores must never be presented as trusted
metrics.

## How to promote a gold file to verified

1. Read the transcript and the annotation together:
   - `evals/data/transcripts/<transcript_id>.txt`
   - `evals/data/gold/<transcript_id>.gold.json`
2. Check every item:
   - `fact_type` is one of `issue`, `task`, `decision`, `risk` — the fact
     types the production extraction model supports;
   - `evidence_excerpt` occurs **verbatim** in the transcript;
   - `evidence_start` / `evidence_end` select exactly that excerpt;
   - `description` faithfully summarises the excerpt;
   - `owner`, `deadline` and `severity` are present **only** when the
     transcript states them, and `null` otherwise (a task with no named
     owner must have `owner: null`).
3. Set `"review_status": "verified"` in the gold file **and** in the matching
   entry in `evals/data/manifest.json`.
4. Re-run the evaluation to confirm the labels still load and the integrity
   checks pass:

   ```bash
   python -m evals.run_extraction --provider fake --split dev
   ```

5. Record the promotion in this file (a row per split, with the date and the
   reviewing maintainer).

The dataset loader enforces the integrity rules mechanically, so a gold file
whose excerpt is invented, or whose offsets do not select its own excerpt,
fails loudly with a `DatasetIntegrityError` instead of producing a number.

## Dataset authoring notes

The 24 transcripts are synthetic. They contain invented people, systems and
events only — no real, personal or customer meeting data. Difficult cases
were included on purpose (cross-talk, hedges, ownership reassignment, role
owners, relative deadlines, non-decisions, name-like non-entities, conflicting
dates, and meetings with no extractable facts) so that false-positive
extraction and false claims are measurable.
