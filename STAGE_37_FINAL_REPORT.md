# Stage 37 Final Report — Evidence Grounding, Transcript Offsets and Grounding Policy

Goal: make every newly accepted extracted excerpt traceable to its original
transcript evidence, and prevent an ungrounded model-generated excerpt from
entering the trusted evidence path. One stage only. Nothing was committed,
pushed, tagged, deployed, reset, restored, or cleaned.

## 1. Initial repository state

| Item | Value |
|---|---|
| Repository root | `C:\vivek\ThreadLine` |
| Branch | `main` |
| HEAD | `2bcccd4073d411e0c72629d2daf4469f6d70fde6` (`2bcccd4`) — unchanged by this stage |
| Pre-existing uncommitted work | Stage 35.5 (2 docs + 1 report) and Stage 36 (lint config, CI, 62 source/test files + 1 report) — all preserved |
| Ruff | 0.16.7, targeted policy in `ruff.toml` — `All checks passed!` before any edit |
| Schema version | 6 |

## 2. Pre-edit plan (published before editing)

1. `app/extraction/grounding.py` (new) — pure `locate_excerpt`
2. `app/models/extraction.py` — additive provenance + `GroundingSummary` + legacy default
3. `app/core/config.py` — `EVIDENCE_GROUNDING_MODE` + `EVIDENCE_FUZZY_THRESHOLD`
4. `app/services/extraction_service.py` — single policy enforcement point
5. `app/schemas/extraction.py`, `app/schemas/meeting.py`, `app/api/meetings.py` — additive API
6. `app/services/processing_consistency_service.py` — grounding summary in the processing result
7. `app/persistence/sqlite_store.py` — SCHEMA_VERSION 7 migration
8. `app/extraction/prompts.py` — verbatim-excerpt instructions + version bump
9. `frontend/src/types/meetings.ts` — additive TS types
10. `tests/` — grounding, integration, migration, contract tests
11. `.env.example`, `AGENTS.md`, `README.md` — document the policy

## 3. Two architectural findings that shaped the design

### 3.1 `ExtractionResult` evidence is not an input to downstream intelligence

The stage brief assumes extracted items feed intelligence. In this codebase they
do not. The real flow, traced end to end:

```
transcript ──► EntityObservationService.observe_meeting()   (scans the transcript
              for participants and known entities)             directly)
         ──► EntityMention rows (UNRESOLVED → RESOLVED)
         ──► dependencies, insights, attention, timeline, portfolio,
             semantic index, NL query evidence
```

`MeetingPipelineOrchestrator.derive_intelligence()` and
`index_semantic_evidence()` read **mentions**, and mentions are observed from
the transcript text — never from `ExtractionResult`. `ExtractionResult` is
persisted, exposed by `GET /api/v1/meetings/{id}/extraction`, and used as a
*gate* (`_require_extraction`) that a meeting must have an extraction before
later stages run.

Consequence for the choke point: there is no extraction→intelligence edge to
guard today. The authoritative choke point is therefore **`ExtractionService`**,
the only place new extraction facts enter the system, and the no-leak guarantee
is **structural** rather than filter-based. It is proven by a regression test
(`test_flagged_items_do_not_influence_intelligence`) that runs the real
insight/attention/timeline services and asserts the flagged content appears
nowhere in their output, and by
`test_flagged_items_cannot_be_returned_as_trusted_evidence`, which asserts the
trusted set excludes it.

### 3.2 The `Evidence` model already anticipated this stage

`app/models/extraction.py` carried placeholder comments for exactly the
provenance fields this stage adds (`transcript_start`, `transcript_end`,
`speaker`). The Stage 37 fields fill those placeholders.

## 4. The grounding algorithm

`app/extraction/grounding.py` (new, 15.1 kB). Pure, deterministic,
standard-library only (`difflib`, `re`, `dataclasses`) — no new dependency.

```python
locate_excerpt(transcript, excerpt, *, threshold=0.85) -> GroundingMatch | None
```

| Stage | Rule | Score |
|---|---|---|
| `exact` | the excerpt occurs verbatim; `transcript.find` gives the first occurrence | 1.0 |
| `normalized` | case-folded, whitespace-collapsed, quotation/dash-unified, surrounding punctuation stripped — compared with an index map back to original offsets | 1.0 |
| `fuzzy` | `difflib.SequenceMatcher` over deterministic candidate windows (transcript lines and the sentences inside them) | ratio |

- **Original offsets only.** Normalized comparison finds candidates; the
  reported `start`/`end` always slice the *original* transcript. The
  normalized span is widened back over the excerpt's own punctuation so the
  offsets describe the excerpt the provider returned (a leading newline is
  never absorbed).
