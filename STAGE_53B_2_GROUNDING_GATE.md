# Stage 53B.2 — Grounding-Gated Reviewed-Fact Eligibility (Option B)

Implementation stage. Takes the Option B recommendation of
`STAGE_53B_ACTIVATION_GATE.md` and makes it a repository fact: a reviewed
fact is eligible for intelligence output only when it passes **both**
eligibility rules — the Stage 51 review-status policy of
`EffectiveFactsService`, **and** the Stage 37 grounding verdict.

Backend safety/regression stage only. This is not an activation stage, not
an evaluation-rollout stage, and no downstream integration work is done.

## 1. Objective and standing safety constraints

The Stage 53B.1 activation-gate assessment found one real eligibility gap:
under `confirmed_and_proposed` (and even `confirmed_only`, after a human
decision) an **excerpt whose Stage 37 grounding step could not locate it in
the transcript** becomes citable evidence — the human review verdict says
nothing about whether the quotation exists in the source. Option B closes
that gap with a grounding gate rather than a policy-side status change.

Constraints carried into this stage, all still intact at the end:

- `REVIEWED_FACTS_IN_INTELLIGENCE` default stays `off`; **no new flag
  value** was added and none is here.
- No gold or eval data touched; nothing was written into `evals/`; no
  baseline was created or changed.
- No staging / committing / pushing / tagging. The pre-existing 17 modified
  files and 2 untracked stage reports from Stages 51–53B were preserved
  untouched.
- `STAGE_53B_AUDIT_FOLLOWUP.md` and `STAGE_53B_ACTIVATION_GATE.md` were
  neither overwritten nor edited.
- No schema, migration, config, logging, or frontend surface changed.

## 2. The decision: the adapter is the single authoritative gate point

Stage 53B.1's consumer trace was re-verified by reading the repositories:

| Consumer | Border | Path |
|---|---|---|
| Q&A answer path | resolver gate | `app/api/query.py` `_build_reviewed_fact_resolver` → `ReviewedFactResolver` → adapter |
| Post-commit index sync | indexer desired-set | `app/api/reviews.py` `_reconcile`, `/reviews/sync` → `ReviewedFactIndexService.sync_meeting` → adapter |
| Extraction pipeline index refresh | indexer desired-set | `MeetingPipelineOrchestrator.index_semantic_evidence` → `reviewed_fact_indexer.sync_meeting` → adapter |

Every path that can turn a reviewed fact into intelligence funnels through
`ReviewedFactAdapter.build_evidence_items`. Recording the eligibility
exclusion there therefore covers status AND grounding for every current
producer simultaneously, and any future consumer inherits both rules by
construction. `EffectiveFactsService` keeps sole ownership of the review-
status policy (its semantics are unchanged); the adapter adds the second,
orthogonal rule.

Decision immutability carries through: `ReviewState.grounded` is copied
verbatim from the extraction's evidence record at derivation time and is
never written by `FactReviewService.confirm/reject/edit` (Stage 51 rule,
existing behaviour), so a review decision cannot promote grounding.

## 3. Eligibility data flow, before and after

```
extraction fact (Evidence.grounded = Stage 37 verdict)
        │
        ▼
EffectiveFactsService.derive_effective_facts ── status policy (unchanged)
        │   states: proposed/confirmed/edited/rejected
        ▼
ReviewedFactAdapter.build_evidence_items        [Stage 53B.2 gate inserted]
        │   NEW: skip every state with grounded is not True
        ▼
    ├─ ReviewedFactIndexService  → desired set → index writes + removals
    └─ ReviewedFactResolver      → request-time rehydration (fail closed)
```

Before: `grounded=False` facts (verification status `unverified`, or legacy
rows) were emitted whenever their status was policy-included — a confirmed
ungrounded fact entered the index and the answer context.

After: such a state is skipped. Consequences:

- Index sync never inserts or updates a record for it. If a record for that
  evidence id already exists (a pre-gate record, e.g. written by an earlier
  enabled run before this change), a later `sync_meeting` removes it under
  **every** model/version key — the existing removal rule already covers
  "not in the desired set".
- Retrieval cannot serve a stale record: the resolver rehydrates through the
  same adapter, so a pre-gate record whose fact is ungrounded resolves to
  `None` and the record is excluded from semantic retrieval, hybrid
  retrieval, the fallback probe, and thereby the full question pipeline.
