# Stage 53 Architecture Report — Review-Aware Intelligence Architecture Audit

**Deliverable type:** audit and architecture design. **No application code,
frontend code, test implementation, schema, API contract, review state, or
evaluation gold data was modified by this stage.**

Labels used throughout: **[FACT]** verified in source or by execution;
**[RECOMMENDATION]** this report's proposal; **[OPEN]** a decision the code
cannot settle and a product owner must.

---

## 1. Initial Git state and audit plan

### 1.1 Verified initial state

| Item | Value |
|---|---|
| Repository | `C:\vivek\ThreadLine` |
| Branch | `main` |
| HEAD | `91a67bde87c9919dce9962174677ead89f80b0bb` (`91a67bd`) |
| Modified tracked files | 5 (`frontend/src/api/keys.ts`, `frontend/src/api/reviews.ts`, `frontend/src/app/router.tsx`, `frontend/src/auth/permissions.ts`, `frontend/src/features/meetings/MeetingDetailSections.tsx`) |
| Untracked entries | 9 (8 Stage 52 implementation/test files + `STAGE_52_FINAL_REPORT.md`) |
| `git diff --stat` | `5 files changed, 64 insertions(+), 21 deletions(-)` |
| `git diff --cached --stat` | empty — nothing staged |

All prior work, including the untracked Stage 52 review workspace files and
every stage report, was preserved. No Git or deployment operation was
performed at any point in this stage.

### 1.2 Audit plan (published before the source investigation)

1. Read `AGENTS.md`, `README.md` and the Stage 37/38/44/51/52 reports for
   *claimed* behaviour.
2. Trace ingestion → extraction → grounding → review → policy in source.
3. Trace observation creation and every consumer of `EntityMention`.
4. Enumerate consumers of `ExtractionResult` vs. observation-derived data vs.
   the effective-fact boundary.
5. Audit policy semantics by reading code **and probing behaviour** — never
   inferring filtering from configuration names.
6. Build the dependency diagram from traced code.
7. Produce the consumer decision matrix, conflict rules, answer-integrity
   design, rollout and acceptance criteria.

### 1.3 Documents read

`AGENTS.md`; `README.md`; `STAGE_37_FINAL_REPORT.md`; `STAGE_38_FINAL_REPORT.md`;
`STAGE_44_FINAL_REPORT.md`; `STAGE_51_FINAL_REPORT.md`;
`STAGE_52_FINAL_REPORT.md`.

**No earlier report was modified.**

---

## 2. Verified architecture

### 2.1 The real pipeline, end to end

**[FACT]** The production intelligence path is entirely
**transcript-observation-derived**. The extraction path is a parallel,
currently-disconnected branch.

```
Meeting.transcript  (app/models/meeting.py)
 │
 ├─ EXTRACTION BRANCH ────────────────────────────────────────────────┐
 │   ExtractionService.extract_meeting()      app/services/extraction_service.py:62
 │     └─ provider.extract(transcript, meeting_id)      [base.py:62]
 │     └─ _apply_grounding_policy()             app/services/extraction_service.py
 │          └─ locate_excerpt()                 app/extraction/grounding.py
 │     └─ persisted as JSON payload            app/repositories/sqlite_source_repositories.py
 │          (extraction_results.payload)                              │
 │                                                                   │
 │   FactReviewService                    app/services/review_service.py
 │     └─ ensure_states / confirm / reject / edit / bulk_confirm
 │          └─ fact_reviews + fact_review_revisions   (migration v8)
 │                                                                   │
 │   EffectiveFactsService                 app/services/effective_facts_service.py:78
 │     └─ get_effective_facts()  ◄── NO PRODUCTION CONSUMER                │
 │                                                                   │
 ├─ OBSERVATION BRANCH (the real intelligence spine) ──────────────┐  │
 │   EntityObservationService.observe_meeting()                      │  │
 │     app/services/entity_observation_service.py:81                 │  │
 │     └─ scans the TRANSCRIPT for participants + known entity names │  │
 │     └─ creates EntityMention(source_text = window around match)   │  │
 │     └─ ResolutionService.resolve()  (lexical candidates → policy) │  │
 │        └─ mention.entity_id set only when RESOLVED                │  │
 │                                                                 │  │
 │   CorrelationService.get_entity_correlations()                    │  │
 │     app/services/correlation_service.py:81                         │  │
 │     └─ list_by_entity_id + explicit RESOLVED filter              │  │
 │     └─ joins Meeting; orders (date, meeting, mention)            │  │
 │                                                                 │  │
 │   TemporalStateService.get_entity_timeline()                      │  │
 │     app/services/temporal_state_service.py:91                     │  │
 │     └─ interprets each observation source_text → state           │  │
 │     └─ DefaultTransitionPolicy → StateObservation timeline        │  │
 │        ├─ InsightService.get_entity_insights()                    │  │
 │        │    app/services/insight_service.py:235                    │  │
 │        │    (state change, repeated observation, staleness, …)     │  │
 │        ├─ OrganisationalMemoryService (memory facts)             │  │
 │        │    app/services/organisational_memory_service.py         │  │
 │        ├─ AttentionService.get_entity_attention()                 │  │
 │        │    app/services/attention_service.py                     │  │
 │        │    └─ InsightType → AttentionReason → REASON_SCORES      │  │
 │        ├─ ActionRecommendationService.get_entity_actions()        │  │
 │        │    app/services/action_recommendation_service.py         │  │
 │        ├─ UnifiedTimelineService.get_unified_timeline()           │  │
 │        │    app/services/unified_timeline_service.py              │  │
 │        └─ DependencyResolutionService.resolve_mention_dependencies()│
 │             app/services/dependency_resolution_service.py:139     │
 │             └─ extract_relationship_statements(mention.source_text) │
 │                  app/dependency_extraction/keyword_extractor.py    │
 │                  └─ ExplicitDependency rows                       │
 │                                                                 │  │
 │   EvidenceRetrievalService.retrieve_evidence()                   │  │
 │     app/services/evidence_retrieval_service.py                   │  │
 │     └─ builds EvidenceItem per intent (14 types)                 │  │
 │        ├─ SemanticIndexingService.index_evidence()                │  │
 │        │    app/services/semantic_indexing_service.py:93          │  │
 │        │    └─ representation "TYPE | ENTITY | SUMMARY | SOURCE_TEXT"│
 │        │         semantic_evidence_retrieval_service.py           │  │
 │        │    └─ change detection by representation_hash            │  │
 │        └─ NaturalLanguageQueryService.query()                     │  │
 │             app/services/natural_language_query_service.py:65       │  │
 │             └─ EvidenceContextBuilder.build_context()              │  │
 │                  app/services/evidence_context_builder.py:38        │  │
 │                  └─ provider.generate_answer(question, context)    │  │
 │                  └─ validate_answer_integrity()                   │  │
 │                       app/services/answer_integrity.py            │  │
 │                       └─ citation allowlist = context ids        │  │
 └─────────────────────────────────────────────────────────────────────┘
```