- **Repeated excerpts** resolve to the **first** qualifying occurrence —
  documented in the module docstring and covered by a test. "Earliest source
  wins" matches the mention-window convention already used elsewhere.
- **Fuzzy bounds.** Candidates are pre-filtered by length ratio (0.5–3.0) and
  by `real_quick_ratio`/`quick_ratio` before the full `ratio()`, so the work is
  linear in the number of transcript lines rather than quadratic in length.
  `autojunk=False` keeps the result deterministic.
- **Threshold** comes from `EVIDENCE_FUZZY_THRESHOLD` (default `0.85`,
  validated to `0.5`–`1.0`). Out-of-range values passed to the pure function
  fall back to the default.
- **Safe on bad input.** `None`, non-strings, empty strings and whitespace-only
  excerpts return `None`.
- **Speaker heuristic.** `detect_speaker()` returns the label when the line
  starts with `Name: text`, otherwise `None`. A candidate is only accepted
  when it is ≤ 60 characters, ≤ 4 words, does not end in sentence punctuation,
  and every word starts with a capital — so `The payment gateway: is still
  unstable` is not mistaken for a name. Lower-case speaker labels therefore
  yield no speaker rather than a guessed one.

## 5. Model changes (additive)

`app/models/extraction.py`:

- `Evidence` gains `transcript_start`, `transcript_end`, `match_type`,
  `match_score`, `speaker`, `grounded` — all optional, all defaulting to
  unset, so older fixtures, API responses and stored records stay valid.
- A `model_validator(mode="before")` marks any record that carries **no**
  provenance at all as `match_type='legacy'`, `grounded=False`. A record that
  already carries provenance is untouched.
- `GroundingSummary` (new): `mode`, `total_items`, `exact_matches`,
  `normalized_matches`, `fuzzy_matches`, `rejected_items`, `flagged_items`,
  `legacy_items`.
- `ExtractionResult` gains optional `grounding`.
- The match-type vocabulary lives here (`exact`, `normalized`, `fuzzy`,
  `unverified`, `legacy`) and is imported by the grounding module, so the
  domain model, the API schemas and the algorithm cannot disagree.

## 6. Policy enforcement — one choke point

`ExtractionService._apply_grounding_policy()` grounds the output of
**whichever provider is configured**, so the fake provider and the OpenAI
provider are held to exactly one standard. `app/extraction/prompts.py` also
instructs the model to quote verbatim and to never report its own offsets —
but the prompt is guidance, not the guarantee.

| Mode | Behaviour |
|---|---|
| `strict` (default) | an excerpt that cannot be located is dropped; it is never persisted as accepted evidence |
| `flag` | the item is retained for review with `grounded=False`, `match_type='unverified'`, null offsets |

Counts are recorded in `ExtractionResult.grounding` and logged as **counts and
match types only** — never transcript or excerpt text (asserted by a test with
sentinel strings).

## 7. Persistence and migration

`app/persistence/sqlite_store.py`: `SCHEMA_VERSION` 6 → 7. The new step
rewrites every stored `extraction_results` payload so each evidence object
explicitly carries `match_type='legacy'`, `grounded=false` and null offsets.
Evidence that already carries provenance is left byte-identical, so the
migration is idempotent. **No offsets are fabricated and no legacy record is
claimed to be verified.**

The migration is tested against a **populated pre-change database**: a real
store is created, a v6-shaped payload (no provenance keys) is inserted, the
version marker is reset to 6, the store is closed and reopened — the genuine
v6→v7 path then runs. The test asserts the row survives with its content
intact and its evidence marked legacy.

Because the extraction result is stored as a JSON payload, no table DDL changed:
new fields persist automatically, and the model validator covers rows written
before the migration.

## 8. API, frontend and contract changes

- `app/schemas/extraction.py` — `EvidenceSchema` gains the six provenance
  fields; new `GroundingSummarySchema`; `ExtractionResponse` gains optional
  `grounding`.
- `app/schemas/meeting.py` — `MeetingProcessingResponse` gains optional
  `grounding`.
- `app/api/meetings.py` — maps provenance and the summary; the existing
  response fields are unchanged.
- `app/services/processing_consistency_service.py` — returns the stored
  summary; for a legacy record with no summary it derives an honest
  `mode='legacy'` summary instead of claiming verification.
- `frontend/src/types/meetings.ts` — new `ExtractionEvidence` and
  `GroundingSummary` interfaces; the new fields are **optional** so existing
  fixtures and clients keep compiling.
