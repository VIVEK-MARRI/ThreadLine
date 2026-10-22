# Stage 53B Final Report — Feature-Flagged Reviewed-Fact Semantic Index Integration

Stage 53B connects the Stage 53A `ReviewedFactAdapter` to the existing
semantic index behind a disabled-by-default feature flag. With
`REVIEWED_FACTS_IN_INTELLIGENCE=off` — the default — nothing about the
current behaviour changes. With it set to `indexed`, the facts the
effective-fact policy permits become searchable, and the answer path can
surface them with truthful labels.

The integration is deliberately narrow. It touches the **semantic index**
and the **answer retrieval path**, and nothing else: no insight, attention,
timeline, dependency, portfolio or entity linkage, no change to the review
state machine, no change to the effective-fact policy, no change to Stage 37
grounding or Stage 38 citation validation, no evaluation-gold change.

No Git commit, push, tag, deployment, reset, restore, stash or clean was
performed, and no Stage 53C work was started.

---

## 1. Initial state and pre-edit plan

### 1.1 Verified initial state (measured before editing)

| Item | Value |
|---|---|
| Repository | `C:\vivek\ThreadLine` |
| HEAD | `91a67bde87c9919dce9962174677ead89f80b0bb` (`91a67bd`) |
| Modified tracked files | 8 — Stage 52's five frontend files, plus `app/models/natural_language.py`, `app/services/effective_facts_service.py`, `app/services/review_service.py` from Stages 53A and its follow-up |
| Untracked entries | **13** — Stage 52's eight implementation/test files (`frontend/e2e/review.spec.ts` and the seven files under `frontend/src/features/review/`), three stage reports (`STAGE_52_FINAL_REPORT.md`, `STAGE_53A_FINAL_REPORT.md`, `STAGE_53_ARCHITECTURE_REPORT.md`), the Stage 53A adapter (`app/services/reviewed_fact_adapter.py`), and the Stage 53A adapter test (`tests/test_reviewed_fact_adapter.py`) |
| `git diff --stat` | `8 files changed, 185 insertions(+), 63 deletions(-)` |
| `git diff --cached --stat` | empty — nothing staged |

**Correction note (documentation only, no code affected).** The first
version of this row read "Untracked entries | 14". The **measured** initial
count was 13, and the row's own file groups already totalled 13
(8 + 3 + 1 + 1) — no file was omitted from the grouping. The stray "14"
was Stage 52's *total* worktree entries (5 modified + 9 untracked,
`STAGE_52_FINAL_REPORT.md`) transcribed into the untracked field. The
number is corrected here; the final accounting in Section 11 (18 modified
+ 17 untracked = 35 entries, nothing staged) is unchanged and already
consistent with it.

Every one of those files was preserved; none was reset, restored, cleaned,
staged or committed.

### 1.2 What the inspection established (the facts the design rests on)

| Verified fact | Consequence for the design |
|---|---|
| The index fingerprint is `sha256(_make_evidence_representation(item))` = `"TYPE \| ENTITY \| SUMMARY \| SOURCE_TEXT"` (`semantic_evidence_retrieval_service.py`) | It contains **no review status**: a confirm/reject would not change the hash, so the corpus would keep serving a record whose provenance no longer exists. This is the architecture report's §7.5 hazard, and it had to be fixed. |
| The representation is also the **embedded text** | Any fingerprint change is also a re-embed. The change therefore had to be scoped so that unchanged observation records are not re-embedded. |
| `SemanticIndexRecord` has no evidence-type column; it does carry `organisation_id`, `meeting_id`, `source_revision`, `source_reference`, `representation_hash` | No schema change was needed: reviewed-fact records are recognised by the adapter's own source-reference marker, and the index's own tenant and revision columns are reused. |
| `search_persisted` rehydrates a record through `source_lookup(evidence_id)` and **excludes** the record when the lookup returns `None`, when the representation hash differs, or when the record's revision is not the meeting's current revision | The fail-closed behaviour the brief demands already exists in the retrieval contract. The integration adds one narrow seam instead of rewriting retrieval. |
| `MeetingPipelineOrchestrator.index_semantic_evidence` is the only production writer of index records | It is the correct place to reconcile a meeting's facts after it is processed. |
| `_get_priority` returns 99 for an evidence type that is not in `_INTENT_PRIORITIES`, and both rankers order by `type_priority` ascending | The Stage 53A decision (no `_INTENT_PRIORITIES` entry, `type_priority=99` explicitly) yields exactly the intended "retrieved but never displaces observation evidence" behaviour. **Checked against the ranking code, not assumed.** |
| `EffectiveFactsService.derive_effective_facts` reads without materialising; `FactReviewService.derive_states` returns every fact of a meeting | The index reconciliation needs both: the *permitted* set (to index) and, indirectly, the recognition of records that are no longer permitted. |
| A fact can only be confirmed, edited or rejected when a review row exists — the reviewer-facing path (`ensure_states`) creates it | The reviewed-fact read never materialises anything, but a decision still follows the real flow. The tests reproduce it. |

