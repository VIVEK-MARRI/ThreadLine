# Stage 53B Audit Follow-up — End-to-End Remediation Pass

## 1. Git state record

### 1.1 Initial state (recorded before any edit)

- Branch: `main`; HEAD `c43d1673b4a2272b23e1feab1f607bc5810e3c65`
  (`c43d167`, "Stages 52-53B: fact review workspace, reviewed-fact evidence
  adapter and feature-flagged semantic index integration"), pushed to
  `origin/main` earlier in this session at the user's request.
- `git status --porcelain`: completely clean (no modified, staged, untracked
  or ignored-dirty entries).
- No unpushed commits; `origin/main` equal to HEAD.

### 1.2 Final state (as of this report)

- Branch: `main`; HEAD unchanged: `c43d1673b4a2272b23e1feab1f607bc5810e3c65`.
- `git status --porcelain`: 17 modified files, all *unstaged*
  (` M ...` prefix only; **nothing staged**), plus one untracked file —
  this report itself (`STAGE_53B_AUDIT_FOLLOWUP.md`).
- Nothing committed, pushed, tagged, reset, restored, stashed, or cleaned.
- `git diff --stat` summary: 17 files changed, 1792 insertions(+),
  122 deletions(-).
- The complete file list is in section 5.

## 2. What this pass was

An independent source review of the Stage 52/53/53A/53B work raised five
findings. This pass remediated all five end to end (service, schema, API,
repository, frontend, operational documentation) and added the tests that
guarantee each correction, without weakening any existing test, without
changing the `REVIEWED_FACTS_IN_INTELLIGENCE` default (still `off`), without
touching evaluation gold data, and without starting Stage 53C.

## 3. Findings, decisions, and limitations (each: claim, decision, limitation — tests in section 4)

### Finding 1 — Client-version concurrency (stale writes)

Claim. The Stage 52 API offered no optimistic-concurrency guard; two
reviewers (or two tabs of one reviewer) both reading version N could both
decide the fact, and the later call silently overwrote the earlier one. Only
the internal CAS (`expected_version`) existed, and the API passed no version.

Decision. The version gate is enforced at **three layers**:

1. **Schema** — `ReviewConfirmRequest` / `ReviewRejectRequest` /
   `ReviewEditRequest` now carry a required `expected_revision_version`
   (int, ge=1) via `ReviewConcurrencyMixin`; a request without it is a 422.
   Acceptance decision: HTTP callers *must* state the version they decided
   on; internal service callers keep the parameter optional so programmatic
   flows are not churned.
2. **Service** — `confirm` / `reject` / `edit` accept
   `expected_revision_version` and check it **before** the idempotence
   shortcuts through `_assert_expected_version`. This is the ordering
   nuance the review called out: without it, a stale re-confirm of an
   already-confirmed fact would "pass" as idempotent, and a stale confirm
   could ride an earlier no-op; both are now refused. `bulk_confirm`
   requires `expected_versions: dict[fact_id → int]` and *skips* a fact
   whose supplied version is missing (explicit reason: "no expected
   revision version was supplied for this fact") or stale (explicit reason
   naming the stale write) — a stale item is never confirmed silently. The
   repository-level CAS (`apply_review(expected_version=...)`) remains the
   second guard behind the service check.
3. **API** — every decision endpoint requires the versioned body and maps
   `ReviewConflictError` to 409.

Frontend. `frontend/src/api/reviews.ts` sends `expectedRevisionVersion` on
confirm/reject/edit and `expectedVersions` on bulk; `useReview.ts` hooks
thread the loaded version; `ReviewPage.tsx` reads it from the fact detail
(`revision_version`) at click time and builds the bulk map from the loaded
queue rows. The 409 stale-write UX (refetch + explanation) already existed
from Stage 52; it now triggers where the guard actually fires.

Limitations. For an idempotent repeat by the *same* client that already got
its confirmed view refreshed, the flow now requires re-reading the new
version first (one extra GET per stale attempt) — this is the point, not
accidental overhead. A client that *ignores* 422/409 cannot corrupt the DB;
the repository CAS guarantees that even without the service check.

### Finding 2 — Effective structured values invisible

Claim. The representation/context carried only the effective description
(and value labels); a corrected `owner`/`deadline`/`severity` never changed
the representation fingerprint — the embedding stayed stale and the context
could not show the correction.

Decision.
- `SemanticEvidenceRetrievalService._make_evidence_representation` appends
  `_reviewed_fact_structured_suffix(item)` to the **REVIEWED_FACT branch
  only**: `owner=… | deadline=… | severity=…` from metadata
  `effective_values`, only for fields the fact's type actually carries
  (`effective_values` never contains fields the type does not have), with an
  explicit `(none)` for an explicitly-null value. Observation-derived
  representations are byte-identical to before (no version bump needed; an
  existing observation corpus keeps its hashes and embeddings).
- `EvidenceContextBuilder._format_reviewed_fact` adds `Owner:` /
  `Deadline:` / `Severity:` effective lines plus `Original Extracted
  <Field>:` lines only where the machine's original differs from the human's
  effective value. These are corrected assertion values, not transcript
  text — they are never quoted as the excerpt.
- Because the fingerprint changes, the existing change-detection mechanism
  re-embeds exactly the affected record; a stale record whose hash no longer
  matches is already excluded by the Stage 53A resolver.

Limitations. The quality of these labels depends on the extraction having
*original* structured values; facts whose type lacked owner/deadline/severity
at extraction time show no suffix field at all — by design.

### Finding 3 — Progressive backfill pagination

Claim. The earlier endpoint already bounded each request: an
organisation-level pass had a per-request `limit` (1–1000, default 100).
The defect was the absence of a continuation cursor: repeated
organisation-level calls each restarted from the newest meetings and
revisited them instead of progressively reaching older ones. The page was
bounded; the pagination was incomplete.

Decision. Meetings page through the repository in the deterministic
newest-first `(meeting_date, meeting_id)` keyset order:
- `AbstractMeetingRepository.list_meetings` (in-memory and SQLite, plus the
  tenant-scoped wrapper) gained `before_date: str | None` /
  `before_id: str | None`. Both are compared as ISO strings (SQLite stores
  `meeting_date` as ISO text); the same-date tie case is keyed by meeting_id
  ascending, so the cursor's `(date, id)` pair resumes strictly past the
  last page's last meeting without re-parsing dates.
- The cursor token: urlsafe-base64-encoded JSON `{"d": <iso date>, "i":
  <meeting_id>}`. A malformed token (bad base64/data, wrong shape, wrong
  types, unparseable date) raises `ValueError`, which the API maps to HTTP
  400 — never a silent restart of the pass from the newest meeting. (A
  note: implementing with `base64.b64decode(..., altchars=b"-_",
  validate=True)`, because `urlsafe_b64decode` has no `validate` kwarg.)
- `sync_organisation(limit, cursor)` fetches `limit + 1` to detect "more",
  returns `ReviewedFactOrganisationSync(results=[…], next_cursor=…)`
  (previously a bare list), and encodes the last page's last meeting as the
  continuation. `next_cursor` absent ⇒ the oldest meeting was reached.
- `ReviewSyncRequest` gained `cursor`; `ReviewSyncResponse` gained
  `next_cursor`; the sync endpoint passes the cursor through. No
  re-extraction, no job scheduling, and no meeting termination on the
  reconciliation pass — reading meetings is exactly what it was before.

Limitations. Pages are newest-first; a pagination client running a slow
pass while new meetings arrive will revisit nothing older than the cursor —
correctly. A meeting inserted *between* pages with a newer date than the
cursor is picked up on the *next* fresh pass, not the current one; this is
normal keyset semantics.

### Finding 4 — Operational gaps (sync counts, cross-model cleanup, docs)

Claim. The review raised an operational triple: (a) the sync reporting
must be provably accurate about what a pass did and did not write,
(b) records left under a replaced embedding-model / representation-version
key accumulate forever because cleanup only discovers the active key, and
(c) `.env.example` did not document `REVIEWED_FACTS_IN_INTELLIGENCE`
and what flipping it does.

Decision.
- **Repeated sync counts, counted honestly.** `ReviewedFactSyncResult` now
  carries `inserted` / `updated` / `unchanged` / `removed` / `failed` /
  `errors`, with `indexed` = inserted + updated (true "index writes") and a
  `changed` property for the pipeline's post-commit hook. Counting is
  honest-by-comparison: `before = get_by_composite_key(...)` is prefetched
  before `index_evidence`; a record whose hash, source_revision and
  indexed_at are identical afterwards counts as `unchanged` and claims **no
  write** — so a no-op second pass reports `unchanged == N, indexed == 0`,
  and the "changes made" language in the API response now matches the
  number of *durable writes* that actually happened. A revision-advance
  write (same embedding, newer source revision) still counts as an update
  — it is a write.
- **Cross-model / cross-version cleanup.** Cleanup discovery spans **every**
  embedding model and representation version: `_reviewed_fact_records`
  fetches all reviewed-fact records (tenant-scoped, one meeting) via
  `list_all()` instead of only the active key. A record is deleted when its
  fact is no longer permitted **or** when it sits under an inactive
  model/version key of a fact *that is still permitted*. `delete_by_evidence_id` deletes across all model keys, so a replaced model never
  leaves duplicates behind. Observation records (recognition via the adapter's
  `REVIEWED_FACT_SOURCE_PREFIX` marker on `source_reference`) and other
  organisations' records are never touched — separately guarded by
  existing tests and new tests here.
- **`.env.example` documents `REVIEWED_FACTS_IN_INTELLIGENCE=off`** with
  the warning about what turns on when flipped: `confirmed_and_proposed`
  facts included and embedded (rejected/rights-reserved priorities stay
  excluded by policy).

Limitations. Removal failure counts as `failed` (with the error type
recorded) and does not abort the pass; an environment that repeatedly fails
deletes will accumulate records until this is addressed — surfaced in the
reports rather than hidden.

### Finding 5 — Ranking guarantee, now actually guaranteed end to end

Claim. The Stage 53B report stated "a reviewed fact never displaces
observation evidence", yet implementation truncated candidates by
similarity before applying the priority rule — with enough
reviewed facts the observation could be dropped before the priority rule
ever saw it.

Decision. `search_persisted` now ends with
`SemanticEvidenceRetrievalService._select_candidates(matches, top_k)`:
Matched **observation candidates first** (similarity DESC, evidence_id ASC
breaks ties), then reviewed-fact candidates (same ordering), truncated at
`top_k`. A single observation therefore survives any pressure of
processed-fact candidates; reviewed-fact-only corpora are unchanged. The
rule strengthens - not replaces - the existing behaviour: evidence ordering
values observation candidates strictly before reviewed-fact ones after
selection. For corpora without reviewed-fact records (flag off) the
selection is byte-identical to the previous behaviour.

Limitations. An organisation that *never* wrote observation-derived
corpus (all meetings private, no intelligence use case) keeps its behaviour;
the guarantee holds where both kinds coexist.

## 4. Verification

Environment: Windows, repository venv (Python 3.13.5), Node 22.

| Check | Command | Result |
|---|---|---|
| Backend full suite | `.venv\Scripts\python.exe -m pytest -q --cov=app --cov-report=term` | **1291 passed, 6 skipped** (1265 passed at `c43d167` + the 26 new tests added in this pass) |
| Backend coverage | same run | **90%** (9562 statements, 920 missed); `app/services/reviewed_fact_index_service.py` at 82% |
| Lint | `.venv\Scripts\python.exe -m ruff check app scripts tests evals` | **All checks passed!** |
| Frontend typecheck | `cd frontend && npx tsc --noEmit` | **clean, exit 0** |
| Frontend unit tests | `cd frontend && vitest run` | **243 passed (27 files)** — the 240-test pre-change suite plus 3 new contract tests |
| Frontend review module alone | `npx vitest run src/features/review` | 20 passed (17 → 20 with the 3 new tests) |
| Frontend build | `cd frontend && npm run build` | **clean, exit 0** |
| Browser E2E | `cd frontend && npm run test:e2e` | **53 passed** (Chromium) — matches baseline count |

Per-finding test coverage (all new unless the line changed):

- **Finding 1** (`tests/test_fact_review.py`, class `TestClientVersionConcurrency`):
  1. service-level two-client N → N+1 refusal (ReviewConflictError without
     the HTTP layer);
  2. a stale confirmation can never reverse a newer rejection (409, status
     stays rejected, version stays N+1, history only 2 entries);
  3. a stale confirm of an already-confirmed fact is also refused (409) —
     the idempotence-shortcut loophole is closed;
  4. a stale edit can never overwrite a second client's corrected
     description/owner (409, edited values win);
  5. a stale rejection cannot reverse a newer confirmation;
  6. bulk confirm: a fact a second client just rejected is **skipped with
     an explicit stale-write reason**, never confirmed silently;
  7. a bulk request *without* a version for a selected fact is explicitly
     skipped with the "no expected revision version" reason, and the fact
     stays PROPOSED;
  8. a request body missing `expected_revision_version` is a 422 and
     touches nothing;
  plus the API/frontend contract shape is kept green in
  `tests/test_frontend_contracts.py` (body now sends the version).
- **Finding 2** (`tests/test_reviewed_fact_index.py`, class
  `TestEffectiveStructuredValues`): representation carries
  `owner=Ravi | deadline=Friday` for a task and `severity=(none)` for a
  risk; an issue (no structured fields) shows no suffix; observation
  representations carry no structured/provenance suffix; owner/deadline and
  severity-only edits each change the stored fingerprint and re-embed
  exactly one record; corrected values reach the persisted representation
  (hash equality against the record) and are readable during retrieval; the
  answer context shows `Owner: Priya`, `Original Extracted Owner: Ravi`,
  `Deadline: Friday` and no fabricated "Original Extracted Deadline"; and
  the full natural-language path carries the severity correction into the
  answer context.
- **Finding 3** (`TestOrganisationBackfillPagination` + new API tests):
  service-level keyset: 7 meetings including a same-date tie pair, limit 3
  → 3 pages in exact deterministic order, every meeting covered exactly
  once, `next_cursor` absent at the end, no re-extraction and nothing
  scheduled; `ValueError` for a malformed cursor. API: `POST
  /api/v1/reviews/sync` with `{"limit": 1}` pages three meetings
  progressively across three calls with no duplicates, a malformed cursor
  is a 400, and repeated whole-organisation calls report honest counts
  (first pass `inserted == 4`, second pass `unchanged == 4` /
  `indexed == 0`, mirrored per meeting in `details[]`).
- **Finding 4** (`TestCrossModelCleanup` + reused no-op-count tests):
  duplicates under a replaced model key (`fake` active, `fake-v1` stale)
  are removed in one pass; removed (rejected) facts are removed under both
  keys — the issue's `evidence_id` disappears with ≥1 removal counted;
  observation records plus other tenants' records (`org-b`, `fake-v1`) are
  never destroyed; sync runs after commits without any new writes
  (embedding-call counter unchanged across a no-op second sync — asserted
  in the idempotence test). The changed-count contract is exercised
  endpoint-level through the correct per-meeting schema fields
  (`details[].unchanged` and `details[].indexed`) and by the update from
  corrected values reaching retrieval.
- **Finding 5** (`TestCandidateSelectionThroughRetrieval`): one observation
  plus six reviewed-fact records indexed through the real services with a
  similarity order that challenges the rule — every reviewed fact (down to
  0.74 similarity) outranks the observation (0.30): with `top_k=3`
  `search_persisted` keeps the observation inside the reserved set (the two
  highest-ranked reviewed facts join it, and the context ranks the
  observation before them); and **the real hybrid retrieval path**
  (`HybridEvidenceRetrievalService.retrieve_evidence` with
  `max_items=3`, the real semantic rehydration corpus provider + real
  resolver protocol) delivers the same guarantee through retrieval, with
  the observation first in answer-context order — the observation is not
  squeezed out by processed candidates, in test-level conditions where
  it would previously have lost.

Frontend unit tests carry the contract too
(`frontend/src/features/review/review.test.tsx`): three new tests assert
`expected_revision_version: 7` (from a detail with revision_version 7 — the
value must come from the loaded fact, not a default) on confirm, reject and
edit; the partial-bulk test now asserts `expected_versions: {"fact-1": 1}`
built from the loaded queue rows.

## 5. Files changed (all unstaged; nothing staged, per the safety rules)

Backend runtime:

1. `app/schemas/review.py` — `ReviewConcurrencyMixin` (required
   `expected_revision_version`), required `expected_versions` on bulk,
   cursor field with `next_cursor` and honest per-meeting counts on
   `ReviewSyncRequest`/`ReviewSyncResponse`
2. `app/services/review_service.py` — `_assert_expected_version`; version
   kwargs on `confirm`/`reject`/`edit` (checked before idempotence
   shortcuts); `bulk_confirm(expected_versions=…)` with explicit
   missing-version/stale skips
3. `app/api/reviews.py` — required decision bodies; version propagation;
   sync endpoint with cursor (`ValueError` → 400) and forward counts
4. `app/services/reviewed_fact_index_service.py` — honest
   `ReviewedFactSyncResult` (inserted/updated/unchanged + `indexed` /
   `changed`), `ReviewedFactOrganisationSync(results, next_cursor)`, keyset
   pagination helpers (`_encode_cursor` / `_decode_cursor`), all-key
   discovery + cross-model cleanup in `_reviewed_fact_records`
5. `app/services/semantic_evidence_retrieval_service.py` —
   `_reviewed_fact_structured_suffix` + reviewed-branch representation;
   `_select_candidates` reservation rule in `search_persisted`
6. `app/services/evidence_context_builder.py` — effective +
   original structured field lines
7. `app/repositories/meeting_repository.py` — keyset `before_date` /
   `before_id` (abstract + in-memory)
8. `app/repositories/sqlite_source_repositories.py` — same keyset in SQL
9. `app/repositories/scoped_repositories.py` — scoped passthrough

Operational, frontend, tests:

10. `.env.example` — `REVIEWED_FACTS_IN_INTELLIGENCE=off` documented
11. `frontend/src/api/reviews.ts` — versioned decision + bulk payloads
12. `frontend/src/features/review/useReview.ts` — hooks thread the version
13. `frontend/src/features/review/ReviewPage.tsx` — loads version at click
    time; builds bulk `expected_versions`
14. `frontend/src/features/review/review.test.tsx` — versioned-body
    contract tests (confirm/reject/edit/bulk)
15. `tests/test_fact_review.py` — read-then-act migration for the now-
    required version; new `TestClientVersionConcurrency` (7 tests) +
    new versionless-skip test
16. `tests/test_reviewed_fact_index.py` — legacy assertions updated to the
    honest counts; new `TestEffectiveStructuredValues`,
    `TestCandidateSelectionThroughRetrieval`, `TestCrossModelCleanup`,
    `TestOrganisationBackfillPagination`, plus sync-endpoint pagination and
    accurate-count tests
17. `tests/test_frontend_contracts.py` — contract-shape test updated for
    the now-required version field

No other files were touched. Nothing staged; `git status --porcelain`
prefixes all of these with " M".

## 6. Confirmations requested by the brief

1. **Feature flag**: `REVIEWED_FACTS_IN_INTELLIGENCE` remains
   `settings.reviewed_facts_in_intelligence`, default **`off`**
   (`app/core/config.py` unchanged this pass); `.env.example` documents the
   flag and a flip warning. Nothing in this pass forces the flag on.
2. **Evaluation gold**: no files under `evals/data/gold/` (or anywhere in
   `evals/`) were touched; no gold label marked verified; the harness paths
   are untouched.
3. **No Stage 53C work**: no fact→entity linkage, no
   insights/attention/timeline/dependency/portfolio rewiring, no schema
   additions for those, nothing started or stubbed. Stage 53C belongs to a
   future, separately authorised task.

## 7. Unresolved risks and limitations worth stating

- The concurrency contract is a **breaking change** to the decision API
  (the version field is now required); any external consumer that posted
  version-less decision bodies previously now gets a 422. Within this
  repository, every consumer was migrated in this pass and the contract
  shape test enforces it.
- Bulk confirmation semantics intentionally changed from "affirm
  everything listed" to "affirm exactly what each supplied version vouches
  for"; operations that appended to bulk bodies without versions must
  migrate to the loaded-version flow (the frontend did).
- `_select_candidates` changes retrieval behaviour only in corpora that
  actually contain reviewed-fact records (impossible while the flag is
  off); the observation-only path is unchanged and covered.
- Frontend unit tests are timing-flaky under parallel load in rare runs
  (observed on this machine both with and without this pass's changes, on
  `src/test/product-shell.test.tsx` — "sets the document title" — always
  passing in isolation and on immediate re-run; no code under test was
  touched by this pass). The full suite was re-run green (243/243) after
  the final test edits; the flake is a pre-existing jsdom timing surface,
  not a contract regression.
- For meetings with no stored extraction, a reconciliation pass visits the
  meeting and reports zero-writes truths instead of failing; deliberate
  (derived-data reconciliation, honest not destructive).

## 8. Source review against the accepted contract

Each claim in section 3 corresponds one-to-one to the original review
finding:

| Finding | Remediation location | Test guarantee |
|---|---|---|
| F1 client-version concurrency | § 3 Finding 1 (schema/service/API/frontend) | 8 backend tests + 3 new frontend tests (1 updated bulk test) |
| F2 effective structured values invisible | § 3 Finding 2 (representation/context) | 6 backend tests |
| F3 progressive backfill pagination | § 3 Finding 3 (repository keyset + cursor) | 2 service tests + 3 API tests |
| F4 operational gaps (sync counts, cross-model cleanup, docs) | § 3 Finding 4 | 4 cross-model tests + honest-count endpoint test + strengthened idempotence test |
| F5 ranking guarantee in real paths | § 3 Finding 5 (`_select_candidates`) | 2 backend tests (semantic + hybrid) |

Nothing claimed in the review was left "not a problem"; nothing beyond the
five findings was changed.