- `tests/test_frontend_contracts.py` — a new live contract test drives the real
  backend (only the *provider* is replaced, so the tenant-scoped repository,
  persistence and consistency path stay real) and asserts the response shape
  matches the frontend TypeScript declarations exactly.

## 9. Extraction prompt

`app/extraction/prompts.py`: `EXTRACTION_PROMPT_VERSION = "2"` (new constant —
the module previously had no version convention). The instructions now require
verbatim excerpts, state that ThreadLine verifies them independently, warn that
unverifiable excerpts are rejected or flagged, and forbid the model from
reporting source offsets.

## 10. Corrected fixtures

Per §8, fixtures were corrected — the verifier was never weakened.

| Fixture | Defect | Correction |
|---|---|---|
| `tests/test_extraction.py::_make_null_fields_result` | the task excerpt `"Rahul said he would look into the API."` does not occur in `MEETING_PAYLOAD`'s transcript — an invented quotation | replaced with the real excerpt `"Priya asked him to investigate the issue before Friday."`; the test's intent (null `owner`/`deadline`) is unchanged |
| `tests/test_extraction.py::test_extraction_service_persists_result` | the transcript was `"Alice said we should postpone the launch."` while the provider quoted the `MEETING_PAYLOAD` excerpts — every excerpt was unlocatable | the transcript now is `MEETING_PAYLOAD["transcript"]`, so the quoted excerpts genuinely occur; the test's purpose (persistence round-trip) is unchanged |

Both corrections are also **guarded by the verifier itself**: an unlocatable
excerpt is now rejected, so a future fixture that drifts back to an invented
quote fails loudly instead of passing silently.

No source passage was manufactured to make an unsupported quote pass.

## 11. Tests

`tests/test_evidence_grounding.py` (new, 36.9 kB) — **34 passed, 1 skipped**
(the skip is the live-gated OpenAI test).

Grounding algorithm: exact offsets · case variation · whitespace · straight and
curly quotes · equivalent dashes · offsets always slice the original ·
repeated-excerpt rule · empty/invalid input · fuzzy at the threshold · fuzzy
below the threshold · determinism · paraphrase rejection · speaker heuristic
(and its rejection of sentence fragments).

Extraction integration: strict rejects · strict retains with offsets · flag
marks ungrounded · provider parity (fake **and** the real OpenAI payload
parser) · flagged items do not influence insight/attention/timeline · flagged
items are not trusted evidence · per-meeting counts · invalid mode and invalid
threshold rejected by configuration · logs free of transcript/excerpt text.

Persistence and contracts: populated v6 → v7 migration · legacy deserialisation
as legacy · grounded write/read round trip · default legacy marking.

Before/after: `test_before_and_after_a_paraphrased_excerpt_is_rejected` states
the behaviour difference explicitly.

`tests/test_frontend_contracts.py` — +1 live contract test (5 passed).

### Pre-existing test updates (all legitimate, none weakened)

| Test | Why it changed |
|---|---|
| `tests/test_stage_34_part_e.py` (3 tests) | asserted schema version 6; the schema version legitimately advanced to 7. `test_schema_version_is_6` was renamed to `test_schema_version_is_7`. |
| `tests/test_stage_24_security.py::test_s24_migration_v4_to_v5_preserves_data_in_bootstrap_org` | simulates a v4 database by resetting the version marker; it now also resets version 7. |
| `tests/test_stage_24_security.py::test_s24_meeting_workspace_reads_are_tenant_scoped` | asserts the exact key set of the processing response; the additive `grounding` key was added. |

## 12. Verification results (all real, all re-run after the change)

| Check | Command | Result |
|---|---|---|
| Lint | `ruff check app scripts tests` | **All checks passed!**, exit 0 |
| Backend suite | `.venv\Scripts\python.exe -m pytest -q` | **1037 passed, 5 skipped** in 133.53s (baseline: 1002 passed, 4 skipped) |
| Coverage | `pytest -q --cov=app --cov-report=term` | **90%** (8416 statements, 826 missed; baseline 8085/788) — the new module is covered |
| Frontend typecheck | `npx tsc --noEmit` | exit 0 |
| Frontend unit tests | `npm test` | **216 passed** (26 files) — unchanged |
| Frontend build | `npm run build` | exit 0, built in 1.49s |
| Browser E2E | `npm run test:e2e` | **51 passed** in 1.1m — unchanged |

No test was weakened, deleted, or skipped to reach green. The five skips are
the four pre-existing skips plus the new live-gated OpenAI test.

## 13. Known limitations