- The review workspace is untouched: it reads `FactReviewService` directly,
  not the adapter, so an ungrounded fact remains fully reviewable, visible
  and correctable. Grounding stays immutable under review.

The flag is the existence gate as before: with the default `off`, the
adapter is not consulted at all and behaviour is bit-identical to Stage 53B.

## 4. Files changed, and why

| File | Change | Reason |
|---|---|---|
| `app/services/reviewed_fact_adapter.py` (+41/−12) | `_is_grounding_gate_passing(state)` helper; skip in `build_evidence_items`; docstring guarantees list extended to 7 items; scope bullet and `REVIEWED_FACT_SOURCE_PREFIX` comment aligned | The gate itself. The `is True` check is strict against every non-verified shape (`unverified` match, `legacy` row, bool default `False`). |
| `app/services/meeting_pipeline_orchestrator.py` (3 lines) | comment wording only | The comment said "the facts the effective-fact policy permits"; it now also names the adapter's grounding gate. No code change. |
| `tests/test_reviewed_fact_adapter.py` (141 lines) | counts 4→3 (fixture has one ungrounded fact of four); ungrounded and legacy tests recast to exclusion tests; new pure gate unit test; verbatim-excerpt fixture given an explicit `grounded=True` | The adapter unit suite must encode the new contract: exclusion is the guarantee, and the review store still shows the ungrounded/legacy state. |
| `tests/test_reviewed_fact_index.py` | all durable-record counts 4→3 across Indexing/Invalidation/RetrievalGuard/Backfill/API tests; two context-labelling tests recast to gate-exclusion tests plus display-layer renderer tests; `_ground_the_risk` + `_pre_gate_risk_item` helpers; new `TestGroundingGate` section (13 tests) | Same fixture, different guarantee set. The unlabeled display tests had to move to the renderer layer because the adapter can no longer produce those items. |

Explicitly **not** changed (verified by reading, not assumed):
`effective_facts_service.py`, `reviewed_fact_index_service.py`,
`reviewed_fact_resolver.py`, `semantic_evidence_retrieval_service.py`,
`hybrid_evidence_retrieval_service.py`, `query_fallback.py`,
`evidence_context_builder.py`, `api/query.py`, `api/reviews.py`,
`review_service.py`, `models/review.py`, `core/config.py`, `.env.example`,
`evals/**`, everything under `frontend/`. Their docstrings use neutral
eligibility language ("currently eligible", "cannot vouch") that remains
true with the gate in place.

## 5. The guarantee-to-test map

New `TestGroundingGate` in `tests/test_reviewed_fact_index.py`, over real
services, in-memory stores and a deterministic embedding provider:

| # | Guarantee | Test |
|---|---|---|
| 1 | A grounded proposed fact (`ai_proposed_fact` provenance) stays eligible for indexing and rehydration | `test_a_grounded_proposed_fact_stays_eligible` |
| 2 | An ungrounded fact is never indexed and never items through the adapter | `test_an_ungrounded_fact_is_never_indexed_or_served` |
| 3 | Grounded confirmed/edited facts stay eligible; corrections are rehydrated with effective values | `test_grounded_confirmed_and_edited_facts_stay_eligible` |
| 4 | An ungrounded **confirmed** fact remains reviewable but has no index record | `test_an_ungrounded_confirmed_fact_stays_reviewable_but_has_no_index_record` |
| 5 | A rejected fact stays ineligible even when its verdict is `grounded=True` (the status rule alone suffices) | `test_a_rejected_fact_stays_ineligible_even_when_it_was_grounded` |
| 6 | `confirmed_only` still requires grounding; only the grounded confirmed fact survives | `test_confirmed_only_still_requires_grounding` |
| 7 | Confirm + edit of an ungrounded fact keep the verdict `False`; no record ever appears | `test_a_review_mutation_never_promotes_grounding` |
| 8 | A sync removes pre-gate records of an ungrounded fact under **every** model/version key and reports the deletions honestly | `test_a_sync_removes_pre_gate_records_of_ungrounded_facts_under_every_key` |
| 9 | Cleanup spares observation records and other tenants' records | `test_the_cleanup_spares_observations_and_foreign_tenants` |
| 10 | A stale persisted record of an ungrounded fact is never served by semantic retrieval, while the grounded facts of the identical call are served | `test_a_stale_persisted_record_of_an_ungrounded_fact_is_never_served` |
| 11 | The same holds for hybrid retrieval | `test_hybrid_retrieval_never_rehydrates_a_stale_ungrounded_record` |
| 12 | The same holds for the lexical fallback probe (both directions: the stale ungrounded record refused, the grounded fact served) | `test_the_lexical_fallback_probe_never_serves_a_stale_ungrounded_record` |
| 13 | The full query path admits the record without withholding, without abstention, and without Stage 38 citation trimming | `test_the_full_query_path_excludes_the_record_and_neither_withholds_nor_trims` |