### 2.2 The five consumer categories, as the code actually shows them

| Category | Members (file) |
|---|---|
| **Consumes `ExtractionResult` content** | `app/services/extraction_service.py` (writes it), `app/services/review_service.py` (reads it to materialise fact state). **No other service.** |
| **Only checks that extraction *happened*** | `app/services/meeting_pipeline_orchestrator.py:172` `_require_extraction()` — a gate: "no durable extraction result → later stages may not run". It never reads extraction *content*. `app/services/processing_consistency_service.py:193` reads only `source_revision` for consistency state. |
| **Independently scans transcripts** | `app/services/entity_observation_service.py` — the sole transcript scanner for intelligence. |
| **Consumes `EntityMention` / observation records** | 16 services: `correlation_service`, `temporal_state_service`, `organisational_memory_service`, `insight_service`, `attention_service`, `action_recommendation_service`, `unified_timeline_service`, `dependency_resolution_service`, `entity_relationship_service`, `organisation_change_intelligence_service`, `portfolio_intelligence_service`, `resolution_service`, `candidate_service`, `candidate_scoring_service`, `entity_service`, `evidence_retrieval_service` (transitively). |
| **Consumes the effective-fact boundary** | **Nobody.** `EffectiveFactsService` is referenced only at its own definition (`app/services/effective_facts_service.py:78`) and in `tests/test_fact_review.py`. The `fact_reviews` / `fact_review_revisions` tables are read only by `app/repositories/sqlite_review_repository.py` and the v8 migration. |

**[FACT] The headline architectural finding:** the review → intelligence
connection does not exist in *any* partial form. There is no legacy path to
unwind, no consumer to migrate, and no index to invalidate. Stage 51 built a
policy boundary that nothing calls. Integration is greenfield, which makes it
cheap to do safely — and makes it easy to get wrong silently, because
"nothing is wired" currently looks identical to "everything is fine".

### 2.3 Two structural gaps that constrain any integration

**[FACT] Gap 1 — extracted facts have no entity linkage.**
`ExtractionResult` issues/tasks/decisions/risks carry `description`,
`evidence`, and optional `owner`/`deadline`/`severity`
(`app/models/extraction.py:204-281`). There is **no `entity_id`** on any
extracted fact. The intelligence spine, by contrast, is entirely keyed by
`entity_id`: every evidence builder, insight, attention record and timeline
entry is per-entity. A reviewed fact therefore cannot be attributed to an
entity by any existing contract.

**[FACT] Gap 2 — dependency extraction is bound to mention text.**
`DependencyResolutionService.resolve_mention_dependencies()`
(`app/services/dependency_resolution_service.py:139`) runs
`extract_relationship_statements(mention.source_text)`
(`app/dependency_extraction/keyword_extractor.py`). Dependencies are parsed
from *observation* text, never from extracted facts. Feeding a reviewed fact
into that grammar would create dependencies with no `mention_id` anchor and a
different provenance class.

---

## 3. The review policy, audited by execution

The following was **probed** against the real implementation (in-memory
repositories, no repository writes), not inferred from configuration names.

### 3.1 Effective-fact selection matrix

`EffectiveFactsService.get_effective_facts()` filters **only on review
status**. Grounding is not consulted.

| Review status | `confirmed_and_proposed` (default) | `confirmed_only` |
|---|---|---|
| `proposed` (never reviewed) | **included** | excluded |
| `confirmed` | included | included |
| `edited` | included | included |
| `rejected` | **excluded** | excluded |
| legacy record (`legacy=True`, status `proposed`) | **included** (treated as proposed) | excluded |

**[FACT]** Materialisation is implicit: `ensure_states()` creates a
`proposed` review row for every fact in a stored extraction, so merely
*having* an extraction yields proposed effective facts, with no human action.
Materialisation is idempotent — repeated reads produce one proposal revision
and a stable `fact_id`.

### 3.2 Grounding is not part of the policy — a real gap

**[FACT]** A fact whose excerpt was **never located in the transcript**
(`grounded=False`, `match_type='unverified'`) **is returned as an effective
fact** when a reviewer confirms it, and is also returned under the default
policy while merely `proposed`. The policy layer filters on status alone; no
safeguard currently prevents an unlocated excerpt from being treated as
trustworthy intelligence.

This is not a Stage 53 defect to fix here — it is the most important
**policy decision** the next stage must make, and it is recorded as
**[OPEN-1]** in §9.

### 3.3 Identity and reprocessing semantics (probed)

| Scenario | Result |
|---|---|
| Same extraction read twice | identical `fact_id`; exactly **one** proposal revision (idempotent) |
| Re-extraction, **identical** content | `fact_id` **unchanged**; review state **preserved** (confirmed stays confirmed); no duplicate proposal |
| Re-extraction, **changed description** | **new `fact_id`**; the new fact restarts as `proposed` (a decision is *not* inherited); the old revision history is retained |
| Re-extraction, **same text but shifted excerpt offsets** | **new `fact_id`** — the review decision is orphaned |

**[FACT]** `compute_fact_id` (`app/models/review.py`) hashes organisation,
meeting, fact type, description, excerpt text **and both excerpt offsets**.
Offsets are therefore part of identity.

**[FACT]** This creates a **silent-review-loss** risk: any re-extraction that
shifts an excerpt by one character produces a new fact id, so the human
decision no longer applies to what is now the same statement. The old review
row survives as history but stops describing the live fact.

### 3.4 Other verified policy facts

