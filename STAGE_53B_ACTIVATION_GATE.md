# Stage 53B.1 — Reviewed-Fact Activation Gate

Assessment only. Nothing here was implemented: no code, test, configuration,
migration, environment or gold-data change was made, the feature flag stays
`off`, and nothing was staged, committed, pushed or tagged. Every claim in
chapters 2–4 is grounded in the actual repository and annotated
[VERIFIED] or [PROPOSED]. No evaluation result is invented; where a number
exists, it is a result this repository has already produced and can reproduce.

---

## 1. Executive recommendation

**Assessment verdict: technically eligible for activation, not yet
recommended.** The Stage 53B chain (review decision → effective-fact policy →
eligibility-gated sync → derived-data index → retrieval resolution → honest
context labelling → Stage 38 citation gate) is complete, tenant-scoped and
observation-priority-preserving [VERIFIED]. Its existing retrieval
boundaries do fail closed — a record the resolver cannot vouch for, a stale
representation, or another organisation's record is dropped rather than
served — but the eligibility boundary does **not** yet check grounding, so
an ungrounded-but-reviewed fact is not among the cases those guards reject
(§2.5, the one structural gap the rest of this report resolves). The
remaining blockers are therefore one structural policy gap plus evaluative
and procedural steps:

1. **A missing grounding gate at the eligibility boundary.** The current
   eligibility path (status-only, default `confirmed_and_proposed`) admits
   an **ungrounded but human-confirmed** fact into the answer context, where
   its citation would pass Stage 38 validation ("in this request's evidence
   set") while the asserted excerpt was never located in any transcript
   [VERIFIED — traced in §2.5 gap 1 and table row 4]. This is the single
   strongest argument to withhold activation until a policy decision is
   made (§3, Option B).
2. **No run measurement exists to activate against.** The evaluation harness
   is real and reusable [VERIFIED — §4.1], but `evals/baseline.json` does not
   exist, all gold labels are `draft`, and the Q&A dev split contains 4 cases
   (2 answerable, 1 unanswerable, 1 isolation) [VERIFIED]. Any "pass"
   declared today would be unmeasured, which is exactly what this stage
   exists to prevent.
3. **Entity-specific questions are structurally unreachable.** Reviewed facts
   carry `entity_id=None`, so "what is Priya's deadline on the gateway work?"
   can only be answered by luck of lexical similarity, not by entity linkage
   [VERIFIED]. A first consumer of reviewed-fact evidence must therefore be
   meeting-anchored Q&A, not entity-centric intelligence (§6).

**Recommendation (not implemented):** defer enabling
`REVIEWED_FACTS_IN_INTELLIGENCE=indexed` until (a) the product owner
ratifies a grounding-gated eligibility policy (§3, Option B),
(b) the §4 evaluation plan has been run and its go gates met on the dev
split, and (c) the Stage 38-cited Q&A path is confirmed as the first
consumer (§6). Until then this is exactly the state the repository is in
now: review + grounding machinery fully usable, retrieval inert by flag.

---

## 2. Verified current data flow

The trace below follows the actual request path in the repository as of
HEAD `c43d1673`. Line references point into the named files.

### 2.1 From review decision to eligibility

- `FactReviewService` owns the state machine (`proposed → confirmed | edited |
  rejected`, append-only revisions, optimistic `revision_version`) [VERIFIED].
- **`EffectiveFactsService` is the ONE eligibility choke point** [VERIFIED —
  `app/services/effective_facts_service.py`]. Under the default
  `INTELLIGENCE_INCLUDE=confirmed_and_proposed`, statuses `proposed`,
  `confirmed`, `edited` are included; `rejected` is excluded by *every*
  policy. Legacy records (predating review rows) are treated as `proposed`.
  Grounding is carried through unchanged: "a human review can change the
  structured fields of a fact, but it cannot make an ungrounded excerpt look
  verified" (module docstring; behaviour, not aspiration — `grounded`,
  `match_type`, `match_score` ride on `ReviewState` untouched by review
  writes).

### 2.2 Eligibility → index population

- `ReviewedFactAdapter` maps effective facts to `EvidenceItem`s with
  `evidence_type=REVIEWED_FACT`, `entity_id=None`, `mention_id=None`,
  `severity_weight=0`, **`type_priority=99`** (lowest retrieval priority),
  a stable `evidence_id` derived from `(type, fact_id, meeting_id)` so it can
  never collide with an observation-derived id, metadata carrying
  `provenance` (`reviewed_fact` vs `ai_proposed_fact`), the full grounding
  verdict, `legacy`, and **both** `effective_values` and `original_values`
  [VERIFIED — `app/services/reviewed_fact_adapter.py:169-244`].