Adapter-unit coverage of the same rule (different consumer layer,
`tests/test_reviewed_fact_adapter.py`):

- `test_the_grounding_gate_admits_only_an_explicitly_true_verdict` — the
  gate is a pure policy predicate: `True` admits; `False` and the
  legacy/unknown shape refuse.
- `test_an_ungrounded_fact_is_never_emitted_even_after_a_human_decision` —
  the emitted set excludes the fact before and after a confirm; the review
  store still shows `status=confirmed`, `grounded=False`.
- `test_a_legacy_fact_is_excluded_from_intelligence_output_and_stays_reviewable`
  — the legacy row replaces the derived proposal for its identity and is
  excluded; it remains durable, unreviewed review state.
- `TestFirstCallIsReadOnly` still proves the materialisation/review
  surface is untouched, with the adapter projection being the *grounded*
  subset (`len == 3` of `4` materialised ids).

Display-layer honesty preserved on purpose (see section 6):

- `test_the_context_renderer_still_labels_an_ungrounded_item_honestly` and
  `test_the_context_renderer_labels_a_legacy_item_as_unreviewed` — if an
  ungrounded or legacy reviewed-fact item ever reaches a context through a
  consumer outside the retrieval gate, the renderer still states
  "Review: confirmed by a human reviewer" /
  "Grounding: excerpt NOT located in the transcript (unverified)" and the
  legacy "no human decision" wording, exactly as Stage 53A/53B specified.

Updated counts across the standing suites encode the smaller default index
set (the default fixture holds exactly one ungrounded fact):

- `TestIndexing`: `indexed == len(desired) == 3`; idempotent second pass
  `unchanged == 3`.
- `TestInvalidation`: reject → 2 remaining; confirmed-only switch → 3
  removed; stale-record tests unchanged semantics.
- `TestRetrievalGuard`: enabled flag serves 3; failing sync reports
  `unchanged == 2` (the third grounded fact was the one edited).
- `TestBackfill`: `inserted == indexed == 3`.
- re-extraction removal: 3 obsolete records removed.
- `TestEffectiveStructuredValues`: `unchanged == 2` for the owner edit;
  representation/query-path tests needing an eligible risk use
  `_ground_the_risk` before the first sync.
- `TestCrossModelCleanup`: 3 records duplicated/abandoned under
  `fake-v1`; after rejecting the issue, 2 remain under the active key.
- API test bodies: endpoint `inserted/indexed/unchanged == 3`.

## 6. E2E semantics: which boundary does the work

The E2E test (map row 13) is deliberately constructed so every alternative
explanation is excluded:

- **Not a similarity miss.** The constant embedding provider gives every
  record the same cosine score (1.0 against any query, floor 0.0), and the
  store's grounded records are served by the identical call, so the missing
  record is missed because the resolver refused it, not because ranking.
- **Not Stage 38.** `FakeNaturalLanguageAnswerProvider` cites every
  evidence id it is given; if the ungrounded record had reached retrieval,
  it would have been in `answer.evidence` and cited, and Stage 38 would
  have accepted it (an id in the allowed set is valid by construction). Its
  absence from `answer.evidence` is therefore a retrieval-adjacent-level
  fact: the eligibility gate refused the record before the pipeline saw it.
- **Not an abstention.** The answer is not withheld:
  `insufficient_evidence is False` and `abstention_reason is None`; the
  grounded facts form a normal citable answer.
- **Not a data absence accident.** The suite first indexes the pre-gate
  record by hand (`_pre_gate_risk_item` recreates the item shape the
  adapter emitted before the gate), so the test proves the *live* policy
  refuses a record that exists on disk.

Display-layer tests keep the Stage 53A labelling contract alive for items
that do not come from the retrieval gate; the gate itself is the only
producer inside this repository, which makes the labelling tests a contract
for potential non-gated consumers rather than dead code.

## 7. Verification results

All commands run with the repository venv (`python` is not on PATH). Each
command's verified output:

| Check | Command | Result |
|---|---|---|
| Adapter unit suite | `python -m pytest tests/test_reviewed_fact_adapter.py -q` | 19 passed, 1.14s (one interim failure during development: the verbatim-excerpt fixture used the default ungrounded `Evidence()`, fixed by an explicit `grounded=True`) |
| Index suite | `python -m pytest tests/test_reviewed_fact_index.py -q` | 71 passed (58 former + 13 new), 5.36s (one interim failure during development: missing initial sync in the reject test, fixed) |
| Full backend suite | `python -m pytest -q` | first run: **1306 passed, 6 skipped, 1 failed**; second run: **1307 passed, 6 skipped** |
| Full suite with coverage | `python -m pytest -q --cov=app --cov-report=term` | 1307 passed, 6 skipped; **90%** (9566 statements, 920 missed); `reviewed_fact_adapter.py` 96% |
| Lint | `python -m ruff check app scripts tests evals` | clean, exit 0 (ruff 0.16.7) |
| Frontend suites | not re-run | decision: the stage changes no frontend file and no API response consumed by the frontend; the frontend surface of Stages 51–53B stands as verified in those stages; the four modified frontend files in the working tree belong to those stages and were preserved untouched |

### The intermittent e2e failure, disclosed

The first full-suite run failed
`tests/test_stage_24_e2e.py::test_real_full_stack_tenant_acceptance` on
line 261, a filesystem set-membership assertion over the JSON semantic
store of a subprocess app (`{org_a, org_b} <= orgs_in_file`). The stage's
surface cannot explain it: the whole gate lives behind a flag that
defaults to `off`, `index_semantic_evidence` performs no reviewed-fact
work in that test, and the assertion is tenant-file-shape, not eligibility.
The test passed when run in isolation and passed in the next full-suite
run, twice (with and without coverage counting). Treated as an
environmentally intermittent failure of that acceptance test, disclosed
here rather than hidden, and left for its owning stage.

## 8. Repo state at the end of the stage

- HEAD: `c43d167` ("Stages 52-53B: fact review workspace, reviewed-fact
  evidence adapter and feature-flagged semantic index integration") —
  unchanged; no commits, no tags, no stashes, working-tree only.
- `git status`: 20 modified files + 2 untracked stage reports. The
  pre-existing 17 modified files from Stages 51–53B are intact; this stage
  adds modifications to 3 production/test files absent from that set
  (`app/services/reviewed_fact_adapter.py`,
  `app/services/meeting_pipeline_orchestrator.py`,
  `tests/test_reviewed_fact_adapter.py`) in addition to the already-open
  `tests/test_reviewed_fact_index.py`.
- Staged diff: empty.
- All four files touched by this stage are pure-LF on disk (no lone CR
  endings), consistent with the repository's ruff-format pre-conditions
  documented in `AGENTS.md`.

## 9. Risks and limitations

- **Pre-gate records lag until a decision or sync.** A record written
  before this change for a still-ungrounded fact remains in the index
  until something triggers a reconciliation of that meeting (a review
  decision hook, the `/reviews/sync` endpoint, or the pipeline refresh).
  Until then it is never served (resolver refusal), but it does remain on
  disk with the flag enabled. The existing index service contract already
  calls this "derived data", and the endpoint exists for exactly this
  pass; no background sweeper was invented in this stage.
- **Stage 50+ raw `Evidence.grounded=False` breadth is unchanged.** The
  gate only governs reviewed-fact eligibility, not the extraction evidence
  records themselves; Stage 37's flag-mode semantics are untouched.
- **Observation path untouched by construction and verified by test**
  (map rows 9-10 and the standing observation tests).

## 10. Stage alignment statements

- Flag: `REVIEWED_FACTS_IN_INTELLIGENCE` default remains `off`; the
  default-value test (`test_the_flag_defaults_to_off`) still passes; no
  new flag value exists. Production behaviour is unchanged until someone
  explicitly turns the flag on — no activation happens in this stage.
- Evaluation data: `evals/` untouched; no gold labels created, verified
  or demoted; no baseline written; no eval runner modified.
- Privacy: no log statements added or changed; the gate logs nothing;
  no transcript or excerpt text appears anywhere new.
- Stage 53C: **not started.** The stage report sets up the next stage's
  preconditions (tested gate, testable consumers, honest counts), but no
  downstream work — insight, attention, timeline, dependency, portfolio
  consumption, evaluation rollout, or any UI — was begun.