- **[FACT]** A review decision never mutates the extraction payload; the
  original machine values remain recoverable in `ReviewState.original_values`
  and in every revision's `previous_values`.
- **[FACT]** Evidence is immutable through the review API: the request schema
  forbids extra fields and the service rejects evidence/provenance names.
- **[FACT]** Concurrency is guarded by an optimistic `revision_version`
  check inside `apply_review` (`app/repositories/review_repository.py`,
  `app/repositories/sqlite_review_repository.py:153`); a mismatch raises
  `StaleReviewWriteError` → HTTP 409.
- **[FACT]** Isolation is enforced at the data boundary by
  `ScopedFactReviewRepository` (`app/repositories/scoped_repositories.py`):
  point reads outside the scope return `None` (mapped to 404) and writes
  carrying a foreign organisation are rejected.
- **[FACT]** `fact_reviews` is indexed by `(organisation_id, meeting_id)`
  (`app/persistence/sqlite_store.py:359`), so per-meeting listing is indexed;
  **no new index is needed** for a per-meeting adapter.
- **[FACT]** `ReviewState.source_revision` is copied from the extraction at
  materialisation time. **A review decision is not a source-revision bump**:
  a review never causes reprocessing, and a review made against revision *N*
  stays valid while the meeting moves to *N+1* — the fact simply stops
  appearing (its id changes) if the content changed.

---

## 4. Source-of-truth and conflict rules

The following rules are proposed. Each names the authoritative source, the
intended behaviour, the conflict handling, and the test that would protect it.

### 4.1 Proposed governing principle

> **Observations and reviewed facts are different kinds of statement and are
> never merged into one another.**
>
> An *observation* is "this entity was mentioned in this meeting, and this is
> the transcript window around the mention". It is machine-derived, always
> available, and always anchored to a `mention_id`.
>
> A *reviewed fact* is "a human accepted or corrected this statement about
> this meeting". It is optional, may be corrected, and is anchored to a
> `fact_id` plus the immutable excerpt and its offsets.
>
> Neither overwrites the other. Both may be presented, each labelled with
> which it is.

**[RECOMMENDATION]** This is the rule that makes the whole design tractable:
it removes the need to decide "which wins" for most conflicts, because the two
answer different questions.

### 4.2 Case-by-case rules

| # | Case | Authoritative source | Intended behaviour | Conflict handling | Required test |
|---|---|---|---|---|---|
| 1 | Extraction fact duplicates an existing entity observation | Neither overwrites the other. The observation remains the state source; the fact remains a human assertion | Both are visible, in different sections, each labelled | Detect duplication by (entity, excerpt span) — but a fact has no entity yet (see §2.3 Gap 1), so duplication is only detectable at excerpt level | Fact and observation with the same excerpt both render; neither suppresses the other |
| 2 | Two sources describe the same event differently | The observation for *state*; the reviewed fact for *human assertion* | Side-by-side; no automatic merge, no contradiction resolution | A UI-level "differs from the observation" marker, if the product wants one | Both texts are retrievable and citable; the answer cites the one the model used |
| 3 | Reviewer corrects a task's owner or deadline | The **effective** value is authoritative for *fact* consumers | The corrected value is what a fact consumer reads; the original machine value stays visible | If an observation asserts a different owner, the observation is not modified — a fact consumer sees the corrected fact, an observation consumer sees the observation | `values.owner` = corrected; `original_values.owner` = machine value; both retrievable |
| 4 | Reviewer rejects a fact that overlaps a live observation | The **observation** survives | Rejection removes the *fact* from effective facts only; the observation is untouched | A rejected fact must not be able to suppress an observation | After rejection: fact absent from effective facts; observation still produces its insight/attention/timeline entry |
| 5 | Fact confirmed while its excerpt is ungrounded | **Open** — currently the policy allows it | **[RECOMMENDATION]** a confirmed-but-ungrounded fact may be *shown* as a human assertion but must not be treated as *verified transcript evidence*; the two must remain distinguishable in every surface | Flag `grounded=False` on the evidence item and never render it as "verified" | A confirmed ungrounded fact is excluded from any "verified" set, or is explicitly labelled unverified — the choice must be **[OPEN-1]** |
| 6 | Extraction rerun produces a changed fact id | The new extraction | The new fact starts `proposed`; the old review row is history, not state | Do not carry a decision across a changed id | New id, status `proposed`, old revision history intact |
| 7 | Fact keeps its id and review state after reprocessing | The review state | Preserved when content is byte-identical; **[FACT]** currently also preserved when only *offsets* shifted? No — offsets are part of the id, so a shifted excerpt yields a new id | **[RECOMMENDATION]** separate *content identity* from *provenance identity*, so a shifted excerpt keeps the decision but re-anchors it | A shifted-excerpt re-extraction keeps the confirmed status **if** identity is redefined — currently it does not (verified, §3.3) |
| 8 | Old review remains in history after a changed extraction | The history | Retained forever; the live fact is the new one | History is append-only and never pruned | Old revisions still listable after the fact id changed |
| 9 | Same apparent fact in multiple meetings | Per-meeting facts | Two independent facts with distinct ids (meeting is in the hash) | No cross-meeting merging; the intelligence spine already correlates observations across meetings | Two meetings, same wording → two facts, two effective facts |
| 10 | Fact references an entity not yet resolved | The observation spine | The fact is **not** attributable to an entity, so it cannot enter entity-scoped intelligence | Either resolve an entity for the fact, or keep the fact meeting-scoped | A fact with no resolved entity never appears in entity insights/attention/timeline |
| 11 | A previously indexed representation becomes inconsistent with review state | The representation hash | `SemanticIndexingService` re-embeds on hash change | A review decision must invalidate the affected index records; today **no such invalidation exists** because no fact is indexed | A confirmed fact's index record is replaced/removed after the decision |
| 12 | A cached insight/timeline/answer predates a review decision | The durable source | Derived reads are recomputed from source; caches are invalidated | **[RECOMMENDATION]** review decisions must invalidate affected derived reads; today there is no path, because facts are not inputs | After a decision, a re-read reflects the decision (or is explicitly declared out of scope) |

**[OPEN-2]** Cases 1, 2 and 10 all depend on a fact→entity linkage that does
not exist (§2.3 Gap 1). Until a product decision supplies one, the honest
scope of any first integration is **meeting-scoped**, not entity-scoped.