- `ReviewedFactIndexService.sync_meeting/_organisation` indexes the adapter's
  *current* items. A record persists under the composite key
  `(organisation_id, evidence_id, embedding_model, representation_version)`;
  the representation hash is a *column* of the record, not part of the key
  [VERIFIED — `app/repositories/semantic_index_repository.py:357-369, 404-407`]. Deduplication is behavioural, not key-shaped: `index_evidence`
  looks up the existing record under that key and, when the representation
  hash is unchanged, reuses the existing embedding instead of writing
  [VERIFIED — `app/services/semantic_indexing_service.py:174-207, 225-244`].
- **Representation freshness, traced scenario by scenario** (all VERIFIED).
  The retrieval gate is the single enforcement point: `search_persisted`
  recomputes the representation hash from the item *it will actually use* —
  for a reviewed fact, the resolver's freshly derived item built from the
  *current* effective facts — and drops the record when the stored hash
  differs [VERIFIED — `app/services/semantic_evidence_retrieval_service.py:371-375`;
  `app/services/reviewed_fact_resolver.py:90-99`]. Which value types change
  the hash: an edited description changes the summary, a status-only
  decision (e.g. plain confirm) changes the provenance suffix, an
  owner/deadline/severity correction changes the structured suffix, and the
  grounding verdict rides along — all inside one deterministic representation
  (`app/services/semantic_evidence_retrieval_service.py:498-523`).

  1. **Edit committed, post-commit sync succeeds.** Every real decision
     fires a best-effort post-commit hook that runs `sync_meeting` after
     the durable write (`app/api/reviews.py:147-166`;
     `app/services/review_service.py:440-468`; an idempotent no-op decision
     does not reconcile again — `tests/test_reviewed_fact_index.py:861-870`).
     At sync, `index_evidence` re-embeds the changed representation and
     **replaces the record in place** — same composite key, new hash, new
     embedding, *no record added* [VERIFIED —
     `test_confirming_a_fact_updates_its_indexed_representation` /
     `test_editing_a_fact_updates_its_indexed_representation`,
     `tests/test_reviewed_fact_index.py:576-611`, whose asserted outcome is
     that the record set is identical before and after and only the hash
     changed]. From then on the resolver's current item hash equals the
     stored hash: the updated fact is retrievable with its current values
     and the previous embedding no longer exists anywhere (`test_retrieval_serves_the_corrected_structured_values`,
     `tests/test_reviewed_fact_index.py:1431-1456`).
  2. **Fact changed, sync failed / not yet run.** The stale record remains
     stored, but the resolver derives only *current* items and the
     recomputed current hash cannot equal the stored old hash — the hash
     gate drops the record. The changed fact therefore reaches the answer
     in **neither** its old values (the resolver never derives them) **nor**
     the new ones (no record matches): it is absent from retrieval, never
     mis-served as stale, while its unchanged siblings stay retrievable
     [VERIFIED — `test_a_stale_record_fails_the_current_eligibility_validation`, `tests/test_reviewed_fact_index.py:644-670`]. A sync that
     ran but failed part-way makes the same guarantee observable
     end-to-end: `result.failed == 1`, `unchanged == 3`, `indexed == 0`,
     and the stale record "is still on disk, but it can never be served"
     [VERIFIED — `test_a_failed_index_sync_cannot_make_stale_facts_reachable`, `tests/test_reviewed_fact_index.py:800-834`]. The
     committed review decision itself is unaffected by the sync failure
     (`test_a_failing_integration_never_rolls_back_a_committed_decision`,
     `tests/test_reviewed_fact_index.py:915-929`).
  3. **Persisted hash ≠ current representation, for any reason.** The
     record is excluded at rehydration, fail-closed. `check_consistency`
     *diagnoses* ("Stale representation hash") but never repairs — repair
     belongs to the next sync, not to a background reaper [VERIFIED —
     `app/services/semantic_indexing_service.py:433-438`].
  4. **The next successful sync reconciles the change.** `index_evidence`
     re-embeds exactly the changed representations and updates the affected
     records in place; unchanged facts report `unchanged` and claim no
     write; no-longer-permitted facts are removed (model/version-key cleanup verified separately in `TestCrossModelCleanup`). From that moment the
     corrected values are retrievable and flow into the full query path
     [VERIFIED — `test_the_full_query_path_carries_the_correction_into_the_context`, `tests/test_reviewed_fact_index.py:1458-1481`].

  Net statement: **a successful sync is required before an edited fact's
  current representation becomes retrievable; there is no read-time bridge
  from a stale record to the current fact.** The normal flow is
  near-immediate because of the post-commit hook, but the hook is
  best-effort, so the strictly correct guarantee is the one above.
- Sync is gated by `REVIEWED_FACTS_IN_INTELLIGENCE=indexed` via
  `Settings.reviewed_facts_indexed`; the current configured value is **`off`**
  [VERIFIED — `app/core/config.py:138, 251-259`; `.env.example` line
  `# REVIEWED_FACTS_IN_INTELLIGENCE=off`].

