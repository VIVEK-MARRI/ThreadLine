# Stage 51 Final Report — Human-in-the-Loop Review Backend, Immutable Revisions and Correction Export

The backend foundation for ThreadLine's Human-in-the-Loop workflow: an
authorised reviewer can inspect extracted facts, confirm, reject or correct
their structured fields, and every decision is recorded in an append-only
history — without ever altering the original extraction or its evidence.

Nothing was committed, pushed, tagged, deployed, reset, restored, stashed, or
cleaned. No later stage was started.

## 1. Initial repository state

| Item | Value |
|---|---|
| Repository | `C:\vivek\ThreadLine` |
| Branch | `main` |
| HEAD | `2bcccd4073d411e0c72629d2daf4469f6d70fde6` (unchanged) |
| Pre-existing uncommitted work | Stages 35.5, 36, 37, 38 and 44 — all preserved |
| Prior artifacts | `ruff.toml`, all four stage reports, `evals/` — all present |
| Schema version (verified, not assumed) | **7** before this stage, **8** after |
| Ruff policy | `ruff check app scripts tests evals` — clean before the first edit |

## 2. Pre-edit plan (published before editing)

1. `app/models/review.py` (new) — vocabulary, state/revision models, deterministic fact identity
2. `app/repositories/review_repository.py` (new) — abstract + in-memory repository
3. `app/repositories/sqlite_review_repository.py` (new) — durable implementation
4. `app/repositories/scoped_repositories.py` — organisation-scoped view
5. `app/services/review_service.py` (new) — the state machine
6. `app/services/effective_facts_service.py` (new) — the single policy boundary
7. `app/core/config.py` — `INTELLIGENCE_INCLUDE` with validation
8. `app/auth/models.py` — `Permission.FACT_REVIEW`
9. `app/persistence/sqlite_store.py` — migration to version 8
10. `app/schemas/review.py` (new) + `app/api/reviews.py` (new) — versioned API
11. `app/main.py` — router registration; `app/api/auth.py` — tenant wiring
12. `scripts/export_corrections.py` (new) — human-correction export
13. `frontend/src/types/review.ts` + `frontend/src/api/reviews.ts` (new) — TS contracts
14. `tests/test_fact_review.py`, `tests/test_fact_review_export.py`, `tests/test_fact_review_migration.py` (new)
15. `AGENTS.md`, `.env.example`, `STAGE_51_FINAL_REPORT.md` — documentation

## 3. Architectural discovery (verified, and it shaped the design)

**Extracted facts are not an input to the existing intelligence services.**
Traced in the current source, the only consumers of `ExtractionResult` are:

- `app/api/meetings.py` — the extraction response,
- `app/services/meeting_pipeline_orchestrator.py:173` — `_require_extraction`,
  a *gate* (a meeting must have an extraction before later stages run),
- `app/services/processing_consistency_service.py:195` — revision/consistency state.

Insights, attention, timelines, the semantic index and the NL query are all
derived from `EntityMention` rows, which `EntityObservationService` creates by
scanning the transcript directly. Confirmed by the Stage 37 audit and
re-verified here.

**Consequence, stated honestly:** a review decision changes what the *review
surface* reports today. It does **not** yet change insights, attention,
timelines or answers, because nothing in that pipeline consumes extraction
facts. Wiring them would be an intelligence-pipeline redesign, which this
stage explicitly does not do (§13). The one place the policy is applied is
the effective-fact boundary introduced here, and the tests prove the policy's
effect on the consumers that exist today.

## 4. Data model

`app/models/review.py`:

| Element | Meaning |
|---|---|
| `ReviewStatus` | `proposed`, `confirmed`, `rejected`, `edited` |
| `ReviewAction` | the decision a revision records |
| `ReviewRevision` | one append-only history entry: sequence, action, resulting status, reviewer, timestamp, reason, previous/resulting values, evidence span |
| `ReviewState` | the current state of one fact: effective values, original snapshot, evidence excerpt + offsets, match type/score/speaker, `grounded`, `legacy`, reviewer, timestamp, `revision_version` |
| `compute_fact_id` | deterministic fact identity |
| `EDITABLE_FIELDS` / `FACT_VALUE_FIELDS` | per-fact-type field vocabulary |

### Stable fact identity

`compute_fact_id(organisation_id, meeting_id, fact_type, description,
evidence_excerpt, evidence_start, evidence_end, occurrence)` — a SHA-256 over
the stored content, truncated to 16 hex characters.