### 1.3 Pre-edit plan (published before editing)

1. Add the flag in the project's existing configuration conventions, with
   validation and a single interpretation point.
2. Make the representation change **type-scoped** (reviewed facts only) so
   observation records keep their hashes, with no `representation_version`
   bump and no corpus re-embedding.
3. Add one narrow seam to the retrieval path: an optional record-aware
   resolver, consulted only for records the corpus did not resolve.
4. Implement the resolver as the fail-closed eligibility boundary.
5. Implement the reconciliation service (upsert / delete / backfill).
6. Add a post-commit hook to the review service — the narrowest reliable
   integration point — and fire it once per meeting with only the facts
   that actually changed.
7. Label reviewed facts in the answer context, additively.
8. Wire the query path, the review API (plus a bounded reconciliation
   endpoint) and the worker pipeline.
9. Test all eighteen required behaviours deterministically.
10. Run the full verification set and write this report.

---

## 2. The feature flag

### 2.1 The setting

`app/core/config.py`:

```python
    # ---- Reviewed facts in intelligence (Stage 53B) ----
    reviewed_facts_in_intelligence: str = "off"
```

Validated with the same convention as `evidence_grounding_mode` and
`intelligence_include`: the value is lower-cased and rejected with a clear
message if it is not one of the allowed values.

```python
    @field_validator("reviewed_facts_in_intelligence")
    @classmethod
    def known_reviewed_facts_in_intelligence(cls, value: str) -> str:
        allowed = {"off", "indexed"}
        ...
        raise ValueError(
            f"reviewed_facts_in_intelligence must be one of {sorted(allowed)}, "
            f"got '{value}'"
        )
```

An invalid value therefore **fails at configuration time**, with a message
that names the setting and the accepted values. It can never silently
enable the feature.

### 2.2 One interpretation point

```python
    @property
    def reviewed_facts_indexed(self) -> bool:
        """The **single** interpretation point of REVIEWED_FACTS_IN_INTELLIGENCE."""
        return self.reviewed_facts_in_intelligence == "indexed"
```