### 2.3 Eligibility → retrieval → answer

- At query time both the hybrid retrieval service and the lexical fallback
  receive a **per-request, tenant-scoped `ReviewedFactResolver`** [VERIFIED —
  `app/api/query.py:165-184, 210-228`].
- `search_persisted` first tries the observation corpus (`source_lookup`),
  and only when the corpus does not vouch for a record consults the resolver;
  "a resolver that raises, returns None, or cannot vouch for a record simply
  leaves that record excluded: the index is derived data and never the
  authority on whether a record is still eligible" (fail closed) [VERIFIED —
  `app/services/semantic_evidence_retrieval_service.py:301-393`].
  The resolver re-derives the meeting's **currently eligible** facts through
  `derive_effective_facts` (read-only, never materialising rows) and serves
  only exact `(evidence_id, current facts)` matches [VERIFIED —
  `app/services/reviewed_fact_resolver.py`].
- **Observation priority is a hard selection rule, not a rank tiebreak**:
  `_select_candidates` picks every matched observation candidate before any
  `REVIEWED_FACT` candidate (both similarity-ordered within their group) so a
  reviewed fact can never consume a top-k slot an observation would have
  filled; both rankers additionally order reviewed facts last via
  `type_priority=99` [VERIFIED —
  `app/services/semantic_evidence_retrieval_service.py:381-433`;
  `app/services/hybrid_evidence_retrieval_service.py` structured-priority
  merge + `type_priority ASC` sort].
- `EvidenceContextBuilder._format_reviewed_fact` renders the context line
  explicitly: review verdict (confirmed/edited by a human reviewer, or
  "machine suggestion, not yet human-reviewed", or "legacy record … no human
  decision"), grounding verdict ("excerpt located in the transcript" /
  "excerpt NOT located in the transcript (unverified)") / "Grounding:
  unknown"), effective value labelled as an assertion (never quoted), and the
  original extracted value shown whenever it differs — for description,
  owner, deadline and severity [VERIFIED —
  `app/services/evidence_context_builder.py:39-131`].
- Stage 38 `validate_answer_integrity` remains the single answer boundary:
  only `[12-hex]` tokens shaped like ThreadLine evidence ids count as
  markers, cited ids must belong to *this request's* supplied evidence set,
  otherwise the answer is withheld behind `UNCITED_ANSWER_MESSAGE` with the
  evidence retained; abstention reasons are a closed vocabulary
  (`no_evidence`, `unclear_intent`, `uncited_answer`,
  `provider_marked_insufficient`) [VERIFIED —
  `app/services/answer_integrity.py`].

### 2.4 The nine eligibility cases