- Reading the same stored extraction twice always yields the same fact ID.
- The **organisation is part of the identity**: the same content in two
  organisations must never share a fact ID, or one organisation's decision
  could be read as another's. (This was a real defect found by the tests: the
  first implementation omitted the organisation, and the in-memory store then
  collided across organisations. The SQL primary key is
  `(organisation_id, fact_id)` to match.)
- `occurrence` disambiguates byte-identical siblings within one extraction
  and counts only identical siblings, so it does not shift when unrelated
  facts are added or removed.
- **On reprocessing:** if the re-extracted facts differ, their IDs differ —
  the new facts are new records and begin as `proposed`. A decision is *not*
  carried over automatically, because the reviewer judged the previous
  content. The old review rows remain as history. A fact whose content is
  unchanged keeps its ID and its review state.

## 5. State transitions

| From | confirm | reject | edit |
|---|---|---|---|
| proposed | → confirmed (rev) | → rejected (rev) | → edited (rev) |
| confirmed | no-op, **no revision** | → rejected (rev) | → edited (rev) |
| edited | → confirmed (rev) | → rejected (rev) | → edited (rev) |
| rejected | → confirmed (rev) — a reviewer may reverse a rejection | no-op, **no revision** | refused (400: confirm it first) |

The two no-op rows are the idempotence rule: repeating the same decision
appends no duplicate revision and changes no state. Any other transition is
rejected with `InvalidReviewTransitionError` (HTTP 400).

Every mutation writes the state and appends its revision **atomically**
(`apply_review`), guarded by an optimistic `revision_version` check: a writer
that read an older version is rejected with `StaleReviewWriteError` (HTTP
409) and changes nothing.

## 6. Persistence and migration

`app/persistence/sqlite_store.py`: **SCHEMA_VERSION 7 → 8**. Two new tables:

- `fact_reviews` — the current review state, one row per fact, primary key
  `(organisation_id, fact_id)`, with the evidence excerpt held **once**.
- `fact_review_revisions` — the append-only history, unique on
  `(organisation_id, fact_id, sequence)`.

Requirements met:

1. Evidence excerpts, offsets, match metadata and provenance are **not
   writable through the review API** (the request schema forbids them, and the
   service rejects them again).
2. Edits append a revision; nothing is overwritten.
3. State and history are written in one transaction.
4. Organisation and meeting ownership are enforced (the scoped repository
   view plus a foreign key to `meetings`).
5. A failed mutation leaves state and history consistent (one transaction).
6. Revisions are ordered deterministically by `sequence`.
7. Reviewer identity and timestamp are recorded for every genuine action.
8. Concurrent or stale writes are rejected by the version check.
9. Existing extraction records remain readable after the migration.
10. No bulk rewrite or reprocessing: the migration only creates the two new
    tables.

**Migration test** (`tests/test_fact_review_migration.py`): builds a *real
populated* database at the previous version (7) — a meeting and an extraction
payload — reopens it, and proves the version advances, the meeting and
extraction payloads survive byte-for-byte (including the Stage 37 provenance),
the new tables exist, and re-opening again changes nothing.

## 7. Permissions

`Permission.FACT_REVIEW` was added to the existing permission enum. The
existing grant table then decides:

| Role | May review | Why |
|---|---|---|
| OWNER | yes | `ROLE_PERMISSIONS[OWNER]` is every permission |
| ADMIN | yes | ADMIN holds every permission except `ORG_MANAGE` |
| MEMBER | **no** | MEMBER's set is explicit and does not include it |

Rationale: confirming or correcting an AI-extracted fact changes what the
organisation treats as true. That is an editorial act, not a reading one, so
it is not a member capability. The check is enforced at the API boundary
(`require_fact_review`), not in any client.

## 8. API

