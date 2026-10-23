"""Stage 53A — read-only reviewed-fact evidence adapter tests.

The adapter maps policy-permitted *and grounded* effective facts to
``EvidenceItem``s (the Stage 53B.2 gate adds grounding to the Stage 51
status policy).  Nothing in the production pipeline consumes it yet, so
these tests drive the
adapter directly through its real dependency boundary: the real
``FactReviewService``, the real ``EffectiveFactsService`` policy and real
organisation-scoped repositories over in-memory stores.

Every adapter call is read-only — including the very first: a meeting whose
facts have no review rows yet is never silently materialised.  The tests
snapshot durable review state around the calls; the only review writes a
test tolerates are the deliberate Stage 51 reviewer-facing ones
(``ensure_states``, confirm, reject, edit) that the test itself invokes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

import pytest

from app.models.extraction import (
    Decision,
    Evidence,
    ExtractionResult,
    Issue,
    Risk,
    Task,
)
from app.models.meeting import Meeting
from app.models.natural_language import EvidenceType, _make_evidence_id
from app.models.review import ReviewState, ReviewStatus, compute_fact_id
from app.services.reviewed_fact_adapter import (
    PROVENANCE_AI_PROPOSED,
    PROVENANCE_REVIEWED_FACT,
    ReviewedFactAdapter,
)
from app.repositories.review_repository import InMemoryFactReviewRepository
from app.repositories.extraction_repository import InMemoryExtractionRepository
from app.repositories.meeting_repository import InMemoryMeetingRepository
from app.providers.fake_embedding_provider import FakeEmbeddingProvider
from app.repositories.scoped_repositories import (
    ScopedExtractionRepository,
    ScopedFactReviewRepository,
    ScopedMeetingRepository,
)

ORG_A = "org-a-adapter"
ORG_B = "org-b-adapter"
MEETING = "m-facts-adapter"
MEETING_TITLE = "Gateway alignment"
MEETING_DATE = datetime(2026, 8, 20, 10, 0, tzinfo=timezone.utc)
NOW = datetime(2026, 8, 23, 22, 5, tzinfo=timezone.utc)

GROUNDING_EXCERPT = "We are still blocked on the payment gateway."
UNVERIFIED_EXCERPT = "An excerpt that is not in the transcript."


# ---------------------------------------------------------------------------
# Fixture stack: real services over in-memory stores, scoped per organisation
# ---------------------------------------------------------------------------

@dataclass
class Stack:
    reviews: InMemoryFactReviewRepository
    extractions: InMemoryExtractionRepository
    meetings: InMemoryMeetingRepository

    def review_service(self, organisation_id: str, *, clock=lambda: NOW):
        from app.services.review_service import FactReviewService

        return FactReviewService(
            review_repository=ScopedFactReviewRepository(
                self.reviews, organisation_id
            ),
            extraction_repository=ScopedExtractionRepository(
                self.extractions, organisation_id
            ),
            clock=clock,
        )

    def adapter(
        self,
        organisation_id: str,
        *,
        policy_name: str | None = None,
    ) -> ReviewedFactAdapter:
        from app.services.effective_facts_service import EffectiveFactsService

        effective = EffectiveFactsService(
            self.review_service(organisation_id), policy_name=policy_name
        )
        return ReviewedFactAdapter(
            effective,
            ScopedMeetingRepository(self.meetings, organisation_id),
        )


def _extraction(organisation_id: str, meeting_id: str = MEETING) -> ExtractionResult:
    grounded = Evidence(
        source_text=GROUNDING_EXCERPT,
        transcript_start=0,
        transcript_end=42,
        match_type="exact",
        match_score=1.0,
        speaker="Rahul",
        grounded=True,
    )
    unverified = Evidence(
        source_text=UNVERIFIED_EXCERPT,
        match_type="unverified",
        match_score=None,
        speaker=None,
        grounded=False,
    )
    return ExtractionResult(
        meeting_id=meeting_id,
        extracted_at=NOW,
        source_revision=1,
        organisation_id=organisation_id,
        issues=[Issue(description="Payment gateway is blocked.", evidence=grounded)],
        tasks=[
            Task(
                description="Chase the vendor.",
                owner="Ravi",
                deadline="Friday",
                evidence=grounded,
            )
        ],
        decisions=[Decision(description="Hold the rollout.", evidence=grounded)],
        risks=[
            Risk(
                description="The rollout may slip.",
                severity=None,
                evidence=unverified,
            )
        ],
    )


def _meeting(organisation_id: str, meeting_id: str = MEETING) -> Meeting:
    return Meeting(
        meeting_id=meeting_id,
        title=MEETING_TITLE,
        transcript="We are still blocked on the payment gateway. Rahul will chase it.",
        meeting_date=MEETING_DATE,
        participants=["Rahul", "Ravi"],
        ingested_at=NOW,
        organisation_id=organisation_id,
    )


def _stack(*, with_meeting: bool = True) -> Stack:
    stack = Stack(
        reviews=InMemoryFactReviewRepository(),
        extractions=InMemoryExtractionRepository(),
        meetings=InMemoryMeetingRepository(),
    )
    stack.extractions.save(_extraction(ORG_A, MEETING))
    if with_meeting:
        stack.meetings.save(_meeting(ORG_A, MEETING))
    return stack


def _by_type(items):
    return {item.metadata["fact_type"]: item for item in items}


def _effective_fact_ids(stack: Stack, organisation_id: str = ORG_A) -> dict[str, str]:
    """Materialise and return fact ids by fact type (the Stage 51 materialisation)."""
    states = stack.review_service(organisation_id).ensure_states(MEETING)
    return {state.fact_type: state.fact_id for state in states}


# ---------------------------------------------------------------------------
# 1. Mapping and contract
# ---------------------------------------------------------------------------

class TestMapping:
    def test_proposed_fact_maps_to_the_expected_evidence_item(self):
        stack = _stack()
        adapter = stack.adapter(ORG_A, policy_name="confirmed_and_proposed")

        items = adapter.build_evidence_items(MEETING)
        assert len(items) == 3

        issue = _by_type(items)["issue"]
        assert issue.evidence_type == EvidenceType.REVIEWED_FACT
        # A reviewed fact is not a mention and has no entity link.
        assert issue.mention_id is None
        assert issue.entity_id is None
        assert issue.meeting_id == MEETING
        assert issue.timestamp == MEETING_DATE
        # The effective (human) description is the summary.
        assert issue.summary == "Payment gateway is blocked."
        # The excerpt is copied verbatim, never rewritten.
        assert issue.source_text == GROUNDING_EXCERPT
        # No domain value was invented.
        assert issue.severity_weight == 0
        assert issue.type_priority == 99
        assert issue.source_reference == f"Reviewed fact · Meeting: {MEETING_TITLE}"

        metadata = issue.metadata
        assert metadata["provenance"] == PROVENANCE_AI_PROPOSED
        assert metadata["fact_type"] == "issue"
        assert metadata["review_status"] == ReviewStatus.PROPOSED.value
        assert metadata["organisation_id"] == ORG_A
        assert metadata["grounded"] is True
        assert metadata["transcript_verified"] is True
        assert metadata["match_type"] == "exact"
        assert metadata["match_score"] == 1.0
        assert metadata["speaker"] == "Rahul"
        assert metadata["evidence_start"] == 0
        assert metadata["evidence_end"] == 42
        assert metadata["legacy"] is False
        assert metadata["effective_values"] == {"description": "Payment gateway is blocked."}
        assert metadata["original_values"] == {"description": "Payment gateway is blocked."}

    def test_confirmed_and_edited_facts_keep_effective_and_original_values_apart(self):
        stack = _stack()
        fact_ids = _effective_fact_ids(stack)
        service = stack.review_service(ORG_A)
        service.confirm(fact_ids["issue"], "reviewer-1", reason="checked")
        service.edit(
            fact_ids["task"],
            "reviewer-2",
            {"description": "Chase the vendor for credentials.", "owner": "Nadia"},
        )

        adapter = stack.adapter(ORG_A, policy_name="confirmed_and_proposed")
        items = adapter.build_evidence_items(MEETING)

        issue = _by_type(items)["issue"]
        assert issue.metadata["provenance"] == PROVENANCE_REVIEWED_FACT
        assert issue.metadata["review_status"] == ReviewStatus.CONFIRMED.value
        assert issue.metadata["reviewer_user_id"] == "reviewer-1"
        assert issue.metadata["reviewed_at"] == NOW.isoformat()
        assert issue.metadata["effective_values"] == issue.metadata["original_values"]

        task = _by_type(items)["task"]
        assert task.metadata["provenance"] == PROVENANCE_REVIEWED_FACT
        assert task.metadata["review_status"] == ReviewStatus.EDITED.value
        assert task.metadata["reviewer_user_id"] == "reviewer-2"
        # The corrected value is the summary.
        assert task.summary == "Chase the vendor for credentials."
        # Both value sets are carried, and they differ where the human
        # corrected them.
        assert task.metadata["effective_values"]["owner"] == "Nadia"
        assert task.metadata["original_values"]["owner"] == "Ravi"
        # A corrected value is not the transcript text.
        assert task.source_text == GROUNDING_EXCERPT

    def test_rejected_facts_are_never_emitted(self):
        stack = _stack()
        fact_ids = _effective_fact_ids(stack)
        stack.review_service(ORG_A).reject(fact_ids["issue"], "reviewer-1")

        adapter = stack.adapter(ORG_A, policy_name="confirmed_and_proposed")
        items = adapter.build_evidence_items(MEETING)

        assert len(items) == 2
        assert fact_ids["issue"] not in {item.metadata["fact_id"] for item in items}

    def test_no_entity_id_or_mention_id_is_ever_assigned(self):
        stack = _stack()
        adapter = stack.adapter(ORG_A, policy_name="confirmed_and_proposed")

        items = adapter.build_evidence_items(MEETING)
        assert items
        for item in items:
            assert item.mention_id is None
            assert item.entity_id is None

    def test_excerpt_is_copied_verbatim_and_never_rewritten(self):
        excerpt = "The  payments  flow — including  payments@atlas — is  blocked.  "
        stack = _stack()
        stack.extractions.save(
            ExtractionResult(
                meeting_id="m-spaces",
                extracted_at=NOW,
                source_revision=1,
                organisation_id=ORG_A,
                issues=[
                    Issue(
                        description="Strange-spacing issue.",
                        evidence=Evidence(source_text=excerpt, grounded=True),
                    )
                ],
            )
        )
        stack.meetings.save(_meeting(ORG_A, "m-spaces"))
        adapter = stack.adapter(ORG_A, policy_name="confirmed_and_proposed")

        item = _by_type(adapter.build_evidence_items("m-spaces"))["issue"]
        assert item.source_text == excerpt


# ---------------------------------------------------------------------------
# 2. Inclusion policy and grounding
# ---------------------------------------------------------------------------

class TestPolicyAndGrounding:
    def test_adapter_honours_both_inclusion_modes_through_the_real_policy(self):
        stack = _stack()

        proposed_included = stack.adapter(
            ORG_A, policy_name="confirmed_and_proposed"
        ).build_evidence_items(MEETING)
        assert len(proposed_included) == 3

        confirmed_only = stack.adapter(
            ORG_A, policy_name="confirmed_only"
        ).build_evidence_items(MEETING)
        # Nobody has reviewed anything yet.
        assert confirmed_only == []

        fact_ids = _effective_fact_ids(stack)
        stack.review_service(ORG_A).confirm(fact_ids["issue"], "reviewer-1")
        confirmed_only = stack.adapter(
            ORG_A, policy_name="confirmed_only"
        ).build_evidence_items(MEETING)
        assert [item.metadata["fact_id"] for item in confirmed_only] == [
            fact_ids["issue"]
        ]

    def test_the_grounding_gate_admits_only_an_explicitly_true_verdict(self):
        from app.services.reviewed_fact_adapter import _is_grounding_gate_passing

        def _state(grounded: bool) -> ReviewState:
            return ReviewState(
                fact_id="f-1",
                meeting_id=MEETING,
                organisation_id=ORG_A,
                fact_type="risk",
                status=ReviewStatus.PROPOSED,
                effective_values={},
                original_values={},
                evidence_excerpt=UNVERIFIED_EXCERPT,
                match_type="unverified",
                grounded=grounded,
                source_revision=1,
                revision_version=1,
                created_at=NOW,
                updated_at=NOW,
            )

        assert _is_grounding_gate_passing(_state(True))
        assert not _is_grounding_gate_passing(_state(False))
        # A legacy record — verdict unknown, recorded as False — fails too.
        legacy = _state(False).model_copy(
            update={"legacy": True, "match_type": "legacy"}
        )
        assert not _is_grounding_gate_passing(legacy)

    def test_an_ungrounded_fact_is_never_emitted_even_after_a_human_decision(self):
        stack = _stack()
        adapter = stack.adapter(ORG_A, policy_name="confirmed_and_proposed")

        emitted = {
            item.metadata["fact_type"]
            for item in adapter.build_evidence_items(MEETING)
        }
        assert emitted == {"issue", "task", "decision"}

        fact_ids = _effective_fact_ids(stack)
        stack.review_service(ORG_A).confirm(fact_ids["risk"], "reviewer-1")

        after = {
            item.metadata["fact_type"]
            for item in adapter.build_evidence_items(MEETING)
        }
        # A human decision changes a fact's status, never its grounding
        # verdict: the confirmed risk stays out of the emitted set.
        assert after == {"issue", "task", "decision"}
        state = stack.reviews.get_state(fact_ids["risk"])
        assert state.status == ReviewStatus.CONFIRMED
        assert state.grounded is False
        assert state.match_type == "unverified"

    def test_a_legacy_fact_is_excluded_from_intelligence_output_and_stays_reviewable(
        self,
    ):
        from app.models.review import ReviewAction, ReviewRevision

        stack = _stack(with_meeting=False)
        stack.meetings.save(_meeting(ORG_A, MEETING))
        # Seed a durable review row the way a pre-Stage 51 record would have
        # arrived: legacy, unverified, no reviewer, computed from the same
        # extraction content so ensure_states finds it.
        legacy_id = compute_fact_id(
            organisation_id=ORG_A,
            meeting_id=MEETING,
            fact_type="issue",
            description="Payment gateway is blocked.",
            evidence_excerpt=GROUNDING_EXCERPT,
            evidence_start=0,
            evidence_end=42,
            occurrence=0,
        )
        now = NOW
        stack.reviews.apply_review(
            ReviewState(
                fact_id=legacy_id,
                meeting_id=MEETING,
                organisation_id=ORG_A,
                fact_type="issue",
                status=ReviewStatus.PROPOSED,
                effective_values={"description": "Payment gateway is blocked."},
                original_values={"description": "Payment gateway is blocked."},
                evidence_excerpt=GROUNDING_EXCERPT,
                evidence_start=None,
                evidence_end=None,
                match_type="legacy",
                match_score=None,
                speaker=None,
                grounded=False,
                legacy=True,
                source_revision=1,
                reviewer_user_id=None,
                reviewed_at=None,
                reason=None,
                revision_version=1,
                created_at=now,
                updated_at=now,
            ),
            ReviewRevision(
                revision_id="r-legacy-proposal",
                fact_id=legacy_id,
                meeting_id=MEETING,
                organisation_id=ORG_A,
                fact_type="issue",
                sequence=1,
                action=ReviewAction.PROPOSED,
                resulting_status=ReviewStatus.PROPOSED,
                reviewer_user_id=None,
                reviewed_at=now,
                created_at=now,
            ),
            expected_version=0,
        )

        adapter = stack.adapter(ORG_A, policy_name="confirmed_and_proposed")
        emitted = {
            item.metadata["fact_type"]
            for item in adapter.build_evidence_items(MEETING)
        }

        # The legacy row replaces the machine's derived proposal for the
        # issue fact, and its grounding verdict is unknown (False): it is
        # excluded from intelligence output.
        assert emitted == {"task", "decision"}

        # It remains durable review state, untouched by the adapter call:
        # legible in the review workspace, never part of intelligence.
        state = stack.reviews.get_state(legacy_id)
        assert state is not None
        assert state.legacy is True
        assert state.status == ReviewStatus.PROPOSED
        assert state.grounded is False
        assert state.reviewer_user_id is None
        assert state.reviewed_at is None


# ---------------------------------------------------------------------------
# 3. Identity, idempotence and isolation
# ---------------------------------------------------------------------------

class TestIdentityAndIsolation:
    def test_evidence_ids_are_deterministic_and_distinct_from_the_observation_path(self):
        stack = _stack()
        adapter = stack.adapter(ORG_A, policy_name="confirmed_and_proposed")

        first = adapter.build_evidence_items(MEETING)
        second = adapter.build_evidence_items(MEETING)
        assert [item.evidence_id for item in first] == [
            item.evidence_id for item in second
        ]
        assert len({item.evidence_id for item in first}) == len(first)

        for item in first:
            assert item.evidence_id == _make_evidence_id(
                EvidenceType.REVIEWED_FACT,
                None,
                MEETING,
                item.metadata["fact_id"],
            )
            # The fact id is a different hash family and the type is part of
            # the id, so an observation-derived id can never collide.
            assert item.evidence_id != _make_evidence_id(
                EvidenceType.OBSERVATION,
                None,
                MEETING,
                item.metadata["fact_id"],
            )

    def test_repeated_calls_do_not_change_review_history(self):
        stack = _stack()
        adapter = stack.adapter(ORG_A, policy_name="confirmed_and_proposed")

        # The adapter writes nothing, on any call: reading effective facts
        # before the reviewer ever touches them creates no review row.
        adapter.build_evidence_items(MEETING)
        assert stack.reviews.list_states(organisation_id=ORG_A, limit=1000) == []

        # The reviewer-facing Stage 51 path is the one that materialises.
        _effective_fact_ids(stack)

        def _snapshot():
            return {
                state.fact_id: (
                    len(stack.reviews.list_revisions(state.fact_id)),
                    stack.reviews.get_state(state.fact_id).revision_version,
                )
                for state in stack.reviews.list_states(
                    organisation_id=ORG_A, limit=1000
                )
            }

        first = _snapshot()
        assert len(first) == 4

        adapter.build_evidence_items(MEETING)
        second = _snapshot()
        adapter.build_evidence_items(MEETING)
        third = _snapshot()

        assert second == first
        assert third == first

    def test_another_organisation_s_facts_never_enter_the_result(self):
        stack = _stack()
        adapter_a = stack.adapter(ORG_A, policy_name="confirmed_and_proposed")
        adapter_b = stack.adapter(ORG_B, policy_name="confirmed_and_proposed")

        # The extraction belongs to org A; org B's scoped view must not see it.
        assert adapter_b.build_evidence_items(MEETING) == []
        items = adapter_a.build_evidence_items(MEETING)
        assert len(items) == 3
        assert {item.metadata["organisation_id"] for item in items} == {ORG_A}
        assert {item.metadata["organisation_id"] for item in items} == {ORG_A}

    def test_a_foreign_organisation_s_meeting_is_invisible(self):
        stack = _stack()
        stack.extractions.save(_extraction(ORG_B, "m-foreign"))
        stack.meetings.save(_meeting(ORG_B, "m-foreign"))

        adapter_a = stack.adapter(ORG_A, policy_name="confirmed_and_proposed")
        adapter_b = stack.adapter(ORG_B, policy_name="confirmed_and_proposed")

        assert adapter_a.build_evidence_items("m-foreign") == []
        assert len(adapter_b.build_evidence_items("m-foreign")) == 3


# ---------------------------------------------------------------------------
# 3b. First-call mutation regression
# ---------------------------------------------------------------------------

class TestFirstCallIsReadOnly:
    """Stage 51's materialisation must not be hidden inside an adapter read.

    The fixture is deliberately fresh: a stored extraction and its meeting,
    and **no** review row and **no** revision for any of its facts — the
    state an unreviewed meeting really is in.  The whole durable review
    store, the extraction payload and the meeting record are snapshotted
    around every call.
    """

    def test_first_call_into_a_fresh_meeting_writes_nothing_and_is_deterministic(
        self,
    ):
        stack = _stack()  # extraction + meeting persisted; zero review rows anywhere
        service = stack.review_service(ORG_A)
        adapter = stack.adapter(ORG_A, policy_name="confirmed_and_proposed")

        def _snapshot():
            rows = stack.reviews.list_states(limit=1000)
            return {
                "rows": [row.model_dump() for row in rows],
                "history": [
                    revision.model_dump()
                    for row in rows
                    for revision in stack.reviews.list_revisions(row.fact_id)
                ],
                "extraction": stack.extractions.get_by_meeting_id(
                    MEETING
                ).model_dump(),
                "meeting": stack.meetings.get_by_id(MEETING).model_dump(),
            }

        initial = _snapshot()
        assert initial["rows"] == []
        assert initial["history"] == []
        assert initial["meeting"]["source_revision"] == 1

        # -- first invocation against a meeting nobody has reviewed ---------
        first = adapter.build_evidence_items(MEETING)
        assert len(first) == 3
        assert {item.metadata["fact_type"] for item in first} == {
            "issue",
            "task",
            "decision",
        }
        # Every fact is still the machine's proposal, carried as an assert-
        # ion with AI provenance; no human decision was invented for it.
        assert {i.metadata["provenance"] for i in first} == {PROVENANCE_AI_PROPOSED}
        for item in first:
            assert stack.reviews.get_state(item.metadata["fact_id"]) is None
        after_first = _snapshot()
        assert after_first == initial  # not one durable row, revision, payload or state changed

        # -- second invocation is read-only and deterministic ---------------
        second = adapter.build_evidence_items(MEETING)
        assert [item.evidence_id for item in second] == [
            item.evidence_id for item in first
        ]
        after_second = _snapshot()
        assert after_second == after_first

        # -- the deliberate Stage 51 path materialises exactly once ---------
        fact_ids = {s.fact_type: s.fact_id for s in service.ensure_states(MEETING)}
        assert len(fact_ids) == 4
        # The materialisation is the review workspace's queue: all four
        # facts.  The adapter's projection is the grounded subset.
        assert {item.metadata["fact_id"] for item in first} == set(
            fact_ids.values()
        ) - {fact_ids["risk"]}
        rows = stack.reviews.list_states(limit=1000)
        assert len(rows) == 4
        for row in rows:
            assert row.revision_version == 1
            revisions = stack.reviews.list_revisions(row.fact_id)
            assert len(revisions) == 1
            assert revisions[0].sequence == 1
            assert revisions[0].action.value == "proposed"
        materialised = _snapshot()

        # -- the adapter's projection equals the materialised state ---------
        assert adapter.build_evidence_items(MEETING) == first
        after_third = _snapshot()
        assert after_third == materialised  # the post-materialisation calls wrote nothing


# ---------------------------------------------------------------------------
# 4. Honesty of absence and side effects
# ---------------------------------------------------------------------------

class _CountingEmbeddingProvider(FakeEmbeddingProvider):
    """A fake embedding provider that records every embed call."""

    def __init__(self, dimension: int = 16) -> None:
        super().__init__(dimension=dimension)
        self.embed_calls: list[str] = []

    def embed_text(self, text: str) -> list[float]:
        # Text is recorded only as a call marker in memory; never asserted
        # against content.
        self.embed_calls.append(text)
        return super().embed_text(text)


class TestEmptyInputAndSideEffects:
    def test_empty_and_unreviewable_inputs_return_no_items(self):
        stack = _stack()
        adapter = stack.adapter(ORG_A, policy_name="confirmed_and_proposed")

        assert adapter.build_evidence_items("") == []
        assert adapter.build_evidence_items("m-unknown-meeting") == []

        stack.extractions.save(
            ExtractionResult(
                meeting_id="m-empty",
                extracted_at=NOW,
                source_revision=1,
                organisation_id=ORG_A,
            )
        )
        stack.meetings.save(_meeting(ORG_A, "m-empty"))
        assert adapter.build_evidence_items("m-empty") == []

    def test_no_mutation_of_extraction_meeting_or_processing_state(self):
        stack = _stack()
        adapter = stack.adapter(ORG_A, policy_name="confirmed_and_proposed")

        extraction_before = stack.extractions.get_by_meeting_id(MEETING).model_dump()
        meeting_before = stack.meetings.get_by_id(MEETING).model_dump()

        adapter.build_evidence_items(MEETING)

        extraction_after = stack.extractions.get_by_meeting_id(MEETING).model_dump()
        meeting_after = stack.meetings.get_by_id(MEETING).model_dump()
        assert extraction_after == extraction_before
        assert meeting_after == meeting_before
        assert meeting_after["source_revision"] == 1

    def test_no_values_are_invented_when_none_were_stored(self):
        stack = _stack()
        stack.extractions.save(
            ExtractionResult(
                meeting_id="m-plain",
                extracted_at=NOW,
                source_revision=1,
                organisation_id=ORG_A,
                tasks=[
                    Task(
                        description="Ship the gateway fix.",
                        owner=None,
                        deadline=None,
                        evidence=Evidence(
                            source_text="Ship the gateway fix.",
                            transcript_start=0,
                            transcript_end=21,
                            match_type="exact",
                            match_score=1.0,
                            speaker="Ravi",
                            grounded=True,
                        ),
                    )
                ],
            )
        )
        stack.meetings.save(_meeting(ORG_A, "m-plain"))
        adapter = stack.adapter(ORG_A, policy_name="confirmed_and_proposed")

        task = _by_type(adapter.build_evidence_items("m-plain"))["task"]
        assert task.metadata["original_values"] == {
            "description": "Ship the gateway fix.",
            "owner": None,
            "deadline": None,
        }
        assert task.metadata["effective_values"] == task.metadata["original_values"]
        assert task.summary == "Ship the gateway fix."
        assert task.source_text == "Ship the gateway fix."
        assert task.severity_weight == 0

    def test_unknown_meeting_yields_no_fabricated_timestamp_or_title(self):
        stack = _stack(with_meeting=False)  # extraction exists, meeting row missing
        adapter = stack.adapter(ORG_A, policy_name="confirmed_and_proposed")

        items = adapter.build_evidence_items(MEETING)
        assert len(items) == 3
        issue = _by_type(items)["issue"]
        assert issue.timestamp is None
        assert issue.source_reference == "Reviewed fact"
        assert issue.meeting_id == MEETING

    def test_the_adapter_triggers_no_semantic_indexing_and_no_answers(
        self, monkeypatch
    ):
        from app.services.evidence_context_builder import EvidenceContextBuilder
        from app.services.natural_language_query_service import (
            NaturalLanguageQueryService,
        )
        from app.services.semantic_indexing_service import SemanticIndexingService

        def _forbidden(name):
            def raiser(*args, **kwargs):
                pytest.fail(f"the adapter must not trigger {name}")

            return raiser

        monkeypatch.setattr(
            SemanticIndexingService,
            "index_evidence",
            _forbidden("semantic indexing"),
        )
        monkeypatch.setattr(
            SemanticIndexingService,
            "index_evidence_batch",
            _forbidden("semantic indexing"),
        )
        monkeypatch.setattr(
            SemanticIndexingService,
            "refresh_if_changed",
            _forbidden("semantic indexing"),
        )
        monkeypatch.setattr(
            EvidenceContextBuilder,
            "build_context",
            _forbidden("context building"),
        )
        monkeypatch.setattr(
            NaturalLanguageQueryService,
            "query",
            _forbidden("answer generation"),
        )

        stack = _stack()
        service = stack.review_service(ORG_A)
        adapter = stack.adapter(ORG_A, policy_name="confirmed_and_proposed")

        items = adapter.build_evidence_items(MEETING)
        assert len(items) == 3
        # The adapter itself materialised nothing; the reviewer-facing
        # Stage 51 path below is the deliberate write for the history probe.
        assert stack.reviews.list_states(organisation_id=ORG_A, limit=1000) == []
        service.ensure_states(MEETING)
        revisions_before = {
            state.fact_id: (
                len(stack.reviews.list_revisions(state.fact_id)),
                stack.reviews.get_state(state.fact_id).revision_version,
            )
            for state in service.ensure_states(MEETING)
        }

        from app.repositories.semantic_index_repository import (
            InMemorySemanticIndexRepository,
        )

        semantic_repo = InMemorySemanticIndexRepository()
        embedding = _CountingEmbeddingProvider(dimension=16)
        # A real indexing service is built against the stores, but nothing
        # invokes it: the guards above fire if the adapter ever did.
        SemanticIndexingService(embedding, semantic_repo)

        items = adapter.build_evidence_items(MEETING)
        assert len(items) == 3
        assert semantic_repo.count() == 0
        assert embedding.embed_calls == []

        revisions_after = {
            state.fact_id: (
                len(stack.reviews.list_revisions(state.fact_id)),
                stack.reviews.get_state(state.fact_id).revision_version,
            )
            for state in service.ensure_states(MEETING)
        }
        assert revisions_after == revisions_before