Every consumer asks this property (`settings.reviewed_facts_indexed`) and
none re-reads or re-interprets the raw string. The flag is consulted in
exactly three places, all of them in the reviewed-fact components: the
reconciliation service, the retrieval resolver, and the review API's
reconciliation endpoint (which reports the flag's state).

### 2.3 Behaviour when the flag is `off` (the default)

| Rule | How it is enforced | Test |
|---|---|---|
| No reviewed fact is added to the index | `ReviewedFactIndexService.sync_meeting` returns immediately | `test_flag_off_indexes_nothing_and_creates_no_embedding_calls` |
| A reviewed-fact record that already exists is **not** returned from retrieval | `ReviewedFactResolver.resolve` returns `None` while the flag is off, so the record is excluded by the existing retrieval contract | `test_turning_the_flag_off_prevents_indexed_facts_from_reaching_the_answer` |
| Observation-derived evidence and answers are unchanged | The observation representation, the observation records and the retrieval order are untouched | `test_observation_records_are_untouched_by_the_reviewed_fact_integration`, `test_the_observation_representation_is_unchanged_by_the_new_evidence_type` |
| A normal query triggers no reviewed-fact embedding | Nothing is indexed, so nothing is embedded | `test_flag_off_indexes_nothing_and_creates_no_embedding_calls` (asserts zero embedding calls) |

### 2.4 Behaviour when the flag is `indexed`

* Facts that the **active** `INTELLIGENCE_INCLUDE` policy permits enter
  the index, through the Stage 53A adapter and nothing else.
* Indexing is organisation-scoped: the reconciler writes through
  `ScopedSemanticIndexRepository`, which stamps the tenant on every write
  and filters every read.
* Ranking is unchanged: a reviewed fact carries `type_priority=99` and
  `severity_weight=0`, so it is retrieved but never displaces
  observation-derived evidence. Verified against
  `EvidenceContextBuilder` and `HybridEvidenceRetrievalService._rank_evidence`
  and covered by `test_a_reviewed_fact_never_displaces_observation_evidence`.

---

## 3. The indexing and synchronisation architecture

### 3.1 The pieces

| Component | File | Responsibility |
|---|---|---|
| `ReviewedFactAdapter` (Stage 53A) | `app/services/reviewed_fact_adapter.py` | The **sole** mapper: policy-permitted facts → `EvidenceItem`s of type `REVIEWED_FACT`. Unchanged except for one exported constant (§3.4). |
| `ReviewedFactIndexService` (new) | `app/services/reviewed_fact_index_service.py` | Reconciliation: upsert the permitted facts, delete what is no longer permitted, backfill a bounded set of meetings. |
| `ReviewedFactResolver` (new) | `app/services/reviewed_fact_resolver.py` | The fail-closed read-side boundary: resolve an indexed record to the *currently eligible* fact. |
| `FactReviewService` | `app/services/review_service.py` | Gains one optional post-commit hook (`on_decision`). The state machine, the transitions, the revisions and the idempotence rules are untouched. |
| `SemanticIndexingService` | `app/services/semantic_indexing_service.py` | **Unchanged.** The reconciler uses its existing `index_evidence` path, so change detection, embedding reuse, the revision guard and the ownership guard are the ones that already exist. |

### 3.2 The reconciliation algorithm (per meeting)

```
desired  = adapter.build_evidence_items(meeting_id)      # policy-permitted, read-only
for record in indexed reviewed-fact records of this meeting:
        if record.evidence_id not in desired:   delete it      # rejected / excluded / obsolete
for item in desired:
        indexing_service.index_evidence(item, source_revision=<meeting's current revision>,
                                        meeting_id=meeting_id)
```

* **Insert** — a newly eligible fact is indexed.
* **Update / re-embed** — `index_evidence` compares the stored
  `representation_hash` with the current one; when they differ it embeds
  again and upserts, and when they match it **reuses** the vector and
  writes nothing. That is the existing mechanism, reused as-is.
* **Delete** — a record whose fact is no longer permitted, whose identity
  no longer exists (re-extraction changed the fact content, so the fact id
  changed), or which can no longer be represented (no usable description),
  is removed by evidence id, across models and versions, inside the
  tenant scope.
* **Never touched** — observation-derived records, another organisation's
  records, review rows, revision history, extraction payloads, meetings,
  processing state and jobs. The reconciler writes **only** index records.
* **Idempotent** — a second run without a source change finds the same
  desired set, the same hashes, and therefore performs no second embedding
  (`test_the_sync_is_deterministic_and_idempotent`).

The reconciler indexes against the meeting's **current** source revision —
the same revision the observation records carry. A review decision does not
bump it, so the reviewed-fact records and the observation records share one
revision guard and one "is this current?" rule.

### 3.3 Failure behaviour

* A failure for one fact does not abort the meeting: the failure is
  counted, the identifier is recorded, and the remaining facts are indexed
  (`ReviewedFactSyncResult.failed` / `.errors`).
* A failure **never** rolls back a committed review decision. The hook in
  the review service catches its own errors and logs the meeting
  identifier and the exception type only.
* A partially failed sync leaves the index in a conservative state: a
  stale record cannot be served (the hash check in retrieval), and a
  missing record simply is not searchable.

### 3.4 How a reviewed-fact record is recognised (and its limitation)

The index record has no evidence-type column, and adding one would be a
persistence-model change. The adapter therefore exports one documented
constant, and both the producer and the recogniser use it:

```python
REVIEWED_FACT_SOURCE_PREFIX = "Reviewed fact"
```

A record is recognised as a reviewed-fact record when its
`source_reference` starts with that prefix **and** its `meeting_id`
matches. This is used **only** to decide what may be deleted during
reconciliation. Retrieval never relies on it: a reviewed fact reaches an
answer only through the effective-fact policy (§6).

**Limitation (stated plainly):** if the adapter's source-reference format
ever changed, obsolete reviewed-fact records would no longer be recognised
and would not be deleted by a reconciliation. Correctness would be
unaffected — the retrieval guard still excludes any fact that is not
currently eligible — but the derived index would keep stale rows until the
next re-extraction moved the meeting's revision. Adding an `evidence_type`
column to `SemanticIndexRecord` would remove the string dependency; that
was not done because it is a persistence-model change the stage did not
need.

---

## 4. Backfilling existing facts safely

Two paths, neither of which re-extracts anything:

1. **The worker pipeline.** `MeetingPipelineOrchestrator.index_semantic_evidence`
   now calls the reconciler for the meeting it has just indexed
   (`reviewed_fact_indexer.sync_meeting(meeting_id)`). A meeting that is
   processed — or re-processed — has its permitted facts reconciled in the
   same stage, behind the same ownership guard. The reconciler is optional
   in the orchestrator, so every existing construction site keeps working.

2. **An explicit, bounded reconciliation endpoint.**
   `POST /api/v1/reviews/sync` (in the review router, guarded by the
   existing `FACT_REVIEW` permission, so an owner or an admin):

   ```json
   {"meeting_id": "optional-meeting-id", "limit": 100}
   ```

   With no meeting id, the organisation's meetings are reconciled, bounded
   by `limit` (1–1000, default 100). The response reports the flag's state
   and the per-meeting outcome (`indexed`, `removed`, `failed`).

Both paths read the facts that are **already persisted** in
`extraction_results` and `fact_reviews`. The extraction provider is never
invoked, no model credentials are needed, no meeting is re-processed, no
source revision moves and no job is created — asserted by
`test_pre_existing_meetings_can_be_backfilled_without_re_extraction`,
`test_the_backfill_is_bounded` and
`test_review_actions_do_not_change_the_meeting_revision_or_schedule_work`.

**There is no per-request full-organisation rebuild.** The query path
never rebuilds anything: it resolves at most the facts of the meetings that
appear as *candidates* in the vector search, and caches that per request
(§6).

---

## 5. How review changes and policy changes trigger reconciliation

### 5.1 The post-commit hook

`FactReviewService` gained one optional collaborator:

```python
FactReviewService(..., on_decision: Callable[[str, list[str]], None] | None = None)
```

* It fires **after** `apply_review` has committed — never before, so a
  stale or failed write can never reach an index.
* It does **not** fire for a no-op decision (confirming an
  already-confirmed fact), so an idempotent repeat creates no churn.
* A bulk confirmation fires **once per meeting**, carrying only the facts
  that actually changed. Skipped facts — unknown, already confirmed,
  ineligible — are never reported as changed
  (`test_partial_bulk_confirmation_reconciles_only_the_facts_that_changed`).
* A hook that raises never undoes the committed decision; it is logged
  with the meeting identifier and the exception type only
  (`test_a_failing_integration_never_rolls_back_a_committed_decision`).

The review API wires the hook to `ReviewedFactIndexService.sync_meeting`,
so a decision is reflected in the index within the same request.

### 5.2 Policy changes

`INTELLIGENCE_INCLUDE` is a *configuration* value: changing it does not
run any code. Two mechanisms keep the corpus honest:

* **Retrieval (immediate).** The resolver asks the *current* policy
  boundary whether a fact is still eligible. A fact that the new policy
  excludes is not resolved and therefore not returned, whether or not its
  record has been removed yet
  (`test_a_rejected_fact_is_never_returned_even_without_a_resync`).
* **Reconciliation (cleanup).** The next reconciliation removes the
  records the new policy no longer permits
  (`test_switching_to_confirmed_only_removes_previously_indexed_proposals`).

A configuration change therefore never makes an excluded fact searchable,
and never leaves a stale record reachable.

### 5.3 Re-extraction

A re-extraction that changes a fact's content changes its identity, so the
old record is obsolete. The reconciliation removes it and indexes the new
fact (`test_re_extraction_removes_the_records_of_facts_that_no_longer_exist`).
Independently of that, the existing revision guard already excludes records
whose revision is not the meeting's current one.

---

## 6. The fail-closed retrieval guard

### 6.1 The seam

`SemanticEvidenceRetrievalService.search_persisted` gained one optional
argument:

```python
search_persisted(query, source_lookup, top_k=5, current_revision_lookup=None,
                 organisation_id=None, record_resolver=None)
```

The resolver is consulted **only** when `source_lookup` found nothing, and
it is passed **only** when one exists — so a deployment without the
feature keeps the exact call shape of every earlier stage.

`HybridEvidenceRetrievalService` and `LexicalSufficiencyFallback` forward
it the same way (also only when present).

### 6.2 The resolver

`ReviewedFactResolver.resolve(record)` returns the **currently eligible**
evidence item for an indexed record, or `None`:

| Situation | Result |
|---|---|
| The flag is off | `None` — the record is excluded |
| The record carries no meeting | `None` |
| The fact is not currently permitted (rejected, or excluded by the policy) | `None` — the record is excluded |
| The eligibility check raises | `None` — **fail closed**; the failure is logged with the meeting identifier and the exception type only |
| The fact is currently permitted | the current evidence item |

Bounded and tenant-scoped: the resolver reads through the organisation-scoped
review and meeting repositories and derives **at most one meeting's** facts
per candidate meeting, cached for the lifetime of the request. It never
rebuilds the corpus, never writes, and never queries per candidate record
without grouping by meeting.

### 6.3 What the retrieval contract then does

The existing checks do the rest, and none of them was weakened:

* the record's tenant must match the requested organisation;
* the rehydrated item's representation hash must equal the record's stored
  hash — a record whose indexed representation no longer matches the
  current fact is **not** passed to the answer model as though it were
  current;
* the record's revision must be the meeting's current revision.

A reviewed fact therefore reaches an answer only when: the flag is on, the
fact is currently eligible under the live policy, the record belongs to
this tenant, its representation is current, and its revision is current.

### 6.4 When the check cannot validate

Fail closed, per record, never per query: the resolver catches its own
errors and returns no item, and the retrieval service's own guard catches
a resolver that raises. Observation-derived evidence is unaffected by any
of this — it never reaches the resolver, and its existing error handling
is unchanged (`test_a_failing_eligibility_check_fails_closed`).

---

## 7. Representation, fingerprinting and re-embedding

### 7.1 The decision

The fingerprint is `sha256(representation)` and the representation is also
the embedded text. A review decision changes neither the summary (unless
the reviewer corrected the description) nor the excerpt — so without a
change, a confirm would leave the stored record untouched and the corpus
would keep serving a record whose provenance no longer exists.

**The narrowest correct strategy: make the representation type-scoped.**

```
OBSERVATION | e-1 | <summary> | <source text>                              (unchanged)

REVIEWED_FACT | (no entity) | <summary> | <source text> |
    review_status=<status> | provenance=<reviewed_fact|ai_proposed_fact> | grounding=<verified|unverified>
```

* The **observation** representation is byte-identical to before, so every
  existing observation record keeps its hash: **no re-embedding, no
  `representation_version` bump, no corpus rebuild** — the new evidence
  type does not justify recomputing unchanged records.
* The **reviewed-fact** representation carries exactly the fields a
  decision can change: the review status, the provenance marker and the
  grounding verdict. The effective description is already the summary, and
  the original machine value is deliberately *not* embedded (it is
  provenance, not content).
* The change is read on both sides: the writer hashes the representation,
  and the retrieval path recomputes the same hash from the rehydrated
  item, so the two always agree.

### 7.2 Deviation from the architecture report's recommendation — and why

`STAGE_53_ARCHITECTURE_REPORT.md` §7.5 recommends including "the review
status **and the policy name**" in the representation. The review status is
included. The **policy name is deliberately not**, because:

* the policy decides *eligibility*, not content. Putting it in the
  representation would re-embed every permitted fact on every policy
  change, although not one of their texts changed;
* policy changes are handled where they belong: eligibility is checked at
  retrieval time (§6.2), and the reconciliation removes what the new
  policy no longer permits (§5.2).

The requirement the recommendation protects — *a policy change must not
leave excluded facts searchable* — is met by the retrieval guard and the
reconciliation, and is covered by tests.

### 7.3 Grounding and review stay distinct

* `grounded=True` means an excerpt was located; it never means the claim
  is true. The context says "excerpt located in the transcript", never
  "verified".
* `grounded=False` stays visibly unverified after a human decision: the
  review line says a human confirmed the fact, the grounding line still
  says the excerpt was **not** located
  (`test_an_ungrounded_fact_stays_visibly_unverified_after_a_human_decision`).
* `proposed` facts are labelled a machine suggestion that no human has
  reviewed; `confirmed`/`edited` are labelled as human-reviewed;
  `legacy` records are labelled as carrying no human decision at all.
* The effective value and the original machine value are carried apart,
  and the immutable excerpt is never rewritten by a correction.

**The unresolved product decision is not settled here.** The architecture
report's [OPEN-1] — whether a human confirmation of an unlocated excerpt
makes it usable — remains open. This stage *labels* an ungrounded fact as
an unverified assertion and never presents it as transcript-verified; it
does not decide, and does not change, the effective-fact policy.

---

## 8. Answer-context labelling and citation integrity

### 8.1 The reviewed-fact context block

Observation items keep their existing format byte-for-byte. A
`REVIEWED_FACT` item is rendered as:

```
[3f2a91c0d4e5]
Type: REVIEWED_FACT
Date: 2026-08-20 10:00:00 UTC
Source: Reviewed fact · Meeting: Gateway alignment
Effective Value: Chase the vendor for credentials.
Review: confirmed by a human reviewer
Grounding: excerpt located in the transcript
Original Extracted Value: Chase the vendor.
Transcript Excerpt: "We are still blocked on the payment gateway."
```

* The effective value is labelled as such, so a human-corrected value is
  never read as verbatim transcript text.
* The original machine value is shown **only** when it differs from the
  effective value.
* The review status says whether a human decision exists.
* The grounding verdict is stated explicitly.
* The transcript excerpt is the immutable original — a correction never
  rewrites it.

### 8.2 Citation validation and abstention are unchanged

`validate_answer_integrity` was **not** modified. The allowed set remains
exactly the evidence ids supplied for that request; a reviewed fact's id is
accepted only because it is in the context, never because it exists in
storage. A provider citing an id that was not supplied has it removed and
counted, and an answer that cites nothing valid is withheld with the
fixed message — for reviewed facts exactly as for everything else
(`test_the_citation_allowlist_is_not_widened_for_reviewed_facts`).

### 8.3 A note on entity-scoped questions

A reviewed fact has no `entity_id` (there is no fact-to-entity link —
[OPEN-2] in the architecture report). Entity-resolved questions filter
semantic candidates by entity, so a reviewed fact does **not** surface for
an entity-scoped question; it surfaces for organisation-level questions and
wherever the meeting's own context is used. This is consistent with the
architecture report's "meeting-scoped, not entity-scoped" recommendation
and is deliberately *not* worked around.

---

## 9. Tests and verification results

### 9.1 Tests added

`tests/test_reviewed_fact_index.py` — **38 tests**, driving the real
services over in-memory stores, scoped per organisation, with a
deterministic embedding provider. No network, no model credentials, no
live evaluation, no change to `evals/data/gold/`.

| Required behaviour | Test |
|---|---|
| 1. Default `off` keeps facts out of the index and retrieval | `test_the_flag_defaults_to_off`, `test_flag_off_indexes_nothing_and_creates_no_embedding_calls` |
| 2. `indexed` inserts the policy-permitted adapter items | `test_flag_indexed_inserts_the_policy_permitted_adapter_items`, `test_indexed_records_carry_the_review_provenance_in_their_fingerprint` |
| 3. Observation corpus unchanged with the flag off | `test_observation_records_are_untouched_by_the_reviewed_fact_integration`, `test_the_observation_representation_is_unchanged_by_the_new_evidence_type` |
| 4. Confirm / edit update the indexed representation | `test_confirming_a_fact_updates_its_indexed_representation`, `test_editing_a_fact_updates_its_indexed_representation` |
| 5. Rejecting removes the old record | `test_rejecting_a_fact_removes_its_index_record` |
| 6. `confirmed_only` removes previously indexed proposals | `test_switching_to_confirmed_only_removes_previously_indexed_proposals` |
| 7. Turning the flag off keeps indexed facts out of the answer | `test_turning_the_flag_off_prevents_indexed_facts_from_reaching_the_answer` |
| 8. A stale / obsolete record fails eligibility validation | `test_a_stale_record_fails_the_current_eligibility_validation`, `test_a_rejected_fact_is_never_returned_even_without_a_resync` |
| 9. The sync is deterministic and idempotent | `test_the_sync_is_deterministic_and_idempotent` |
| 10. Pre-existing meetings backfilled without re-extraction | `test_pre_existing_meetings_can_be_backfilled_without_re_extraction`, `test_the_backfill_is_bounded`, `test_the_backfill_does_nothing_while_the_flag_is_off` |
| 11. A failed sync cannot make stale facts reachable | `test_a_failed_index_sync_cannot_make_stale_facts_reachable` |
| 12. Partial bulk confirmation reconciles only what changed | `test_partial_bulk_confirmation_reconciles_only_the_facts_that_changed` |
| 13. One organisation cannot index or retrieve another's facts | `test_one_organisation_cannot_index_or_retrieve_another_organisation_s_facts` |
| 14. Ungrounded and legacy records keep truthful labels | `test_an_ungrounded_fact_stays_visibly_unverified_after_a_human_decision`, `test_a_legacy_record_is_labelled_as_unreviewed` |
| 15. Original and effective values stay distinct | `test_the_effective_value_and_the_original_machine_value_stay_distinct` |
| 16. Citation allowlist and abstention unchanged | `test_the_citation_allowlist_is_not_widened_for_reviewed_facts` |
| 17. Review actions change no revision, schedule no work | `test_review_actions_do_not_change_the_meeting_revision_or_schedule_work` |
| 18. Flag off creates no embedding calls | `test_flag_off_indexes_nothing_and_creates_no_embedding_calls` |

Supporting tests: flag validation and its single interpretation point, the
decision hook (fires once, not on a no-op, never rolls back a decision), a
failing eligibility check, the re-extraction identity change, the
API-level reconciliation endpoint (disabled and enabled), and the ranking
guarantee that a reviewed fact never displaces observation evidence.

**The answer context is tested through the real query path**, not only at
repository level: `test_a_reviewed_fact_reaches_the_answer_context` runs
`NaturalLanguageQueryService.query()` over the persisted index and asserts
the reviewed fact is in the returned evidence and the answer is not
withheld; the labelling tests build the context through
`EvidenceContextBuilder` and assert the rendered text.

### 9.2 Verification results (all re-run after the final change)

| Check | Command | Result |
|---|---|---|
| Lint | `.venv\Scripts\python.exe -m ruff check app scripts tests evals` | **All checks passed!**, exit 0 |
| Backend suite + coverage | `... pytest -q --cov=app --cov-report=term` | **1265 passed, 6 skipped** in 182.85s |
| Coverage | (same run) | **90%** (9433 statements, 918 missed); `reviewed_fact_index_service.py` 79%, `reviewed_fact_resolver.py` 90%, `reviewed_fact_adapter.py` 96%, `semantic_evidence_retrieval_service.py` 90%, `evidence_context_builder.py` 95%, `review_service.py` 92%, `effective_facts_service.py` 93%, `hybrid_evidence_retrieval_service.py` 97%, `query_fallback.py` 100%, `config.py` 97% |
| Frontend typecheck | `cd frontend && npx tsc --noEmit` | exit **0** |
| Frontend unit tests | `cd frontend && npm test` | **240 passed** (27 files) — unchanged |
| Frontend build | `cd frontend && npm run build` | exit **0**, built in 2.64s |
| Browser E2E | `cd frontend && npm run test:e2e` | **53 passed** (1.3m) — unchanged |

**Test-count reconciliation.** The verified Stage 53A baseline was **1227
passed, 6 skipped**. This stage adds exactly **38** tests.
1227 + 38 = **1265**, which matches the measured result exactly. No
existing test was weakened, removed or skipped.

**One existing test was repaired, not weakened.** `tests/test_stage_34_part_g.py::test_sufficient_overlap_returns_items`
failed on the first run: the fallback passed the new `record_resolver`
argument to a *stub* semantic service that does not accept it. The fix was
in the production code, not the test: the new argument is now passed
**only when a resolver exists**, so the call shape is unchanged for every
deployment without the feature. The test is untouched and green.

**No frontend file was changed by this stage**; the frontend results are
the Stage 52 numbers, re-verified.

---

## 10. Files changed, deviations and limitations

### 10.1 Files created

| File | Role |
|---|---|
| `app/services/reviewed_fact_index_service.py` | The reconciliation service and the record-recognition helper |
| `app/services/reviewed_fact_resolver.py` | The fail-closed retrieval boundary |
| `tests/test_reviewed_fact_index.py` | 38 tests |
| `STAGE_53B_FINAL_REPORT.md` | This report |

### 10.2 Files changed

| File | Change |
|---|---|
| `app/core/config.py` | The flag, its validation, and the single interpretation property |
| `app/services/semantic_evidence_retrieval_service.py` | The type-scoped representation (+ provenance suffix) and the optional `record_resolver` seam with its fail-closed guard |
| `app/services/hybrid_evidence_retrieval_service.py` | The optional `reviewed_fact_resolver`, forwarded only when present |
| `app/services/query_fallback.py` | The same optional resolver, forwarded only when present |
| `app/services/review_service.py` | The optional `on_decision` post-commit hook (and the bulk-confirm grouping that feeds it) |
| `app/services/evidence_context_builder.py` | The reviewed-fact context block (observation format unchanged) |
| `app/services/reviewed_fact_adapter.py` | One exported constant, `REVIEWED_FACT_SOURCE_PREFIX`, used by the producer and the recogniser |
| `app/services/meeting_pipeline_orchestrator.py` | The optional reconciler, called after a meeting's semantic indexing |
| `app/api/query.py` | The resolver wired into the query and fallback paths |
| `app/api/reviews.py` | The post-decision reconciliation hook and the reconciliation endpoint |
| `app/schemas/review.py` | The request/response schemas for the reconciliation endpoint |
| `app/main.py` | The tenant-scoped reconciler built for the worker graph |

### 10.3 Deviations from the brief, and why

1. **No `representation_version` bump and no corpus re-embedding.** The
   brief asked for the narrowest correct strategy after inspecting the real
   contract; a type-scoped representation keeps every observation record's
   hash valid, so nothing has to be recomputed. See §7.
2. **The policy name is not part of the representation** (deviation from
   the architecture report's §7.5 recommendation, explained in §7.2).
3. **No new API surface beyond one endpoint.** The reconciliation endpoint
   is the smallest explicit, bounded way to backfill; no rebuild endpoint
   existed to reuse.
4. **`SemanticIndexRecord` was not extended.** A column would remove the
   string-based recognition, at the cost of a persistence-model change the
   stage did not need (§3.4).

### 10.4 Known limitations (verified, not speculative)

* Reviewed facts do not surface for **entity-resolved** questions, because
  they have no entity link ([OPEN-2], §8.3).
* The product decision on **ungrounded facts** ([OPEN-1]) is untouched:
  they are labelled as unverified assertions and never presented as
  transcript-verified, but the policy question itself is not settled here.
* Reviewed-fact records are recognised by a source-reference marker; a
  future change to that format would degrade cleanup, not correctness
  (§3.4).
* The index record does not carry the fact's provenance: it is re-derived
  from the review store at read time. That is why the resolver is
  required, and why the record can never be authoritative.
* The reconciliation is per meeting and the backfill is limit-bounded
  (default 100 meetings, maximum 1000). A very large organisation needs
  repeated calls; there is no unbounded sweep.
* `reviewed_fact_index_service.py` sits at 79% coverage: the uncovered
  lines are the defensive error paths (a failing delete, a failing
  revision lookup) and the organisation-sweep branches that the API test
  covers only in part.
* The per-request retrieval cost of the guard is one derivation per
  *candidate* meeting, cached per request. The observation corpus build
  that already existed in that path remains the dominant cost.

### 10.5 Explicitly not done

* No insight, attention, timeline, dependency or portfolio wiring.
* No entity linkage, and no synthetic observation.
* No change to the review state machine, its states, transitions or
  history.
* No change to the effective-fact policy semantics: the reconciler and the
  resolver both read the existing policy boundary, and the adapter still
  implements no second status filter.
* No change to Stage 37 grounding, to the extraction payload, or to
  Stage 38 citation validation and abstention.
* No evaluation-gold or harness change; no live-model evaluation.
* No migration, no new table, no new column in the index record.
* No frontend change.
* No Stage 53C or later work.

---

## 11. Final Git status (measured)

`git status --short --untracked-files=all`:

```
 M app/api/query.py
 M app/api/reviews.py
 M app/core/config.py
 M app/main.py
 M app/models/natural_language.py
 M app/schemas/review.py
 M app/services/effective_facts_service.py
 M app/services/evidence_context_builder.py
 M app/services/hybrid_evidence_retrieval_service.py
 M app/services/meeting_pipeline_orchestrator.py
 M app/services/query_fallback.py
 M app/services/review_service.py
 M app/services/semantic_evidence_retrieval_service.py
 M frontend/src/api/keys.ts
 M frontend/src/api/reviews.ts
 M frontend/src/app/router.tsx
 M frontend/src/auth/permissions.ts
 M frontend/src/features/meetings/MeetingDetailSections.tsx
?? STAGE_52_FINAL_REPORT.md
?? STAGE_53A_FINAL_REPORT.md
?? STAGE_53B_FINAL_REPORT.md
?? STAGE_53_ARCHITECTURE_REPORT.md
?? app/services/reviewed_fact_adapter.py
?? app/services/reviewed_fact_index_service.py
?? app/services/reviewed_fact_resolver.py
?? frontend/e2e/review.spec.ts
?? frontend/src/features/review/ReviewDetail.tsx
?? frontend/src/features/review/ReviewEditForm.tsx
?? frontend/src/features/review/ReviewPage.tsx
?? frontend/src/features/review/review.css
?? frontend/src/features/review/review.test.tsx
?? frontend/src/features/review/reviewFormat.ts
?? frontend/src/features/review/useReview.ts
?? tests/test_reviewed_fact_adapter.py
?? tests/test_reviewed_fact_index.py
```

**Worktree accounting:** 18 modified tracked files — Stage 52's five
frontend files, Stage 53A's three (`app/models/natural_language.py`,
`app/services/effective_facts_service.py`,
`app/services/review_service.py`) and this stage's ten backend files.
Untracked: Stage 52's eight implementation/test files, four stage reports,
the Stage 53A adapter, this stage's two service modules and two test
files.

| Group | Count |
|---|---|
| Modified tracked files | 18 |
| Untracked entries | 17 |
| **Total worktree entries** | **35** |
| Staged entries | 0 |

The untracked 17 are the initial 13 plus the four files this stage
created: `app/services/reviewed_fact_index_service.py`,
`app/services/reviewed_fact_resolver.py`,
`tests/test_reviewed_fact_index.py` and this report
(`STAGE_53B_FINAL_REPORT.md`). The initial 13 and the final 17 are the
same files plus those four — no entry was removed, renamed or lost at any
point.

`git diff --stat`:

```
 app/api/query.py                                   |  24 +++
 app/api/reviews.py                                 | 118 ++++++++++++++-
 app/core/config.py                                 |  37 ++++
 app/main.py                                        |  26 +++
 app/models/natural_language.py                     |   9 +
 app/schemas/review.py                              |  51 ++++++
 app/services/effective_facts_service.py            |  32 +++-
 app/services/evidence_context_builder.py           | 114 +++++++++++++--
 app/services/hybrid_evidence_retrieval_service.py  |  33 +++-
 app/services/meeting_pipeline_orchestrator.py      |  16 ++
 app/services/query_fallback.py                     |  25 ++-
 app/services/review_service.py                     | 189 ++++++++++++++++-----
 .../semantic_evidence_retrieval_service.py         |  82 ++++++++-
 frontend/src/api/keys.ts                           |   7 +
 frontend/src/api/reviews.ts                        |  55 +++++---
 frontend/src/app/router.tsx                        |   5 +
 frontend/src/auth/permissions.ts                   |  10 ++
 .../features/meetings/MeetingDetailSections.tsx    |   8 ++
 18 files changed, 745 insertions(+), 96 deletions(-)
```

`git diff --cached --stat` — **empty** (nothing staged).

**HEAD is unchanged at `91a67bde87c9919dce9962174677ead89f80b0bb`.** No
commit, push, tag, deployment, reset, restore, stash or clean was
performed.

---

## 12. Preservation of prior work

* **Stage 52** — its five modified frontend files and eight untracked
  implementation/test files are untouched; its report is intact. The
  frontend suite, build and E2E results are unchanged (240 / 0 / 53).
* **Stage 53A and its follow-up** — `app/models/natural_language.py`
  (`EvidenceType.REVIEWED_FACT`), `app/services/effective_facts_service.py`
  (`derive_effective_facts`), `app/services/review_service.py`
  (`derive_states`, the `on_decision` hook added here) and
  `app/services/reviewed_fact_adapter.py` are all preserved; the adapter's
  18 tests still pass unchanged.
* **The Stage 53 architecture report, the Stage 51, 52 and 53A reports**
  are unmodified. This stage's own report is a new file.
* No prior file was deleted, reset, restored or cleaned.

The stage stops here, at the review boundary. The integration is complete
and verified; turning the flag on in a deployment, or extending the
integration to further consumers, is a separate, deliberate decision.