- **The speaker heuristic is a heuristic.** It only recognises a `Name:` prefix
  with capitalised words. Lower-case speaker labels, transcripts without
  speaker prefixes, and names with more than four words yield no speaker
  rather than a guess. This is deliberate: the spec asked for a limited
  heuristic and explicitly excluded a full transcript parser.
- **The fuzzy stage is deliberately conservative.** At the default threshold
  of 0.85 a paraphrase is rejected; only near-identical text with a small
  difference (a missing full stop, a plural) is accepted, and then it is
  reported honestly as `fuzzy`, not `exact`.
- **Legacy evidence keeps working.** Pre-Stage-37 records are labelled
  `legacy` with null offsets and are never presented as verified, but they are
  **not** excluded from intelligence — that would silently delete the
  organisation's memory of every meeting ingested before this stage. This
  stage does not bulk-reprocess old meetings.
- **Extraction evidence does not reach intelligence today**, so the
  no-leak guarantee is structural. If a future stage wires extraction results
  into intelligence, the same policy must be applied there; the choke point
  is documented in `AGENTS.md`.
- **`ruff format --check` still crashes** (ruff 0.16.7 panic) on four files
  with stray lone-CR line endings — a pre-existing issue from Stage 36, out of
  scope here, and not a CI gate.
- **A pre-existing invalid `# noqa: ANN` directive** in
  `tests/test_extraction.py` makes ruff print a warning. It suppresses nothing
  in the current policy and was left untouched.
- **`test_real_full_stack_tenant_acceptance` is flaky** (pre-existing): it
  failed 2 of 3 isolated runs and passed 4 of 4 on a later batch, with the
  same semantic-index organisation-coverage assertion that failed at the
  Stage 35.5 baseline. It passed in the final full-suite run. It is not
  caused by this stage — the failure mode predates it and does not involve
  grounding.

## 14. Intentionally unclaimed

No new capability, endpoint, or metric was invented. Stage 37 adds provenance
and verification only: it changes no intelligence semantics, adds no
dependency, and claims no accuracy, coverage or trust percentage.

## 15. Files changed

New:
- `app/extraction/grounding.py` (15.1 kB)
- `tests/test_evidence_grounding.py` (36.9 kB)

Modified (Stage 37):
- `app/models/extraction.py` (+165/−10) · `app/services/extraction_service.py`
  (+187/−3) · `app/core/config.py` (+37/−1) · `app/schemas/extraction.py`
  (+80/−1) · `app/schemas/meeting.py` (+9/−1) · `app/api/meetings.py`
  (+40/−4) · `app/services/processing_consistency_service.py` (+45/−1) ·
  `app/persistence/sqlite_store.py` (+60/−1) · `app/extraction/prompts.py`
  (+25/−5) · `frontend/src/types/meetings.ts` (+37/−4) · `.env.example`
  (+13) · `AGENTS.md` (+83) · `README.md` (+16) ·
  `tests/test_extraction.py` (+8/−3) · `tests/test_frontend_contracts.py`
  (+109) · `tests/test_stage_24_security.py` (+4/−3) ·
  `tests/test_stage_34_part_e.py` (+6/−7)

No application behaviour outside the grounding policy was touched, and no
dependency manifest or lockfile was modified.

## 16. Final Git state

`git status --short --untracked-files=all` — Stage 37 entries:

```
 M .env.example
 M AGENTS.md
 M README.md
 M app/api/meetings.py
 M app/core/config.py
 M app/extraction/prompts.py
 M app/models/extraction.py
 M app/persistence/sqlite_store.py
 M app/schemas/extraction.py
 M app/schemas/meeting.py
 M app/services/extraction_service.py
 M app/services/processing_consistency_service.py
 M frontend/src/types/meetings.ts
 M tests/test_extraction.py
 M tests/test_frontend_contracts.py
 M tests/test_stage_24_security.py
 M tests/test_stage_34_part_e.py
?? app/extraction/grounding.py
?? tests/test_evidence_grounding.py
?? ruff.toml                          (Stage 36)
?? STAGE_35_5_FINAL_REPORT.md         (Stage 35.5)
?? STAGE_36_FINAL_REPORT.md            (Stage 36)
?? STAGE_37_FINAL_REPORT.md            (this report)
```

Whole worktree (Stage 35.5 + 36 + 37 combined):

```
 80 files changed, 1018 insertions(+), 200 deletions(-)
```

`git diff --cached --stat` — **empty** (nothing staged).

HEAD remains `2bcccd4073d411e0c72629d2daf4469f6d70fde6`. Nothing was
staged, committed, pushed, tagged, deployed, reset, restored, or cleaned. No
Stage 38 or later work was started.
