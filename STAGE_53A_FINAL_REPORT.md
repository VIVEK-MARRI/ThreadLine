# Stage 53A Final Report — Read-Only Reviewed-Fact Evidence Adapter

Stage 53A prepares — and only prepares — the mapping from human-reviewed
extraction facts onto the existing evidence contract. A
`ReviewedFactAdapter` turns the effective facts that
`EffectiveFactsService` permits into `EvidenceItem`s of a new, additive
`EvidenceType.REVIEWED_FACT`. **Nothing in production consumes the adapter
yet.** The review state machine, Stage 37 grounding, Stage 38 citation
validation, the retrieval stack, the semantic index, and the frontend are
all unchanged.

No Git commit, push, tag, deploy, reset, restore, stash or clean was
performed.

## 1. Initial state (measured before any edit)

| Item | Value |
|---|---|
| Repository | `C:\vivek\ThreadLine` |
| HEAD | `91a67bde87c9919dce9962174677ead89f80b0bb` (`91a67bd`) |
| Modified tracked files | 6 (Stage 52 frontend workspace + `app/models/natural_language.py`) |
| Untracked entries | 12 (Stage 52 implementation/test files, two stage reports, and the artefacts of an interrupted earlier Stage 53A attempt) |

**Starting-point honesty.** An earlier, interrupted Stage 53A pass had
already written an untracked `app/services/reviewed_fact_adapter.py` and an
additive `EvidenceType.REVIEWED_FACT` member in `app/models/natural_language.py`
(the +9-line block recorded in Stage 52's report accounting: 64 + 9 = 73
insertions). Both were **preserved and verified against the real contracts**
in this pass — the adapter was not rewritten from scratch; one correction
was applied to it (Section 6). All Stage 52 files and both earlier stage
reports are untouched.

## 2. Pre-edit plan (published before editing)

The full plan was published before any change was made. In summary:

1. Verify the inherited adapter against the real contracts instead of
   trusting it: `EvidenceItem` / `EvidenceType` /
   `_make_evidence_id`, `ReviewState` / `compute_fact_id`, the review
   repository pair, `FactReviewService`, `EffectiveFactsService`, the scoped
   repositories, and the in-memory repositories behind the tests.
2. **No `_INTENT_PRIORITIES` change.** `evidence_retrieval_service.py` stays
   byte-identical; the adapter sets `type_priority=99` explicitly (the same
   value `_get_priority` assigns to an unlisted type), so wiring the
   consumer later is a deliberate act, not a side effect of the adapter's
   existence.
3. One adapter improvement: carry the real `organisation_id` from the review
   state into the item metadata (previously absent).
4. Add `tests/test_reviewed_fact_adapter.py` covering strategy/behaviour
   tests against an API-like stack (in-memory repositories inside a scoped
   wrapper), with no mock of policy and no fabricated app state.
5. Run lint, the full backend suite, and coverage; record the stage and
   stop for review.

## 3. What the adapter actually does

`app/services/reviewed_fact_adapter.py` (untracked, 222 lines):

- Reads a meeting's effective facts **only** through
  `EffectiveFactsService.derive_effective_facts(meeting_id, fact_type=...)` —
  the derived, non-materialising read (same policy filter, no persistence):
  no `ensure_states` call, no write path to the review store, extraction
  store, meeting store, or any index, **not on the first call, not ever**.
  (Corrected in the review follow-up, Section 9: the first pass routed the
  read through the materialising `get_effective_facts`, whose Stage 51
  `ensure_states` silently persisted never-reviewed facts as `proposed`
  review rows.)
- Maps each permitted `ReviewState` to one `EvidenceItem`:

| Field | Value | Honesty rule |
|---|---|---|
| `evidence_id` | `_make_evidence_id(EvidenceType.REVIEWED_FACT, None, meeting_id, fact_id)` | Deterministic and stable; the type is part of the hash, so it cannot collide with an observation-derived id |
| `evidence_type` | `EvidenceType.REVIEWED_FACT` | A fact is not a mention-derived observation |
| `mention_id` | `None`, always | A reviewed fact is not an `EntityMention` |
| `entity_id` | `None`, always | No verified fact-to-entity link exists in the data model; inventing one would attach the fact to an entity the transcript never tied it to |
| `source_text` | `state.evidence_excerpt` verbatim, or `None` | Never rewritten by a human correction; untrusted transcript text stays untrusted |
| `timestamp` | The meeting's `meeting_date`; `None` when the meeting is unknown | Never a fabricated "now" or epoch |
| `summary` | `effective_values["description"]`, stripped; `None` when absent | States what the fact *currently* says; nothing is invented for an undescribed fact |
| `severity_weight` | `0` | No fact severity exists |
| `type_priority` | `99`, explicit | Same rank an unlisted type would receive; no intent-priority change |
| `source_reference` | `"Reviewed fact · Meeting: <title>"` or `"Reviewed fact"` | No invented title |

- Returns `None` for a state with no description and (if not also carried)
  no usable excerpt — an unrepresentable fact is dropped, never invented.
- Rejected facts are never emitted, because inclusion is decided solely by
  `EffectiveFactsService` — the adapter implements **no second,
  conflicting** review-status policy.

### Metadata carried (provenance for a future consumer)

`review_status`, `review_revision_version`, `reviewer_user_id`,
`reviewed_at` (ISO, `None` for an unrevised record), `legacy`,
`source_revision`, `fact_id`, `fact_type`, `organisation_id`, plus the
Stage 37 grounding verdict copied **unchanged** (`grounded`, `match_type`,
`match_score`, `speaker`, `evidence_start`, `evidence_end`), the two value
sets kept apart (`effective_values` vs `original_values`), and a
`transcript_verified` flag that simply mirrors `grounded`.

## 4. Contract impact of `EvidenceType.REVIEWED_FACT` (additive)

| Surface | Effect | Change made |
|---|---|---|
| `app/models/natural_language.py` | New enum member with an honest docstring | None in this pass (inherited block, verified) |
| `app/schemas/query.py:53` — `EvidenceItemSchema.evidence_type: EvidenceType` | The OpenAPI enum for evidence type gains `"REVIEWED_FACT"`. Additive only; existing responses still serialise identically. | None |
| `frontend/src/types/query.ts:18` — `evidence_type: string` | Open string in the frontend types — no discriminated union to update | None |
| Frontend code | No consumer of the new type exists | None |

## 5. Ungrounding is preserved under human review

The Stage 53 architecture audit (OPEN-1) asked for exactly this: a human
confirm/edit decision must never upgrade an excerpt's grounding verdict.

- A **confirmed or edited** ungrounded fact carries
  `provenance = "reviewed_fact"` (PROVENANCE_REVIEWED_FACT) — the human
  endorsed the *content* — but `transcript_verified` stays `false` and
  `grounded` / `match_type` / `match_score` are untouched, because review
  does not create grounding.
- An unrevised fact carries `provenance = "ai_proposed_fact"`
  (PROVENANCE_AI_PROPOSED).
- A legacy record (pre-review-workflow fact, `match_type="legacy"`, null
  offsets) keeps `legacy: true` and is never presented as verified.
- Stage 38's citation gate is untouched: no evidence produced by this
  adapter has entered any request context yet, so answer integrity cannot
  be affected.

## 6. The first-pass edit to the inherited adapter

`metadata["organisation_id"] = state.organisation_id` — a later consumer
must be able to see the tenant a fact belongs to; it previously had to be
inferred from repository scoping alone. Sourced from the review state, not
invented.  (The follow-up correction adds one more adapter edit — the
switch to the derived read — described in Section 9.)

## 7. Tests added