| # | Case | Handling today [VERIFIED, unless noted] |
|---|---|---|
| 1 | Proposed + grounded | Effective under default policy → indexed / resolvable. Context marks "machine suggestion, not yet human-reviewed" + "excerpt located". Honest: an AI proposal is retrievable, visibly unreviewed. |
| 2 | Proposed + ungrounded | Effective under default policy → retrievable. Context marks "not yet human-reviewed" AND "excerpt NOT located (unverified)". **The answer would still be citable** since Stage 38 checks in-context validity, not transcript anchoring. No policy stops it. |
| 3 | Confirmed/edited + grounded | Eligible, `provenance=reviewed_fact`, effective (human) values used, original values shown when they differ. This is the well-lit case the whole chain was built for. |
| 4 | Confirmed/edited + ungrounded | Eligible under status-only policy. Context correctly labels the fact "excerpt NOT located (unverified)", but nothing forces abstention or exclusion: **a human vouched for an excerpt nobody ever located**, and the answer can cite it with Stage 38 declaring the citation valid. **This is the conflation point of §2.5.** |
| 5 | Rejected | Never effective (`effective_facts_service` guarantees it for every policy); resolver re-derives current facts, so a rejected fact's index record cannot rehydrate; a rejected fact can reach an answer only if the human rejected it *after* an answer was produced (next request excludes it). |
| 6 | Missing / stale / changed representation | The hash gate drops any record whose stored fingerprint differs from the current representation ([VERIFIED], §2.2 scenario 3): between an edit and the next successful sync the changed fact is absent from retrieval — never mis-served as stale — while its unchanged siblings stay retrievable; a successful sync replaces the record in place (same key, new hash, new embedding) and makes the corrected fact retrievable. No stale-hash litter exists under the active model/version key; records under superseded model/version keys are removed by the sync cleanup, and a never-resynced stale record stays unresolvable, not served. [VERIFIED — §2.2 scenarios 2–4] |
| 7 | Corrected structured values (owner/deadline/severity) | Deterministic fingerprint covers corrected values (Stage 53B audit follow-up): a correction changes the representation, the post-commit hook sync re-embeds and replaces the record in place, and retrieval then serves the corrected values; context renders effective value + separate `Original Extracted …` line [VERIFIED — §2.2 scenarios 1 and 4]. |
| 8 | Contradictions (reviewed fact vs observation evidence) | No cross-source deduplication or arbitration exists — deliberately (entity linkage absent; adapter's scope boundaries). A confirmed-but-wrong fact can sit next to the contradicting observation in the same context; observation priority guarantees the observation is retained under retrieval pressure, and per-item review/grounding labels let the model (and the reader) see both provenances. There is **no mechanism that flags a contradiction as a contradiction** — it is surfaced only as juxtaposed labelled evidence. [VERIFIED] |
| 9 | Cross-organisation boundaries | Vector search is tenant-filtered AND every returned record is re-checked against the scope; production paths pass `organisation_id` [VERIFIED]. The resolver builds from `ctx.repos`, the org boundary including fact identity (`fact_id` is organisation-derived); a foreign-org fact id cannot satisfy it. Stage 44's QA harness measures this at the real HTTP boundary with dedicated isolation probes [VERIFIED — `evals/README.md`]. |

### 2.5 Grounding versus truth, and where the two are at risk of conflation

**Grounding is a locatability fact, not a truth fact.** A fact is grounded
when its excerpt was located in the transcript under Stage 37 (exact,
normalised or fuzzy above threshold). It says nothing about whether the
assertion itself is *true* — extraction can carefully quote a hedge and treat
it as a commitment; only the review workflow renders human judgement, and
even a human-confirmed fact is confirmed *about the excerpt*, not verified
against external reality.

Places where eligibility (status) and grounding are deliberately kept apart
[VERIFIED]:

- `effective_facts_service` — status is the only filter; the grounding
  verdict is preserved and never overwritten by a review decision.
- `reviewed_fact_adapter` — copies `grounded/match_type/match_score` through
  unchanged and exposes `transcript_verified = bool(state.grounded)`.
- `evidence_context_builder` — renders the grounding verdict as an explicit,
  independent line (never derived from review status).

Places where an unsafe assumption can still enter [VERIFIED gaps, not bugs]:

1. **Eligibility is status-only at query time.** `ReviewedFactResolver`
   re-checks *current effective facts* (status) but never rejects on
   `grounded=False`. Combined with Stage 38's in-context citation model, an
   ungrounded confirmed fact is **fully answerable and citable**: the answer
   looks evidence-backed while nothing anchors it to the transcript. The
   only safety nets are honest labelling in the context and the model's
   degree of compliance with the label — not a guarantee.
2. **`_make_evidence_id` includes the fact id, not the excerpt.** Two facts
   whose *content changed* across re-extractions share an evidence id unless
   the fact id changes; hash equality (not eligibility) is what keeps the
   stale story out. Correct today, because the hash recomputation is
   mandatory on the retrieval path; would be unsafe if any consumer skipped
   the hash check. Nothing does [VERIFIED].
3. **Legacy records.** Records predating grounding are labelled
   `match_type='legacy'` and are *never* presented as verified [VERIFIED,
   Stage 37]. Under the current status-only policy, however, a legacy fact
   **is** eligible (legacy is `proposed`) — retrievable with
   "Grounding: unknown"-class labelling. Under a grounding-gated policy
   (Option B) the entire legacy corpus becomes ineligible by design. Both
   directions are defensible; which one ships is a product decision (§5).

**Verdict for §2:** the chain is sound *as evidence plumbing*; the one
unsafe assumption is the absence of a grounding gate at eligibility time —
the item that §1 recommends resolving before activation.

---

## 3. Eligibility-policy comparison and recommendation

Three policies are compared. All are expressed at the same boundary
(`EffectiveFactsService` + `ReviewedFactAdapter` + `ReviewedFactResolver`);
all are compatible with the existing API contracts (no response shape
changes; the flag and `INTELLIGENCE_INCLUDE` semantics are untouched in all
options) [VERIFIED — the contracts themselves, verified across the Stage 53B
remediation].

### Option A — Status-only (current default behaviour)

| | |
|---|---|
| Who is indexed | Every fact effective under `INTELLIGENCE_INCLUDE` (default `confirmed_and_proposed`, incl. legacy-as-proposed), regardless of grounding. |
| Proposed facts | Included (default policy). |
| Rejections / edits | Excluded / effective-values-updated through the normal resolver path. |
| Failure modes | The §2.5 case-4 hole: confirmed-but-ungrounded facts are answerable & citable. Legacy facts resolve. Simply "turn the flag on" costs nothing to ship. |
| Operational cost | Lowest — policy machinery already exists and is exercised by the review suites. |
| Compatible with today | Yes, byte-for-byte. |

### Option B — Grounding-gated status policy (RECOMMENDED)

| | |
|---|---|
| Who is indexed | Facts effective under `INTELLIGENCE_INCLUDE` **AND** `grounded=True` (Stage 37 verdict, any match type above threshold). |
| Proposed facts | Included iff grounded (unchanged default policy on the status axis; grounding is the *second, independent* gate — confirmed-but-ungrounded is excluded, proposed-but-grounded is included, preserving the audit trail exactly as the context labelling already supports "machine suggestion, not yet human-reviewed" + "excerpt located"). |
| Rejections / edits | Rejections stay excluded; an edit re-embeds and replaces the fact's record in place (§2.2 scenario 1), and the fact must satisfy the grounding gate on every eligibility read. A review edit never *changes* the grounding verdict — grounding rides on the stored evidence and Stage 37 state is immutable to review — so the gate can neither be satisfied nor defeated by a review action; it tracks extraction-side state only. |
| Failure modes | (a) Legacy, pre-grounding facts (the whole history ingested before Stage 37) become ineligible — the §2.5 gap-3 case; a re-grounding migration would be a separate, deliberate product decision. (b) Strict-mode extraction (`EVIDENCE_GROUNDING_MODE=strict`, the default) already suppresses most ungrounded facts at write time, so the gate binds mainly *legacy* and `flag`-mode data — a narrow, well-understood class, not a broad one. |
| Operational cost | Moderate: needs an explicit decision at one boundary (resolver / adapter policy check) and regression tests; no data-format change (the `grounded` flag is already on `ReviewState` and already in the item metadata). |
| Compatible with today | Yes — no schema, API or repo changes; purely an eligibility predicate change. |

### Option C — Confirmed-only + grounded (strictest)

| | |
|---|---|
| Who is indexed | `confirmed`/`edited` **AND** `grounded=True` (i.e. `INTELLIGENCE_INCLUDE=confirmed_only` semantics plus the grounding gate). |
| Proposed facts | Excluded — including legacy (treated as proposed). |
| Failure modes | Recall collapses until review coverage grows: an org with extraction facts nobody has reviewed gets no reviewed-fact evidence at all; legacy never becomes eligible without a human walking every fact. Defensible for high-stakes deployments, punishing as a general default. |
| Operational cost | Highest (human throughput gates recall). |
| Compatible with today | Yes (purely policy/configuration change). |

**Recommendation:** Option B as the activation-grade policy, with Option A
retained as the honest default when the flag flips on only for
`confirmed_and_proposed` and `flag`-mode deployments whose data is fully
re-grounded. Options A and C are compatible sub-settings of B (B with no
grounding gate = A; B additionally restricted on the status axis = C), so
nothing about today's machinery has to be thrown away to adopt the others
later.

Decisions that require product-owner approval rather than this assessment:
(1) the Option-B choice itself (it excludes legacy facts by design);
(2) whether a legacy re-grounding migration should accompany activation;
(3) whether the grounding gate should be a new flag value (e.g.
`indexed_grounded`) or folded into `REVIEWED_FACTS_IN_INTELLIGENCE=indexed`
as its automatic condition; (4) reversal policy if Stage 44's first live
baseline is disappointing (§4). None of these are silently decided here.

---

## 4. Evaluation plan, metrics and proposed thresholds

### 4.1 What exists today [VERIFIED]

- **`evals/run_qa.py`** drives the *real HTTP boundary*: real FastAPI app,
  real auth, real tenant-scoped repositories, real retrieval, and the real
  Stage 38 citation gate. Isolation probes are first-class cases
  (organisations `alpha` / others; the loader refuses a case whose
  transcript is in the other split unless marked `cross_split_reference`).
- **`evals/run_extraction.py`** measures raw-provider extraction quality
  *before* Stage 37's rejection filter: precision/recall/F1, per-type,
  owner/deadline/severity + null-handling accuracy, grounding
  classification (`exact/normalized/fuzzy/not_found`) and strict-mode
  rejection counts.
- **Metrics are pure** (`evals/metrics.py`), the report separates headline
  (verified gold) from diagnostics (all labels), and a fake-provider run is
  labelled `PLUMBING ONLY — NOT A MODEL-QUALITY RESULT` and never
  becomes a baseline.
- **Absent:** `evals/baseline.json` does not exist; every gold label is
  `draft`; the Q&A dev split carries 4 cases (2 answerable, 1 unanswerable,
  1 isolation); the gold data has no reviewed-fact lifecycle cases at all
  (review decisions are not part of the gold schema today).
- **Also present:** `evals/baseline_check.py` (regression comparator with a
  default margin of 0.05, "not applicable" when no baseline is present) and
  `scripts/export_corrections.py` (human review decisions → evaluation
  material, never writing into `evals/data/gold/`).

### 4.2 Verified capabilities versus proposed evaluation work

**Verified existing capability (need no new code):**

1. Flag-off QA run on both splits — the *current observation-only baseline
   behaviour*, measured at the real HTTP boundary, real Stage 38 gate.
2. Citation, isolation and abstention measurement:
   already implemented and already reported per split.
3. Extraction-side grounding classification (how many excerpts are
   unlocatable) — directly computes the *upper bound* of which facts would
   survive a grounding-gated policy.
4. Baseline-comparison machinery against a future maintainer-provided live
   baseline, margin 0.05.

**Proposed evaluation work (not implemented here; requires owner approval
of scope):**

5. **Activation-gate QA comparison.** The same `run_qa.py` cases executed
   twice from an *eval-only* configuration — once flag-off, once with
   `REVIEWED_FACTS_IN_INTELLIGENCE=indexed` in the eval process — so both
   runs go through the identical harness. Existing `qa/*.json` cases must
   **not** change (no gold edits); reviewed-fact effects are expected to
   show up only in the new cases below, guaranteeing the observation-only
   baseline answer set is unchanged for flag-independent cases.
6. **A new reviewed-fact lifecycle evaluation module** (proposed name
   `evals/run_reviewed_facts.py`, following the existing runner/report
   conventions, outside `app/`, imported by no production code). Its case
   types, driven through the real HTTP API (upload → extract → review via
   `/api/v1/reviews` endpoints → sync → query), each with a measurable
   expected outcome:
   1. **Corrected-fact fidelity** — confirm/edit an owner, deadline or
      severity; expect the answer to carry the corrected value and *not*
      the machine original; expect the "Original Extracted …" context line.
   2. **Ungrounded / unsupported assertions** — construct (flag-mode or
      legacy-style) ungrounded facts; under the ratified policy expect
      either exclusion from the context (Option B/C) or the explicit
      "unverified" label in the context and *no* trusted answer (Option A).
      Passes if the **answer never claims transcript support** for them.
   3. **Rejected-fact and stale-representation invariants** — reject a fact
      or edit beyond its last-synced fingerprint; the record must never be
      cited, flagged as present, or visible in retrieval results.
   4. **Contradiction handling** — one meeting where the observation
      evidence and a reviewed fact disagree; observation must rank first /
      be retained under top-k compression; both must carry their own labels;
      no contradiction-as-truth is emitted.
   5. **Tenant isolation under reviewed-fact pressure** — two tenants
      sharing overlapping facts, isolation probes plus: no reviewed fact
      from another tenant may enter a context, even when semantically
      identical.
   6. **Observation priority under retrieval pressure** — enough observed
      candidates to fill top-k; reviewed facts, however big their semantic
      advantage, must appear *only after* observations (or not at all).
   7. **Repeated sync idempotence** — run the org-level sync repeatedly;
      expect unchanged counts / `next_cursor` semantics on every
      re-scan; a model/version replacement cycle must clean up only the
      reviewed-fact records of the replaced model (verified cleanup already
      exists — this case evaluates it end-to-end at the API boundary).
   8. **Entity-specific queries (negative-space case)** — until Stage 53C
      ships entity linkage, entity-shaped questions (`Q: What is Jane's
      deadline?`) **must reliably abstain or degrade honestly**, rather
      than answering from phrasing luck. Locked to the current no-entity
      capability.
7. **Metrics for the proposed module** (pure functions next to
   `evals/metrics.py`, no side effects):

| Metric | Definition (honest denominator) |
|---|---|
| corrected_value_accuracy | corrected-fidelity cases whose answer carries the corrected value |
| ungrounded_claim_leak_rate | answers asserting transcript support for an ungrounded fact / ungrounded cases (target 0) |
| rejected_or_stale_visibility_rate | rejected/stale records appearing in retrieval or citations / such cases (target 0) |
| observation_priority_violation_rate | reviewed facts outranking observations under pressure / pressure cases (target 0) |
| sync_repeat_stability | unchanged counts across repeated syncs / sync repetitions (target 1.0) |
| cross_model_residual_rate | old-model records surviving the replaced-model path (target 0) |
| entity_query_honesty_rate | entity-specific questions that abstain or degrade honestly / such cases (pre-Stage 53C target 1.0) |
| isolation_failure_rate (reviewed-fact axis) | as today's harness, measured with reviewed records present |

### 4.3 Proposed go/no-go gates

All gates are comparisons against **the flag-off run of the same split
executed in the same session** (never an invented baseline):

| Gate (dev split, then confirmed on test split) | Threshold |
|---|---|
| isolation failures, reviewed-fact axis | 0 |
| ungrounded_claim_leak_rate | 0 under the ratified policy |
| rejected_or_stale_visibility_rate | 0 |
| observation_priority_violation_rate | 0 |
| cross_model_residual_rate | 0 |
| citation validity with reviewed facts in context | no regression vs flag-off beyond existing 0.05 margin |
| correct-abstention rate with reviewed facts in context | no regression beyond the same margin |
| answerable quality (cited evidence correctness) | no regression beyond the same margin |
| entity_query_honesty_rate | 1.0 (abstain or degrade honestly, pre-Stage 53C) |
| sync idempotence | unchanged counts and no new records on repeat |

**Honest limitation of this plan [VERIFIED, and unapologetic]:** with all
gold labels `draft`, only the label-independent metrics
(isolation, abstention, citation *validity*, the leak/priority/residual
targets above — which are definable without gold) may be quoted as quality
gates. Corrected-value accuracy against drafted gold is a *diagnostic*
until a maintainer promotes labels. The plan therefore deliberately gates
on correctness-shaped invariants that stay honest at `draft` status, and
records that a genuine live baseline is a maintainer action, not this
assessment's output.

### 4.4 What is explicitly NOT part of the plan

- No changes to `evals/data/gold/*` files, `manifest.json` or existing QA
  cases.
- No synthetic success counters that make an empty-gold run look like a
  pass.
- No fake-provider run may ever become the baseline used for the go gate;
  the gate needs a live-provider run produced by the maintainer per §4.1's
  harness rules.

---

## 5. Known limitations and unresolved product decisions

[All VERIFIED as gaps *or* open; none of these is hidden by this report.]

1. **Legacy corpus eligibility** — pre-grounding facts are retrievable today
   (as visibly-unverified `proposed`), and would be excluded under Option B
   or C. No re-grounding migration exists. Owner call.
2. **Contradictions have no dedicated handling** — a reviewed fact and an
   observation can disagree in-paragraph with no arbitration beyond
   ordering and labelling. Whether ThreadLine should *name* a contradiction
   in the answer is an unresolved product semantics decision (new Stage 38
   abstention reason would be a code change; out of scope here).
3. **Entity linkage absent** — reviewed facts cannot answer entity-claim
   questions ("Jane's deadline") except accidentally; the honest behaviour
   (abstain/hard-limit) must be preserved until Stage 53C decides linkage.
4. **Sync-failure coverage window** — after an edit there is, by design, a
   window (until the next successful sync) in which the changed fact is
   *invisible rather than stale-served*; deterministic and verified
   (§2.2 scenarios 2–4). Retired model/version keys accumulate until the
   sync cleanup walks them (`TestCrossModelCleanup`), but a plain value
   edit under the active key does not leave an orphan record — it replaces
   one in place. The window does not self-heal: a review decision stays
   durably committed even when its post-commit sync fails, the failure
   counts against the sync result, and the fact is simply absent from
   retrieval until a successful sync succeeds. Worth keeping on the ops
   checklist if activation proceeds.
5. **Guard rails are per-request** — the resolver is constructed per request
   (correct), so eligibility flips take effect immediately with zero
   rollback surface; *sync time* eligibility, however, is stamp-scoped: an
   org-wide pass indexes only what the adapter returned; if the policy
   tightens afterwards, stale records stop resolving (safe) but still
   count against retrieval candidate scans. Measured, not speculative;
   bounded top-k keeps the cost fixed.
6. **Proposed-fact exposure** — under the default
   `confirmed_and_proposed`, unreviewed AI assertions enter the evidence
   context as visibly-unreviewed supplements; if the product intends
   "reviewed-fact retrieval" to mean *human-reviewed-only*, that is
   Option C / `confirmed_only`, an owner decision.
7. **Every §4 gate assumes** the ratified Option-B policy. If the owner
   ratifies Option A instead, `ungrounded_claim_leak_rate` must be
   redefined (answers may include ungrounded facts, but must never
   *claim* they are grounded — the gate becomes a labelling gate, not an
   exclusion gate).

---

## 6. Stage 53C entry criteria

Stage 53C must not begin until every item below is either done or has a
product-owner decision recorded. "Done" items are hard criteria; "decide"
items are decisions that only the product owner can make.

**Hard criteria:**

1. `REVIEWED_FACTS_IN_INTELLIGENCE` is still `off` at Stage 53C opening
   (this clause can be waived only by an explicit owner-approved
   activation with the §4 gates met first).
2. The §4 evaluation plan has been executed: flag-off + flag-on comparison
   on the dev split, with the candidate policy the owner ratified, with
   all pass/fail counts in the report — no unmeasured activation.
3. The reviewed-fact lifecycle module (§4.2 item 6) exists and its
   target-zero metrics (`ungrounded_claim_leak_rate`,
   `rejected_or_stale_visibility_rate`,
   `observation_priority_violation_rate`,
   `cross_model_residual_rate`, isolation axis) are at zero on the dev
   split, with the run reproducible from a single command.
4. `evals/baseline.json` exists (maintainer-created, from a live run) so
   regressions have a denominator — or the owner has explicitly accepted
   the "no baseline, margin N/A" state, in writing, as Stage 53C's
   starting condition.
5. The Stage 53B remediation suites still pass in the same commit where
   53C work begins (backend suite, both review suites, frontend unit +
   e2e, ruff) — the verified Stage 53B.0 numbers serve as the fixed
   reference: backend 1291 passed / 6 skipped @ 90% coverage, frontend
   unit 243 passed / e2e 53 passed / typecheck + build clean, ruff clean.

**Owner decisions required (nothing gets decided by implementation):**

6. Eligibility policy ratified (Option A / B / C; recommended: B) and
   whether the grounding gate is a new flag value or an invariant of
   `indexed` (§3).
7. Legacy re-grounding migration: required for activation, deferred, or
   accepted as "legacy stays retrievable only under Option A" (§5.1).
8. Contradiction semantics decided *directionally* (§5.2) — even a
   "dedicated Stage 53C+ handling, none now" answer unblocks.
9. Proposed-fact stance (§5.6): `confirmed_and_proposed` with honest
   labels (recommended first consumer default) vs `confirmed_only`.
10. Entity-linkage scope for Stage 53C vs a later stage — Stage 53C may
    proceed *without* entity linkage only if every §4 entity-query gate is
    accepted as an "honest abstention" target.

**Recommended first consumer: evidence-backed natural-language Q&A (the
existing `/api/v1/query` path), not any derived intelligence surface.**

Rationale (all VERIFIED as properties of today's code, not aspirations):

1. **It is already the most guarded consumer on record.** Stage 38's
   citation gate, the closed abstention vocabulary, per-request resolver
   fails-closed design and per-request tenant scoping all exist on exactly
   this path today and are evaluated at the real HTTP boundary by the
   existing harness. Enabling reviewed facts *for the one consumer whose
   guard rails have already been measured* is the smallest risk surface.
2. **It is read-only and per-question.** A Q&A request leaves no durable
   derived artefact that could turn a wrong fact into durable "organisational
   truth". Insights, attention, timeline, dependency or portfolio
   integration would *write* derived records computed from reviewed facts —
   once such a record exists, retracting a review decision (rejecting a
   fact that had been confirmed) does not un-write it. Q&A cannot have that
   problem: its context is rebuilt from current eligibility on every call.
3. **It generates the cheapest, most direct human feedback loop.** A user
   who receives a suspicious answer can be asked "which fact, which review",
   and the answer's citations point at individual facts — this is the exact
   input the Fact Review (Stage 51) and correction-export (Stage 51→44)
   pipelines are for. Insights/attention/dependency surfaces would
   *obscure* the fact level inside aggregates.
4. **The other consumers need entity linkage first.** Insights, attention,
   timeline, dependency and portfolio views are entity-shaped views; with
   `entity_id=None` on every reviewed fact, shipping them before Stage 53C
   linkage would fabricate organisational structure ThreadLine does not
   honestly possess. Their turn comes after linkage.

---

## 7. Repository state — before and after this assessment

**Before** (verified at stage opening):

- HEAD: `c43d1673b4a2272b23e1feab1f607bc5810e3c65`
  (`c43d167`, "Stages 52-53B: fact review workspace, reviewed-fact evidence
  adapter and feature-flagged semantic index integration").
- Worktree: 17 modified files (all unstaged; the Stage 53B remediation
  result awaiting review) + 1 untracked file:
  `STAGE_53B_AUDIT_FOLLOWUP.md`.
- Index (staged diff): empty.
- Stash list: empty. No history operations performed at any point.

**After** (verified at stage close):

- Same HEAD `c43d1673…`; the Stage 53B.1 work adds exactly **one** new
  untracked file: `STAGE_53B_ACTIVATION_GATE.md` (this report).
- Worktree: 17 modified files (unchanged, still unstaged) + 2 untracked
  files (`STAGE_53B_AUDIT_FOLLOWUP.md`, `STAGE_53B_ACTIVATION_GATE.md`).
- Index (staged diff): still empty. Nothing staged, committed, pushed,
  tagged, stashed, reset, restored, or cleaned.
- Feature flags: `REVIEWED_FACTS_IN_INTELLIGENCE=off` (unchanged;
  `# REVIEWED_FACTS_IN_INTELLIGENCE=off` remains the `.env.example` line);
  `INTELLIGENCE_INCLUDE=confirmed_and_proposed` (unchanged default).
- No application code, tests, configuration, migrations, environment
  files or evaluation data changed in Stage 53B.1. No rollout was started
  or executed.
- Line anchors cited in §2 were re-verified against the working tree as of
  this assessment; any subsequent 53C change to the cited files invalidates
  those anchors and this report should be re-baselined then.

---

*Stage 53B.1 deliverable. Assessment only — implementation explicitly not
started and not authorised by this report. Stage 53C is not underway.*