---

## 5. Consumer-by-consumer decision matrix

### 5.1 Summary

| Consumer | Current source (verified) | Proposed source | Necessary for a first release? |
|---|---|---|---|
| Insights | Observations → timeline (`insight_service.py:235`) | Unchanged in v1; optionally a **separate** reviewed-fact insight family | **No** |
| Attention | Insights → reasons → score (`attention_service.py`) | Unchanged in v1; a reviewed task/owner/deadline signal is a **new reason**, i.e. a contract change | **No** |
| Timelines | State observations → unified timeline (`unified_timeline_service.py`) | Unchanged in v1; reviewed facts are meeting statements, not state transitions | **No** |
| Dependencies & portfolio | Mention text → keyword grammar → `ExplicitDependency` (`dependency_resolution_service.py:139`); portfolio from entities/attention (`portfolio_intelligence_service.py`) | Unchanged in v1; running the grammar over reviewed facts would create unanchored dependencies | **No** |
| Semantic index | `EvidenceRetrievalService` items → `SemanticIndexingService.index_evidence` | **+ reviewed facts as a new evidence type** | **Yes — this is the first integration** |
| NL answers | Retrieved evidence → context → provider → `answer_integrity` gate | Same, with reviewed facts present in the corpus | **Yes — follows the index** |
| Meeting processing | Extraction as a *gate* (`meeting_pipeline_orchestrator.py:172`) + source-revision stamping | Unchanged; review decisions must **not** bump source revisions or re-enqueue jobs | **No** (but needs an explicit rule) |

**[RECOMMENDATION]** The first integration is the **semantic index**, because it
is the one place where a fact can be added without changing any consumer's
semantics: the index is derived, rebuildable data; a fact becomes an
`EvidenceItem`; every downstream consumer (including the answer path) then
sees it through the **existing** retrieval and citation machinery.

### 5.2 Per-consumer detail

#### Insights
1. **Current source / entry points:** `InsightService.get_entity_insights()`
   (`app/services/insight_service.py:235`) → `TemporalStateService.get_entity_timeline()`
   (`app/services/temporal_state_service.py:91`) → `CorrelationService.get_entity_correlations()`
   (`app/services/correlation_service.py:81`) → RESOLVED `EntityMention` rows.
   Insight types are state-derived: state change, repeated observation, staleness.
2. **Proposed source:** unchanged. A reviewed fact is not a state transition and
   must not be replayed into the state machine — that would let a human
   correction silently rewrite the organisation's temporal history.
3. **Necessary for first release:** no.
4. **Data contract required:** if facts ever contribute, a **new insight type**
   (not a reuse of the existing ones) plus a per-entity link (§2.3 Gap 1).
5. **Review/grounding rules:** only `confirmed`/`edited` facts could produce
   an insight; `proposed` facts must not, or a machine suggestion becomes an
   insight with the same authority as an observation.
6. **Deduplication / precedence:** an insight derived from a fact must be
   distinguishable from an observation-derived insight; a fact must never
   suppress an observation-derived insight.
7. **Invalidation:** insight reads are recomputed per request; no cache layer
   exists, so a decision is visible on the next read — *provided* the fact is
   visible to that read path at all.
8. **Tenant isolation:** inherit the scoped repositories; a fact read must be
   organisation-scoped, never global.
9. **Backward-compatibility risk:** **high** if existing insight types are
   reused — the insight vocabulary is part of the API contract
   (`/api/v1/entities/{id}/insights`) and the frontend.
10. **Tests / acceptance:** existing insight tests unchanged and green; new
    fact-derived insights appear only for confirmed/edited facts; an
    observation-derived insight is unchanged by a fact decision.
11. **Order:** last, if ever.

#### Attention
1. **Current source:** `AttentionService.get_entity_attention()` reads
   insights, maps `InsightType → AttentionReason`, and sums
   `REASON_SCORES` (`app/services/attention_service.py`, `app/models/attention.py`).
2. **Proposed source:** unchanged in v1.
3. **Necessary for first release:** no.
4. **Data contract required:** a reviewed *task with an owner and a deadline* is
   exactly what attention should surface, but the current model has no
   task-shaped reason. Adding one is a **contract change** affecting
   `AttentionReason`, `REASON_SCORES`, the attention API and the dashboard.
5. **Review/grounding rules:** only confirmed/edited facts; grounding must be
   shown so an ungrounded fact cannot masquerade as a verified risk.
6. **Deduplication / precedence:** a fact-derived attention reason must not
   double-count an observation-derived reason for the same situation.
7. **Invalidation:** attention is recomputed per read; the affected index
   records (if facts are indexed) must be refreshed.
8. **Tenant isolation:** inherited.
9. **Backward-compatibility risk:** **high** — attention levels drive the
   dashboard, portfolio and actions surfaces.
10. **Tests:** existing attention tests green; a confirmed fact with a
    deadline raises attention only under the agreed policy; a rejected fact
    does not.
11. **Order:** after the index integration, and only with product sign-off on
    the reason vocabulary.

#### Timelines
1. **Current source:** `UnifiedTimelineService.get_unified_timeline()`
   (`app/services/unified_timeline_service.py`) merges state transitions,
   insights, memory facts and changes; events carry `related_meeting_id`,
   `event_id`, `event_metadata` and `source_mention_id`.