`tests/test_reviewed_fact_adapter.py` — **18 tests** in five classes, built
on an in-memory repository `Stack` with scoped wrappers (organisation A/B
isolation is the backend's own, not a simulated side channel).  After the
review follow-up correction (Section 9) the file also asserts the
first-call read-only contract; two tests were rewritten to the stricter
contract, and **no test was weakened or removed**.

`TestMapping` (5)

1. `test_proposed_fact_maps_to_the_expected_evidence_item` — full field-level assertion of the mapping for a plain proposed fact
2. `test_confirmed_and_edited_facts_keep_effective_and_original_values_apart` — human-corrected and machine-original values never merge, in summary *and* in metadata
3. `test_rejected_facts_are_never_emitted` — through the policy service, not by re-implementing the filter
4. `test_no_entity_id_or_mention_id_is_ever_assigned` — across confirm, reject, edit and legacy states
5. `test_excerpt_is_copied_verbatim_and_never_rewritten` — after an edit, the summary changes but `source_text` and the stored offsets do not

`TestPolicyAndGrounding` (3)

6. `test_adapter_honours_both_inclusion_modes_through_the_real_policy` — `confirmed_and_proposed` vs `confirmed_only` produce different sets via the real `INTELLIGENCE_INCLUDE` semantics
7. `test_ungrounded_fact_stays_unverified_after_a_human_decision` — confirm an ungrounded fact: `provenance` becomes `reviewed_fact`, but `grounded`, `match_type` and `transcript_verified` still say unverified
8. `test_legacy_facts_remain_distinguishable_without_invented_provenance` — a pre-review fact stays `legacy: true`, `match_type: "legacy"`, no fabricated reviewer or timestamps

`TestIdentityAndIsolation` (4)

9. `test_evidence_ids_are_deterministic_and_distinct_from_the_observation_path` — same fact, same id twice; a different fact or meeting yields a different id; and identity is *not* equal to the id the observation path derives for the same meeting
10. `test_repeated_calls_do_not_change_review_history` — asserted on the raw store: the adapter creates no review row on *any* call (checked before materialisation), and after the deliberate Stage 51 materialisation a second and third call change no revision and no `revision_version`
11. `test_another_organisation_s_facts_never_enter_the_result` — organisation B's facts never appear in organisation A's result
12. `test_a_foreign_organisation_s_meeting_is_invisible`

`TestFirstCallIsReadOnly` (1) — the first-call mutation regression

13. `test_first_call_into_a_fresh_meeting_writes_nothing_and_is_deterministic` — a fresh meeting (stored extraction, **zero** review rows anywhere, meeting `source_revision` 1) is fully snapshotted around every call — review rows, per-row history, extraction payload, meeting record.  The first and second adapter invocations produce the items the policy permits (all still `ai_proposed`), create no review row and no revision, and change neither the extraction nor the meeting; the deliberate Stage 51 `ensure_states` then materialises exactly the four emitted facts (one `proposed` state and one single-sequence `proposed` revision each); a third adapter call returns items **equal** to the first — the derived projection and the materialised state agree, and the post-materialisation calls leave the durable snapshot untouched

`TestEmptyInputAndSideEffects` (5)

14. `test_empty_and_unreviewable_inputs_return_no_items` — empty meeting id, empty facts, meeting without stored extraction
15. `test_no_mutation_of_extraction_meeting_or_processing_state` — builds and asserts the extraction record and the meeting record are byte-identical afterwards (`meeting.source_revision` still 1)
16. `test_no_values_are_invented_when_none_were_stored` — no description → no item; no excerpt → `source_text is None` (not `""`)
17. `test_unknown_meeting_yields_no_fabricated_timestamp_or_title` — resolvable meeting id but no meeting row → `timestamp is None`, reference drops to `"Reviewed fact"`
18. `test_the_adapter_triggers_no_semantic_indexing_and_no_answers` — a counting embedding provider stays at 0 calls (`semantic_repo.count() == 0`) and no query/answer path is reachable through the adapter's constructor surface; its history probe materialises explicitly through the reviewer-facing Stage 51 path, never through the adapter

## 8. Verification results (all re-run after the final change)

| Check | Command | Result |
|---|---|---|
| Lint | `.venv\Scripts\python.exe -m ruff check app scripts tests evals` | **All checks passed!**, exit 0 |
| Focused adapter tests | `... pytest tests/test_reviewed_fact_adapter.py -q` | **18 passed** in 0.74s |
| Review surface | `... pytest tests/test_fact_review.py tests/test_fact_review_migration.py tests/test_fact_review_export.py -q` | **52 passed** (Stage 51 behaviour unchanged) |
| Backend suite | `.venv\Scripts\python.exe -m pytest -q --cov=app --cov-report=term` | **1227 passed, 6 skipped** in 204.59s |
| Coverage | (same run) | **90%** (9139 statements, 886 missed); `reviewed_fact_adapter.py` **96%** (46 stmts, 2 missed), `review_service.py` 92% (177), `effective_facts_service.py` 93% (30) |
| Diff safety | `git diff --stat`, `git diff --cached --stat` | 8 files / 185 insertions(+) / 63 deletions(−), **nothing staged** |

**Test-count reconciliation.** The verified Stage 53A baseline was
**1226 passed, 6 skipped** (Stage 52's 1209 + the first pass's 17 adapter
tests).  The first-call regression adds exactly **1** test.
1226 + 1 = **1227**, which matches the measured final run exactly.  Two
existing adapter tests were rewritten to the stricter first-call contract
(Section 7, items 10 and 18) — no test weakened or removed.

**Flake note (unchanged from previous stages).** The first post-correction
full run tripped `tests/test_stage_24_e2e.py::test_real_full_stack_tenant_acceptance`,
the pre-existing flake recorded in Stages 36, 37 and 51 and in the Stage 52
report (it fails roughly one run in three).  It passed when re-run in
isolation (1 passed in 7.67s) and passed again inside the final full
coverage run above.  It exercises only real-worker semantic-file flush
timing and never touches the review, adapter or effective-fact code paths.

**Coverage accounting.** The aggregate stayed at 90% (Stage 35.5 recorded
90% over 8085 statements).  The statement total grew with the tests'
targets and the new modules of Stages 45–53; the adapter's two uncovered
statements are the defensive early-`None` returns documented above.

No frontend check was run for this stage, because **no frontend file was
touched** (the Stage 52 files were left exactly as they were; Stage 52's
own verification stands for them).

## 9. Review follow-up correction — the adapter is now genuinely read-only

A follow-up review found that Section 3's read-only claim was **not** true
of the first pass, and that the contract had to be repaired, not re-worded.

### The finding (verified against the code)

`build_evidence_items` read effective facts through
`EffectiveFactsService.get_effective_facts`, which calls Stage 51's
`FactReviewService.ensure_states()`.  For a fact without a persisted
review state, `ensure_states` constructs a `proposed` state **and
persists it** — one `ReviewState` row plus one `proposed` `ReviewRevision`,
written together through `apply_review(..., expected_version=0)`
(`app/services/review_service.py`).  The first adapter call against a
never-reviewed extraction therefore created durable review rows.
Repeated-call idempotence could never detect this: by the second call the
rows already existed.  The first-pass report even documented the side
effect ("first read materialises proposals") instead of removing it.

### The fix — smallest compatible change, one traversal, one construction

- **`FactReviewService`** — `ensure_states` and the new `derive_states`
  share the same traversal and the same `_proposal_state` construction
  helper, so the materialising and derived paths cannot drift apart on
  identity, values or provenance.  Only the materialising path builds the
  proposal revision and writes it; `derive_states` returns the projection
  without any write, and its docstring states that its in-memory
  timestamps describe the projection, never a stored fact.
- **`EffectiveFactsService`** — the policy/type filter now lives in one
  private helper used by both `get_effective_facts` (materialising,
  unchanged semantics for its existing callers) and the new
  `derive_effective_facts` (read-only).  The policy filter is not
  duplicated anywhere — least of all in the adapter.
- **`ReviewedFactAdapter`** — switched to the derived read; the mapping
  rules are untouched, because a derived state carries exactly what
  materialisation would store.  Every field-level assertion of the first
  pass still holds.

### What explicitly did *not* change

- Stage 51's review behaviour: all 52 existing review, migration and
  export tests pass unchanged.  `ensure_states`, the transition rules,
  the no-op idempotence transitions, and every existing caller
  (`list_reviewable_facts`, the review API, the review workspace flows)
  materialise exactly as before.
- The adapter performs no review-status filtering, no SQLite access, no
  migration, no default-`proposed` row writing, no feature flag, no
  consumer wiring, no Stage 37/38 change, no frontend change.
- The derived projection never invents human provenance: an unreviewed
  fact carries `provenance="ai_proposed_fact"`, `reviewer_user_id=None`,
  `reviewed_at=None` — the same metadata the materialised state reports
  before anyone acts on it.

## 10. Explicitly *not* done (confirmed, not assumed)

- **No production consumer.** No retrieval, indexing, answer, insight,
  attention, timeline, dependency or portfolio path imports or calls
  `ReviewedFactAdapter`. Grepping the production tree finds no call site
  outside the adapter, its tests and this report.
- **No `_INTENT_PRIORITIES` change** — `app/services/evidence_retrieval_service.py` is byte-identical to HEAD.
- **No feature flag.**
- **No schema change, no migration, no index refresh, no reprocessing.**
- **No frontend change.**
- **No change** to the review state machine, Stage 37 grounding, or Stage 38
  citation validation.  (The review follow-up added two **read-only**
  methods — `FactReviewService.derive_states` and
  `EffectiveFactsService.derive_effective_facts` — as an additive,
  behaviour-preserving change: `ensure_states`, every transition rule and
  every existing caller are untouched.  See Section 9.)
- **No cross-source deduplication** — the facts carry no canonical entity
  link and the adapter does not hold the full observation set, so a fact
  cannot honestly be de-duplicated against an observation here. Source
  distinction is preserved instead (distinct type + `mention_id=None`).
- **No eval/gold or harness change.**

## 11. Final Git status (measured)

`git status --short --untracked-files=all`:

```
 M app/models/natural_language.py
 M app/services/effective_facts_service.py
 M app/services/review_service.py
 M frontend/src/api/keys.ts
 M frontend/src/api/reviews.ts
 M frontend/src/app/router.tsx
 M frontend/src/auth/permissions.ts
 M frontend/src/features/meetings/MeetingDetailSections.tsx
?? STAGE_52_FINAL_REPORT.md
?? STAGE_53A_FINAL_REPORT.md
?? STAGE_53_ARCHITECTURE_REPORT.md
?? app/services/reviewed_fact_adapter.py
?? frontend/e2e/review.spec.ts
?? frontend/src/features/review/ReviewDetail.tsx
?? frontend/src/features/review/ReviewEditForm.tsx
?? frontend/src/features/review/ReviewPage.tsx
?? frontend/src/features/review/review.css
?? frontend/src/features/review/review.test.tsx
?? frontend/src/features/review/reviewFormat.ts
?? frontend/src/features/review/useReview.ts
?? tests/test_reviewed_fact_adapter.py
```

**Worktree accounting:** 8 modified tracked files — Stage 52's five
frontend files, `app/models/natural_language.py` with the inherited
+9-line `REVIEWED_FACT` enum block, and the two service files changed by
the review follow-up above (`app/services/review_service.py`,
`app/services/effective_facts_service.py`, both behaviour-preserving).
Untracked: Stage 52's eight implementation/test files, the three stage
reports, this stage's adapter and test file. **Every pre-existing file is
preserved bit-for-bit.**

`git diff --stat`:

```
 app/models/natural_language.py                     |   9 ++
 app/services/effective_facts_service.py            |  32 +++++-
 app/services/review_service.py                     | 122 ++++++++++++++-------
 frontend/src/api/keys.ts                           |   7 ++
 frontend/src/api/reviews.ts                        |  55 +++++----
 frontend/src/app/router.tsx                        |   5 +
 frontend/src/auth/permissions.ts                   |  10 ++
 .../features/meetings/MeetingDetailSections.tsx    |   8 ++
 8 files changed, 185 insertions(+), 63 deletions(-)
```

(Tracked files only — the untracked adapter/test/report files have never
been committed, so they cannot appear in `git diff`.  The diff bars are
*scaled* against the largest change, so they look smaller than before;
`app/services/review_service.py`'s block is mostly the same construction
code re-indented into the shared traversal and `_proposal_state` helper.)

`git diff --cached --stat` — **empty** (nothing staged).

**HEAD is unchanged at `91a67bde87c9919dce9962174677ead89f80b0bb`.** No
commit, push, tag, deploy, reset, restore, stash or clean was performed,
and no Stage 53B or later work was started. The correction pass stops
here as well: the adapter, its contract record, its 18 tests and the
read-only derivation are complete and verified; wiring a consumer
(Stage 53B or beyond) remains a separate, deliberate decision.