`app/api/reviews.py`, registered under the existing `/api/v1` prefix:

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/reviews/meetings/{meeting_id}/facts` | List reviewable facts (filter by status / fact type, paginated) |
| GET | `/api/v1/reviews/facts/{fact_id}` | Fact detail with its full revision history |
| POST | `/api/v1/reviews/facts/{fact_id}/confirm` | Confirm a fact |
| POST | `/api/v1/reviews/facts/{fact_id}/reject` | Reject a fact, with an optional reason |
| POST | `/api/v1/reviews/facts/{fact_id}/edit` | Correct permitted structured fields |
| POST | `/api/v1/reviews/meetings/{meeting_id}/confirm` | Bulk confirm |

Responses carry the stable fact ID, meeting, fact type, current and original
values, the evidence excerpt, `transcript_start`, `transcript_end`,
`match_type`, `match_score`, `speaker`, `grounded`, `legacy`, the status,
reviewer and time, the revision version, and the revision history.

**Edit semantics.** Only the fields the fact type supports may be sent:
`description` always; `owner`/`deadline` on tasks; `severity` on risks. The
request schema forbids unknown fields (422), and the service rejects a field
the fact type does not carry (400). An explicit `null` clears a field. The
evidence excerpt, offsets, grounding verdict, match type, match score and
speaker can never be changed: they are not in the schema, and the service
rejects them by name as defence in depth.

**Bulk confirmation** is organisation-scoped, reports exactly how many facts
were affected, and reports every identifier it could not act on
(`skipped`, with a reason) instead of silently skipping it. Repeating the
same request is idempotent: an already-confirmed fact is reported as
skipped, not confirmed again.

**Isolation.** A fact belonging to another organisation reads as 404 (no
existence leak) and every write is refused. A foreign fact ID in a bulk
request is reported as skipped, and nothing is confirmed.

## 9. Effective-fact policy

`INTELLIGENCE_INCLUDE` (default `confirmed_and_proposed`):

| Policy | Included |
|---|---|
| `confirmed_and_proposed` | proposed, confirmed, edited — never rejected |
| `confirmed_only` | confirmed, edited — never proposed, never rejected |

`app/services/effective_facts_service.py` is the **single** boundary that
produces policy-filtered effective facts; consumers call it instead of
filtering review states themselves.

Two rules hold under both policies:

- **Grounding stays authoritative.** A confirmed fact whose evidence was never
  located keeps `grounded=false` and `match_type='unverified'`. Human review
  can change structured fields, never make an ungrounded excerpt look
  verified.
- **Legacy records stay distinguishable.** A record that predates the review
  workflow carries no human decision; it is reported with `legacy=true` and
  treated as `proposed` (available under the default policy, excluded under
  `confirmed_only`). It never gains a fabricated reviewer, timestamp or
  provenance.

## 10. Correction export (Stage 44 material)

`scripts/export_corrections.py` reads the durable review store and writes a
**correction export** — never into `evals/data/gold/`, never into
`evals/data/manifest.json`, and never with a `verified` label.

The export contains three sections:

- `records` — every reviewed fact: stable ID, meeting, type, action, original
  machine values, effective human values, reviewer, timestamp, reason, the
  evidence excerpt and its offsets, the grounding metadata, and
  `label_source: "human"`.
- `corrections` — the negative decisions (rejections) on their own, so a
  rejection is an explicit correction, never a missing or positive item.
- `gold_candidates` — Stage 44-shaped items, produced **only** for confirmed
  and edited facts whose excerpt occurs verbatim in the stored transcript with
  valid offsets — exactly what the Stage 44 loader requires. Candidates are
  verified against `evals.dataset.check_gold_grounding` in the tests.

The script refuses to write into the gold directory, refuses to overwrite an
existing export, prints a machine-readable summary, and requires the durable
backend (with the in-memory backend it says so and exits rather than
pretending).

**Maintainer workflow:** run the export, read it, decide which candidates to
promote, and only then hand-edit a gold file (or use the export as the basis
for one) with an explicit `review_status`. The script never promotes a label,
and a rejection can never become a positive gold fact.

## 11. Tests

`tests/test_fact_review.py` (37), `tests/test_fact_review_export.py` (10),
`tests/test_fact_review_migration.py` (5) — **52 new tests**.

Data and history: records exist for every fact type · identity is stable
across reads · confirm records reviewer, timestamp and a revision · reject
records the decision and reason · edit creates a new immutable revision ·
original values stay recoverable · evidence and provenance cannot be edited ·
unknown fields rejected · type-incompatible values rejected · a field the fact
type lacks is rejected · a field can be cleared with an explicit null ·
repeating a decision creates no duplicate revision · invalid transition
rejected · unknown fact is 404 · a stale write is rejected.

Permissions and isolation: OWNER may review · MEMBER may not review (403 with
`FACT_REVIEW`) · MEMBER may not bulk confirm · unauthenticated denied (401) ·
cross-organisation read denied (404) · cross-organisation write denied ·
cross-organisation bulk confirmed nothing and reported the foreign ID.

Policy: default includes proposed · `confirmed_only` excludes proposed and
rejected · rejected excluded under both policies · edited included under
`confirmed_only` · review cannot make ungrounded evidence trusted · legacy
records gain no fabricated provenance.

API and export: bulk reports affected and skipped · bulk is idempotent ·
listing filters and paginates · previous fields preserved · export lists every
record with human attribution · rejections are corrections, not positive
labels · confirmed/edited become gold candidates · candidates satisfy the
Stage 44 loader · export never modifies the gold dataset · export refuses to
write into the gold dataset or overwrite a file · export never marks a label
verified · a fact without valid offsets is never a gold candidate.

**Existing tests updated for the unavoidable consequences** (no test was
weakened or removed): the Stage 24 scoped-view test now passes the review
repository and its simulated v4 database also rolls back the v8 tables; the
Stage 34 schema-version assertions moved from 7 to 8; the Stage 37 migration
test now rolls back to v6 and compares against `SCHEMA_VERSION`.

Two genuine production defects were found by these tests and fixed: the fact
identity was not organisation-scoped, and the edit endpoint dropped explicit
nulls (so a field could not be cleared).

## 12. Full verification

All re-run after the final change.

| Check | Command | Result |
|---|---|---|
| Lint | `ruff check app scripts tests evals` | **All checks passed!**, exit 0 |
| Backend suite | `python -m pytest -q` | **1209 passed, 6 skipped** in 153.91s (Stage 44: 1156 passed, 6 skipped) |
| Coverage | `pytest -q --cov=app --cov-report=term` | **90%** (9081 statements, 884 missed) |
| Frontend typecheck | `npx tsc --noEmit` | exit 0 |
| Frontend unit tests | `npm test` | **222 passed** (26 files) |
| Frontend build | `npm run build` | exit 0, built in 2.21s |
| Browser E2E | `npm run test:e2e` | **51 passed** in 1.2m |

## 13. Known limitations

- **The intelligence pipeline is not connected.** Insights, attention,
  timelines and NL answers still derive from mentions, not from reviewed
  extraction facts. A confirmed fact does not change them today. Wiring them
  is a separate design decision (an intelligence-pipeline change), explicitly
  out of this stage's scope.
- **The policy boundary currently has one consumer**: the review API and the
  effective-facts service. Its effect on other surfaces will appear only
  when those surfaces consume effective facts.
- **Bulk confirmation is not one database transaction across all facts.**
  Each fact is confirmed atomically with its own revision; a failure part-way
  leaves the earlier confirmations committed and reports the rest as skipped.
  This matches the repository's single-transaction-per-write pattern, and the
  response makes the partial outcome explicit.
- **The review API returns the review state of a meeting's facts, but a
  meeting with no stored extraction has no reviewable facts** — there is
  nothing to review until extraction has run.
- **The export reads the durable store only.** With the in-memory backend the
  review records live inside the running process and cannot be exported; the
  script says so rather than exporting an empty file.
- **`ruff format --check` still crashes** on four files with stray lone-CR
  line endings — a pre-existing issue from Stage 36, untouched and not a CI
  gate.
- **The pre-existing flaky test** `test_real_full_stack_tenant_acceptance`
  was not re-examined in this stage; it passed in the final run.
- **The review UI is not implemented** (Stage 52). The frontend contribution
  of this stage is the typed contract and the API client only.

## 14. Final Git status

`git status --short --untracked-files=all` — Stage 51 entries:

```
 M .env.example
 M AGENTS.md
 M app/api/auth.py
 M app/api/reviews.py            (new)
 M app/auth/models.py
 M app/core/config.py
 M app/main.py
 M app/models/review.py          (new)
 M app/persistence/sqlite_store.py
 M app/repositories/review_repository.py        (new)
 M app/repositories/scoped_repositories.py
 M app/repositories/sqlite_review_repository.py (new)
 M app/schemas/review.py          (new)
 M app/services/effective_facts_service.py      (new)
 M app/services/review_service.py               (new)
 M scripts/export_corrections.py                (new)
 M tests/test_evidence_grounding.py
 M tests/test_frontend_contracts.py
 M tests/test_stage_24_security.py
 M tests/test_stage_34_part_e.py
 M frontend/src/api/reviews.ts     (new)
 M frontend/src/types/review.ts    (new)
 M tests/test_fact_review.py       (new)
 M tests/test_fact_review_export.py (new)
 M tests/test_fact_review_migration.py (new)
?? STAGE_51_FINAL_REPORT.md
```

`git diff --stat` — the whole worktree (Stages 35.5 → 51, all preserved):

```
 88 files changed, 1728 insertions(+), 220 deletions(-)
```

`git diff --cached --stat` — **empty** (nothing staged).

Whole-worktree counters: **88 modified, 28 untracked, 0 staged**.

HEAD remains `2bcccd4073d411e0c72629d2daf4469f6d70fde6`. Nothing was
staged, committed, pushed, tagged, deployed, reset, restored, stashed, or
cleaned. No Stage 52 or later work was started.