2. **Proposed source:** unchanged in v1.
3. **Necessary for first release:** no.
4. **Data contract required:** a reviewed fact is a *statement*, not a
   transition; mapping it onto a timeline would require a new event type and a
   time semantics decision (the fact's meeting date is known, but the
   statement's *ordering within* the meeting is not).
5. **Review/grounding rules:** confirmed/edited only; the excerpt stays
   attached.
6. **Deduplication / precedence:** a fact and an observation about the same
   meeting would both appear — acceptable, and arguably desirable, if they are
   visually distinguished.
7. **Invalidation:** timeline reads recompute; indexed facts must be
   refreshed.
8. **Tenant isolation:** inherited.
9. **Backward-compatibility risk:** **medium** — the timeline API shape is
   consumed by the entity workspace.
10. **Tests:** existing timeline tests green; a fact-based event, if added,
    carries its `fact_id` and review status.
11. **Order:** optional; meeting-scoped display is the cheaper alternative.

#### Dependencies and portfolio
1. **Current source:** dependencies are parsed from **mention** text
   (`dependency_resolution_service.py:139` →
   `extract_relationship_statements(mention.source_text)`), producing
   `ExplicitDependency` rows with a `source_mention_id`. The portfolio
   (`portfolio_intelligence_service.py`) aggregates entities, attention and
   changes.
2. **Proposed source:** unchanged in v1.
3. **Necessary for first release:** no.
4. **Data contract required:** `ExplicitDependency` is anchored to a mention.
   A fact-based dependency would need a **new anchor** (fact id) and a new
   source discriminator on the dependency record, plus a new
   `source_reference` value — and the impact graph
   (`impact_analysis_service.py`) consumes those rows.
5. **Review/grounding rules:** confirmed/edited only.
6. **Deduplication / precedence:** the same relationship could be stated by an
   observation *and* a fact; the dependency graph would show two edges with
   different provenance. The current model has no notion of "same
   relationship, two sources".
7. **Invalidation:** dependencies are persisted rows with a source revision;
   a fact-derived dependency would need its own invalidation path.
8. **Tenant isolation:** inherited via scoped repositories.
9. **Backward-compatibility risk:** **high** — the dependency graph and impact
   analysis are core intelligence surfaces with existing API contracts.
10. **Tests:** existing dependency/impact tests green; a fact-derived
    dependency, if added, is distinguishable in the graph response.
11. **Order:** only with an explicit product decision on dual-sourced edges.

#### Semantic index — the first integration
1. **Current source:** `EvidenceRetrievalService.retrieve_evidence()`
   (`app/services/evidence_retrieval_service.py`) produces `EvidenceItem`s
   (14 types) which `SemanticIndexingService.index_evidence()`
   (`app/services/semantic_indexing_service.py:93`) embeds. Change detection
   is by `representation_hash` over
   `"TYPE | ENTITY | SUMMARY | SOURCE_TEXT"`
   (`app/services/semantic_evidence_retrieval_service.py`).
2. **Proposed source:** the same retrieval path, **plus** reviewed facts
   surfaced as a **new `EvidenceType`** (e.g. `REVIEWED_FACT`) built by a
   read-only adapter over the effective-fact boundary.
3. **Necessary for first release:** **yes** — this is the smallest surface
   that makes a reviewed fact visible without touching any consumer's
   semantics.
4. **Data contract required:**
   - a new `EvidenceType.REVIEWED_FACT`;
   - an adapter producing `EvidenceItem(evidence_id, evidence_type,
     entity_id, meeting_id, mention_id=None, source_text=<excerpt>,
     timestamp=<meeting date>, summary=<effective description>,
     severity_weight, type_priority, metadata={fact_id, review_status,
     grounded, match_type, original_values}, source_reference=...)`;
   - `mention_id` stays `None` — **[FACT]** the model allows it, and a fact
     is not a mention. This is the honest way to keep the two provenance
     classes distinguishable;
   - an entry in `_INTENT_PRIORITIES` so the new type is ranked for the
     intents it should answer (currently a missing entry silently yields
     priority 99, `evidence_retrieval_service.py:_get_priority`);
   - `entity_id`: `None` until a fact→entity link exists (§2.3 Gap 1). A
     meeting-scoped fact is therefore retrievable only for org-level intents
     and for the meeting's own context.
5. **Review/grounding rules:** only facts passing the effective-fact policy;
   `grounded=False` must be visible in `metadata` and must not be rendered as
   verified.
6. **Deduplication / precedence:** the adapter must not emit a fact item that
   duplicates an existing observation item (same entity + same excerpt). The
   evidence id must be derived from the fact id so it is stable and
   collision-free against the observation-derived ids
   (`_make_evidence_id(type, entity_id, meeting_id, source_key)`).
7. **Invalidation:** **[FACT]** today a review decision changes nothing in
   the index, because no fact is indexed. Once facts are indexed, a decision
   must invalidate the affected record. The existing mechanism is
   representation-hash change detection, so a changed effective value
   produces a new hash — but the record must also be **re-indexed**, not just
   re-embedded. This needs a re-index trigger; a review decision does not
   currently schedule one.
8. **Tenant isolation:** the adapter must read through
   `ScopedFactReviewRepository`; the index record already carries
   `organisation_id`.
9. **Backward-compatibility risk:** **medium** — a new evidence type changes
   corpus composition, which changes retrieval rankings and therefore some
   answer contents. Mitigation: ship the type with a **low**
   `type_priority` (99 by default) so it is retrieved but never displaces
   observation evidence, and gate it behind a flag.
10. **Tests:** index contains no fact records before the flag is on; with the
    flag on, exactly the policy-permitted facts are indexed; a rejected fact
    is not indexed; an ungrounded fact is indexed but flagged; a second
    organisation's facts never appear; a fact's index record is replaced
    after a decision.
11. **Order:** **first**.

#### Natural-language answers
1. **Current source:** `NaturalLanguageQueryService.query()`
   (`app/services/natural_language_query_service.py:65`) →
   `retrieve_evidence` → `EvidenceContextBuilder.build_context()`
   (`app/services/evidence_context_builder.py:38`) → `provider.generate_answer`
   → `validate_answer_integrity()` (`app/services/answer_integrity.py`).
   The context renders each item as
   `[evidence_id] / Type / Date / Source / Summary / Transcript Excerpt`
   (`evidence_context_builder.py:107-120`).
2. **Proposed source:** unchanged retrieval, but the corpus now contains
   reviewed-fact items.
3. **Necessary for first release:** only after the index integration; it is a
   consequence, not a separate change.
4. **Data contract required:** none beyond the new evidence type — the
   existing context format already carries a summary *and* a transcript
   excerpt separately, which is exactly the shape needed (§7).
5. **Review/grounding rules:** the Stage 38 gate already ensures every cited
   id is in the request's context. A fact item's *summary* may be a
   human-corrected value while its *excerpt* is the original transcript text.
6. **Deduplication / precedence:** the model may cite either; the citation
   allowlist is unchanged.
7. **Invalidation:** answers are computed per request (no answer cache), so a
   decision is visible immediately — provided the index record was refreshed
   (see the index item).
8. **Tenant isolation:** inherited through the scoped repositories and the
   `X-Organisation-ID` scope.
9. **Backward-compatibility risk:** **medium** — corpus changes shift answers.
   The same flag and low-priority mitigation applies.
10. **Tests:** existing answer/citation tests green; an answer citing a fact
    item cites an id that is in the context; the ungrounded-facts path still
    abstains when the corpus is insufficient; a rejected fact never appears
    in a context.
11. **Order:** immediately after the index integration.

#### Meeting processing
1. **Current source:** `MeetingPipelineOrchestrator` uses extraction only as a
   **gate** (`_require_extraction`, `meeting_pipeline_orchestrator.py:172`);
   `ProcessingConsistencyService.get_consistency_status()`
   (`app/services/processing_consistency_service.py:170`) compares source
   revisions across extraction, mentions, dependencies and semantic evidence.
2. **Proposed source:** unchanged. A review decision is a **human assertion
   about existing extracted content**; it is not new source truth, so it must
   not bump `source_revision`, re-enqueue jobs, or re-run extraction.
3. **Necessary for first release:** no — but the *rule* must be explicit.
4. **Data contract required:** none, provided the rule is enforced by
   convention and covered by a test. **[RECOMMENDATION]** if a fact ever
   becomes an input to derived state, it needs its own revision stamping,
   separate from the meeting's source revision.
5. **Review/grounding rules:** n/a.
6. **Deduplication / precedence:** n/a.
7. **Invalidation:** a review decision must **not** enqueue a processing job.
8. **Tenant isolation:** inherited.
9. **Backward-compatibility risk:** low if the rule is respected; **high** if a
   decision silently triggers reprocessing.
10. **Tests:** a confirm/reject/edit does not change a meeting's processing
    status, revision, or job count; the consistency service output is
    unchanged by a decision.
11. **Order:** enforced from the first integration (a test, not a code change).

---

## 6. Grounding, review-policy and answer-integrity implications

### 6.1 The distinctions that must survive integration

**[FACT]** Today these are separate mechanisms and must stay separate:

| Distinction | Mechanism that enforces it | What integration must not break |
|---|---|---|
| Human confirmation ≠ proof the excerpt was located | `Evidence.grounded` / `match_type` (Stage 37) are **never written** by the review API | A fact item must carry its grounding flags unchanged; confirmation must not flip `grounded` |
| Grounding locates a span; it does not prove meaning | `locate_excerpt()` returns a *match*, not a verdict on semantics | No consumer may treat `grounded=True` as "the claim is true" |
| A corrected value stays distinguishable from the machine value | `ReviewState.original_values` + revision `previous_values` | A fact item's summary may be the corrected value, but the machine value must remain retrievable and labelled |
| A citation references evidence actually available | `answer_integrity.validate_answer_integrity()` allowlist = `context.evidence_ids_in_context` | The allowlist must not be widened to admit fact ids outside the context |
| Rejected facts must not come back | Nothing today, because facts are not indexed | Once indexed, a rejection must invalidate the record — see §7.4 |
| Abstention still works | `answer_integrity` replaces an uncited answer with the fixed message | Unchanged |

### 6.2 How an answer can cite a transcript excerpt *and* a human-corrected value

**[FACT]** The context format already separates them
(`evidence_context_builder.py:107-120`):

```
[<evidence_id>]
Type: REVIEWED_FACT
Date: <meeting date>
Source: Reviewed fact · Meeting: <title>
Summary: <effective (human) description>
Transcript Excerpt: "<original excerpt text>"
```

A model answering from this item can state the corrected value in the prose
and cite the evidence id, while the *transcript excerpt* line still shows the
literal transcript text. The excerpt is never rewritten by a correction, so
the context never claims the transcript contains the corrected words.

**[RECOMMENDATION]** Additionally carry the original machine value in the fact
item's `metadata`, so a model can distinguish "the human corrected this" from
"this is what the transcript says", and render the distinction in the UI.

### 6.3 What must not change

**[RECOMMENDATION]** The following are explicitly out of bounds for the
integration stages, and should be guarded by regression tests that fail if
they change:

- the citation allowlist in `answer_integrity` (no widening);
- the fixed uncited-answer message and the abstention path;
- the grounding fields on evidence;
- the `EvidenceItem` shape (additive only);
- the review state machine, its states, and its revision history;
- the extraction payload (never rewritten by a review decision).

---

## 7. Recommended incremental implementation order

### 7.0 Guiding decision

**[RECOMMENDATION]** Do **not** wire facts into insights, attention, timelines,
dependencies or portfolio. Those are observation-derived, entity-keyed, and
contract-bearing. The two safe surfaces are the **semantic index** (derived,
rebuildable) and the **answer path** (which consumes the index through existing
machinery). A feature flag, default **off**, keeps current behaviour byte-identical until a maintainer turns it on.

### 7.1 Proposed stages

| Stage | Scope | Why this is the smallest safe unit | Rollback |
|---|---|---|---|
| **A — read-only adapter** | A `ReviewedFactAdapter` that turns effective facts into `EvidenceItem`s. No consumer reads it. New `EvidenceType.REVIEWED_FACT`. | Proves the mapping, policy filtering, tenant scoping and grounding labelling with **zero** effect on any existing surface. Nothing can regress because nothing consumes it. | Delete the adapter. No data touched. |
| **B — flag + index** | Behind `REVIEWED_FACTS_IN_INTELLIGENCE=off\|indexed`, the adapter's items are indexed. Requires: a representation change (hence a `representation_version` bump and a **full re-embed** of the corpus) and an index-record refresh on decision. | The first real behaviour change, but it lands in derived data that is rebuildable. With the flag off, nothing changes. | Flip the flag off. The corpus is re-derived from source; no review history or extraction is touched. |
| **C — answers** | No code change is strictly required — the answer path already retrieves whatever the corpus holds. What is required is **verification** that a fact item behaves correctly in a context, plus the abstention interaction. | Separating "the corpus contains facts" from "answers surface them" keeps the risky part (ranking/answer shift) measurable and independently revertible. | Flip the flag off; the corpus returns to observation-only. |
| **D — meeting-scoped review surface** | Show effective facts inside the meeting view (Stage 52 already provides the review UI; this would show the *effective* view of a meeting's facts). | Useful without touching intelligence semantics. | Frontend-only revert. |
| **E — entity-scoped integration** | Requires the fact→entity link (§2.3 Gap 1) and a product decision on precedence. | Not safe without the missing link. | N/A — not started. |
| **F — attention/insights/timeline/dependencies** | Each is a contract change. | Product decisions required first. | N/A — not started. |

### 7.2 Required contracts for Stage A

**[RECOMMENDATION]** Stage A needs:
- `app/services/reviewed_fact_adapter.py` (new): reads through the scoped
  review repository and the effective-fact boundary; returns `EvidenceItem`s.
- `EvidenceType.REVIEWED_FACT` (additive enum member).
- `_INTENT_PRIORITIES` entries for the new type (or deliberately none, which
  yields priority 99).
- No schema change: `fact_reviews` already holds the fact type, effective and
  original values, excerpt, offsets, match metadata, `grounded`, `legacy`,
  `source_revision`, reviewer and timestamp, and is indexed by
  `(organisation_id, meeting_id)`.

### 7.3 Is a schema change genuinely necessary?

**[FACT]** **No, not for Stage A or B.** Everything an adapter needs is
already in `fact_reviews`. Two optional refinements, for later and only if
measured as necessary:
- an index on `fact_reviews(organisation_id, fact_type, status)` for
  policy-filtered listings at scale;
- a `lineage_key` column that identifies a fact across excerpt-offset
  changes (§4.2 case 7), which would need a migration and a backfill.

### 7.4 Behaviour of pre-existing data

**[RECOMMENDATION]** With the flag off, **nothing** changes: no fact is
indexed, no corpus record is altered, no answer changes. With the flag on:
- facts from meetings extracted before the flag existed are included on the
  same terms as new ones (they materialise as `proposed`, so under the default
  policy they are included, and under `confirmed_only` they are not);
- legacy records stay distinguishable via `legacy=True`;
- an ungrounded fact is indexed **with its flag set**, never as verified.

### 7.5 Review-policy changes vs cached/indexed records

**[FACT]** The index detects change by `representation_hash`. A policy change
(for example switching `INTELLIGENCE_INCLUDE`) does **not** change any
representation, so **no record would be removed or re-ranked** — the corpus
would keep containing fact records that the policy now excludes. The index
must therefore gain a **policy-aware** invalidation: either the fact's
review status is part of the representation (so a status change alters the
hash and forces re-indexing), or a policy change triggers a corpus rebuild.

**[RECOMMENDATION]** Include the review status and the policy name in the
fact item's representation. That makes a decision change the hash, which the
existing mechanism already detects and re-embeds. This is the single most
important non-obvious requirement in the whole integration.

### 7.6 Feature flag

**[RECOMMENDATION]** `REVIEWED_FACTS_IN_INTELLIGENCE`, values `off` (default)
and `indexed`. Default **off**: the current behaviour is what every existing
test and every customer surface expects. The flag must be a single, documented
environment variable read in one place, consistent with
`EXTRACTION_GROUNDING_MODE` / `INTELLIGENCE_INCLUDE` conventions.

### 7.7 Rollback that destroys nothing

**[RECOMMENDATION]** Turning the flag off and rebuilding the derived corpus
restores the previous behaviour. Review history (`fact_review_revisions`),
the current review state, and the original extraction payloads are never
modified by the integration, so rollback cannot lose a human decision. The
rebuild is derived-data work only.

### 7.8 Migration and reprocessing

**[RECOMMENDATION]** No production migration in Stage A/B. If the
representation changes (it must, for the new evidence type), the semantic
corpus must be **rebuilt** — the index is derived data and the pipeline
already supports re-deriving it from source. Meetings do **not** need to be
re-extracted: a fact's content and grounding already exist in
`extraction_results` and `fact_reviews`.

### 7.9 Tests proving unchanged behaviour stays compatible

**[RECOMMENDATION]** Every stage must keep the **existing** suites green
without modification (backend 1209, frontend 240, E2E 53 as recorded), plus:
- flag off → corpus contains no fact records (byte-identical corpus to today);
- flag on → corpus contains exactly the policy-permitted facts;
- a rejected fact never appears in a corpus, a context, or an answer;
- an ungrounded fact never appears as verified;
- one organisation's facts never appear in another organisation's corpus,
  context, or answer;
- a review decision changes no meeting's processing status, revision, or job
  count;
- a decision changes the affected index record (hash change), and the answer
  path sees the new state on the next read.

---

## 8. Acceptance criteria and regression tests per proposed stage

| Stage | Acceptance criteria | Regression tests |
|---|---|---|
| **A** | Adapter maps only policy-permitted facts; every item carries `fact_id`, `review_status`, `grounded`, `original_values`; `mention_id` is `None`; no consumer changed | New unit tests for the adapter; **existing** backend/frontend/E2E suites unchanged and green; corpus with flag off is identical to today (byte-level comparison of the item set) |
| **B** | Flag on → facts indexed with `type_priority` 99 and `entity_id=None`; flag off → no fact records; a decision re-indexes the affected record; a policy change removes or re-ranks the record | Index-level tests for both flag states; re-index-on-decision test; policy-switch test; cross-organisation isolation test; existing suites green |
| **C** | An answer may cite a fact item; the citation allowlist is unchanged; a rejected fact is absent from every context; abstention still fires when the corpus is insufficient | Answer/citation tests including a fact-bearing context; the existing Stage 38 citation-gate tests unchanged and green |
| **D** | The meeting view shows effective values beside original values, with review status and grounding | Frontend tests; existing Ask/meeting tests green |
| **E** | Requires the fact→entity link and a product decision | Not specified until **[OPEN-2]** is resolved |
| **F** | Requires per-consumer contract decisions | Not specified until **[OPEN-3]** is resolved |

---

## 9. Open product decisions and unresolved technical risks

### 9.1 Open decisions (product owner)

**[OPEN-1] Does a human confirmation of an unlocated excerpt make it usable?**
**[FACT]** Today the effective-fact policy ignores grounding, so a confirmed
ungrounded fact is returned as an effective fact (§3.2). Options: (a) keep it
usable but always labelled unverified; (b) exclude ungrounded facts from every
"trusted" set and treat them as human assertions only; (c) require grounding
for confirmation to have any effect. **[RECOMMENDATION]** (b) — a human
judgement about a quotation is worth keeping, but it must never be counted as
*transcript-verified* evidence.

**[OPEN-2] What links a reviewed fact to a canonical entity?**
**[FACT]** Extracted facts have no `entity_id` (§2.3 Gap 1). Without a link,
facts are meeting-scoped only, and cannot enter entity-scoped intelligence
(insights, attention, timelines, dependencies, portfolio). Options: (a) reuse
the existing mention-resolution machinery by materialising a fact as a
mention-like record; (b) resolve an entity for a fact at review time and
store it on the review row; (c) keep facts meeting-scoped permanently.
**[RECOMMENDATION]** (c) for the first release, (b) only if product wants
entity-scoped facts.

**[OPEN-3] Which fact types map to which intelligence semantics?**
**[FACT]** The current models give `owner`/`deadline` to tasks and `severity`
to risks; issues and decisions carry only a description. Attention reasons,
insight types and timeline event types are fixed vocabularies. Deciding
whether a reviewed *task with a deadline* should raise attention, and how a
reviewed *risk* differs from an observation-derived risk, is a domain decision
that code cannot settle. **No semantics should be invented for it.**

**[OPEN-4] May a review decision override observation-derived state?**
**[RECOMMENDATION]** No. Observations are the state source; facts are human
assertions. If a reviewer believes the state is wrong, the fix is to correct
the observation, not to let a fact rewrite state.

**[OPEN-5] Should a review survive a re-extraction that changes only excerpt
offsets?**
**[FACT]** Offsets are part of the fact identity, so today it does not
(§3.3). Options: (a) keep as-is (a decision is lost, loudly, because the
fact id changed and the history still shows the old review); (b) introduce a
content-only lineage key so the decision survives re-anchoring.

**[OPEN-6] Does a review decision bump the meeting's source revision?**
**[RECOMMENDATION]** No (§5.2, meeting processing). A decision is not new
source truth.

### 9.2 Technical risks

| Risk | Evidence | Mitigation |
|---|---|---|
| Silent review loss on re-extraction | §3.3 (offsets in the identity hash) | Lineage key (**[OPEN-5]**), or an explicit "this fact changed and needs re-review" signal |
| Ungrounded facts treated as verified | §3.2 | **[OPEN-1]**; adapter must carry `grounded` and never imply verification |
| Corpus drift changing answers | §5.2 semantic index | Low `type_priority` (99), flag default off, ranking regression test |
| Policy change leaving stale index records | §7.5 | Include review status + policy in the representation so the hash changes |
| Fact/observation duplication in answers | §4.2 cases 1–2 | Distinct evidence type, `mention_id=None`, dedupe by (entity, excerpt) where an entity exists |
| Cross-organisation leakage via a new adapter | §3.4 | Adapter reads only through `ScopedFactReviewRepository`; index records already carry `organisation_id`; add an isolation test |
| Re-embedding cost after a representation change | §5.2 semantic index | Representation bump implies a full re-embed; schedule it, do it once, and measure it |
| Scope creep into the observation spine | §2.2 | The decision matrix marks every observation-derived consumer "not for v1" |

---

## 10. Proposed next-stage scope

**[RECOMMENDATION]** A single, independently verifiable stage:

> **Stage 53A — read-only reviewed-fact evidence adapter.**
>
> 1. `app/services/reviewed_fact_adapter.py`: a read-only adapter that maps
>    policy-permitted effective facts into `EvidenceItem`s, carrying
>    `fact_id`, `review_status`, `grounded`, `match_type`,
>    `original_values`, and `mention_id=None`.
> 2. `EvidenceType.REVIEWED_FACT` (additive).
> 3. A deliberate decision (recorded in the report) on **[OPEN-1]** for
>    ungrounded facts, implemented in the adapter only — **no change to
>    `EffectiveFactsService` policy semantics**, which stays as Stage 51
>    defined it unless the product decides otherwise.
> 4. `REVIEWED_FACTS_IN_INTELLIGENCE=off|indexed`, default **off**, read in
>    one place.
> 5. Unit tests for the adapter: policy filtering, grounding labelling,
>    tenant isolation, original-vs-effective values, determinism, and the
>    no-consumption guarantee (the adapter is not yet read by any consumer).
> 6. A test proving the corpus is **unchanged** while the flag is off.

Explicitly **not** in that stage: wiring the adapter into the semantic index
(Stage B), into answers (Stage C), into any observation-derived consumer, any
schema migration, any change to the review state machine, the citation
allowlist, the abstention path, or the evaluation gold data.

The stage is small enough to implement and verify on its own, and it produces
the artefact the next stage actually needs: a tested, policy-aware, tenant-safe
mapping from reviewed facts to evidence items — without changing any behaviour
that a user can currently observe.

---

## 11. Final Git status and preservation confirmation

**[FACT]** Final state at the end of this stage:

| Item | Value |
|---|---|
| HEAD | `91a67bde87c9919dce9962174677ead89f80b0bb` (`91a67bd`) — **unchanged** |
| Modified tracked files | 5 (unchanged: `frontend/src/api/keys.ts`, `frontend/src/api/reviews.ts`, `frontend/src/app/router.tsx`, `frontend/src/auth/permissions.ts`, `frontend/src/features/meetings/MeetingDetailSections.tsx`) |
| Untracked entries | 10 — the 9 pre-existing ones plus this report |
| `git diff --stat` | `5 files changed, 64 insertions(+), 21 deletions(-)` — unchanged from the start of this stage |
| `git diff --cached --stat` | empty — nothing staged |

**Preservation confirmation:** no application code, frontend code, test
implementation, schema migration, API contract, review state, or evaluation gold
data was modified. No earlier stage report was modified. The only file written
by this stage is `STAGE_53_ARCHITECTURE_REPORT.md`.

**Operations not performed:** no stage, commit, push, tag, deploy, reset,
restore, stash, or clean. No Stage 54 or later work was started.

**Audit method note:** the policy and identity findings in §3 were established
by executing the real `FactReviewService` and `EffectiveFactsService` against
in-memory repositories in a throwaway script outside the repository. No
repository file was written by those probes, and no production data was
touched.
