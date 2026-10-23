"""Stage 53B — feature-flagged reviewed-fact semantic index integration.

The reviewed-fact adapter (Stage 53A) is connected to the semantic index
behind ``REVIEWED_FACTS_IN_INTELLIGENCE=off|indexed``.  These tests drive
the real services over in-memory stores, scoped per organisation, with a
deterministic embedding provider: no network, no model credentials, no
live evaluation.

What is proved here
-------------------
* the flag gates indexing *and* retrieval, and the default is off;
* the index holds exactly the policy-permitted facts, and nothing else is
  touched (observation records, other tenants, review rows, extractions);
* a decision (confirm / reject / edit) updates or removes the affected
  record, and a policy change removes what it no longer permits;
* the grounding gate (Stage 53B.2): an ungrounded fact is ineligible for
  intelligence output regardless of review decisions, and a stale record of
  such a fact is never served through any retrieval path;
* retrieval fails closed: a rejected, stale, foreign or unresolvable
  record never reaches the answer context;
* the answer context labels a reviewed fact truthfully (effective value,
  original machine value, review status, grounding, immutable excerpt);
* the Stage 38 citation allowlist is not widened.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings, settings
from app.models.extraction import (
    Decision,
    Evidence,
    ExtractionResult,
    Issue,
    Risk,
    Task,
)
from app.models.meeting import Meeting
from app.models.natural_language import (
    EvidenceItem,
    EvidenceType,
    NaturalLanguageQuery,
    ProviderAnswer,
    QueryIntent,
    _make_evidence_id,
)
from app.models.review import ReviewStatus, compute_fact_id
from app.providers.embedding_base import EmbeddingError
from app.providers.fake_provider import FakeNaturalLanguageAnswerProvider
from app.repositories.background_job_repository import InMemoryBackgroundJobRepository
from app.repositories.extraction_repository import InMemoryExtractionRepository
from app.repositories.meeting_repository import InMemoryMeetingRepository
from app.repositories.review_repository import InMemoryFactReviewRepository
from app.repositories.semantic_index_repository import InMemorySemanticIndexRepository
from app.repositories.scoped_repositories import (
    ScopedExtractionRepository,
    ScopedFactReviewRepository,
    ScopedMeetingRepository,
    ScopedSemanticIndexRepository,
)
from app.services.answer_integrity import validate_answer_integrity
from app.services.effective_facts_service import EffectiveFactsService
from app.services.evidence_context_builder import EvidenceContextBuilder
from app.services.hybrid_evidence_retrieval_service import (
    HybridEvidenceRetrievalService,
)
from app.services.natural_language_query_service import NaturalLanguageQueryService
from app.services.query_intent_service import QueryIntentService
from app.services.review_service import FactReviewService
from app.services.reviewed_fact_adapter import (
    PROVENANCE_AI_PROPOSED,
    PROVENANCE_REVIEWED_FACT,
    ReviewedFactAdapter,
)
from app.services.reviewed_fact_index_service import ReviewedFactIndexService
from app.services.reviewed_fact_resolver import ReviewedFactResolver
from app.services.semantic_evidence_retrieval_service import (
    SemanticEvidenceRetrievalService,
)
from app.services.semantic_indexing_service import SemanticIndexingService

ORG_A = "org-a-index"
ORG_B = "org-b-index"
MEETING = "m-reviewed-facts"
MEETING_TITLE = "Gateway alignment"
MEETING_DATE = datetime(2026, 8, 20, 10, 0, tzinfo=timezone.utc)
NOW = datetime(2026, 8, 23, 22, 5, tzinfo=timezone.utc)
MODEL = "fake"
VERSION = "1.0"

GROUNDING_EXCERPT = "We are still blocked on the payment gateway."
UNVERIFIED_EXCERPT = "An excerpt that is not in the transcript."


# ---------------------------------------------------------------------------
# Deterministic providers
# ---------------------------------------------------------------------------

class _ConstantEmbeddingProvider:
    """Every text maps to the same unit vector (deterministic, offline)."""

    def __init__(self, dimension: int = 4) -> None:
        self.calls: list[str] = []
        self._vector = [1.0] + [0.0] * (dimension - 1)

    def embed_text(self, text: str) -> list[float]:
        self.calls.append(text)
        return list(self._vector)


class _FailingEmbeddingProvider(_ConstantEmbeddingProvider):
    """A provider that can be made to fail, to exercise the failure path."""

    def __init__(self, dimension: int = 4) -> None:
        super().__init__(dimension)
        self.failing = False

    def embed_text(self, text: str) -> list[float]:
        if self.failing:
            raise EmbeddingError("embedding provider unavailable")
        return super().embed_text(text)


# ---------------------------------------------------------------------------
# Harness: real services over in-memory stores, scoped per organisation
# ---------------------------------------------------------------------------

@dataclass
class Harness:
    semantic: InMemorySemanticIndexRepository = field(
        default_factory=InMemorySemanticIndexRepository
    )
    reviews: InMemoryFactReviewRepository = field(
        default_factory=InMemoryFactReviewRepository
    )
    extractions: InMemoryExtractionRepository = field(
        default_factory=InMemoryExtractionRepository
    )
    meetings: InMemoryMeetingRepository = field(
        default_factory=InMemoryMeetingRepository
    )
    jobs: InMemoryBackgroundJobRepository = field(
        default_factory=InMemoryBackgroundJobRepository
    )
    embedding: _ConstantEmbeddingProvider = field(
        default_factory=_ConstantEmbeddingProvider
    )

    # -- tenant views ----------------------------------------------------

    def scoped(self, organisation_id: str) -> dict:
        return {
            "meetings": ScopedMeetingRepository(self.meetings, organisation_id),
            "extractions": ScopedExtractionRepository(self.extractions, organisation_id),
            "reviews": ScopedFactReviewRepository(self.reviews, organisation_id),
            "semantic": ScopedSemanticIndexRepository(self.semantic, organisation_id),
        }

    def current_revision(self, organisation_id: str):
        repos = self.scoped(organisation_id)

        def _lookup(meeting_id):
            if meeting_id is None:
                return None
            meeting = repos["meetings"].get_by_id(meeting_id)
            if meeting is None:
                return None
            return int(getattr(meeting, "source_revision", 1) or 1)

        return _lookup

    # -- services --------------------------------------------------------

    def review_service(
        self,
        organisation_id: str,
        *,
        on_decision=None,
        clock=lambda: NOW,
    ) -> FactReviewService:
        repos = self.scoped(organisation_id)
        return FactReviewService(
            review_repository=repos["reviews"],
            extraction_repository=repos["extractions"],
            clock=clock,
            on_decision=on_decision,
        )

    def adapter(self, organisation_id: str, *, policy_name: str | None = None):
        repos = self.scoped(organisation_id)
        effective = EffectiveFactsService(
            self.review_service(organisation_id), policy_name=policy_name
        )
        return ReviewedFactAdapter(effective, repos["meetings"])

    def index_service(
        self,
        organisation_id: str,
        *,
        policy_name: str | None = None,
        embedding=None,
    ) -> ReviewedFactIndexService:
        repos = self.scoped(organisation_id)
        indexing = SemanticIndexingService(
            embedding_provider=embedding or self.embedding,
            repository=repos["semantic"],
            embedding_model_name=MODEL,
            representation_version=VERSION,
            current_revision_lookup=self.current_revision(organisation_id),
        )
        return ReviewedFactIndexService(
            adapter=self.adapter(organisation_id, policy_name=policy_name),
            indexing_service=indexing,
            semantic_repository=repos["semantic"],
            meeting_repository=repos["meetings"],
            current_revision_lookup=self.current_revision(organisation_id),
            embedding_model_name=MODEL,
            representation_version=VERSION,
        )

    def resolver(self, organisation_id: str, *, policy_name: str | None = None):
        return ReviewedFactResolver(self.adapter(organisation_id, policy_name=policy_name))

    def retrieval_service(self, organisation_id: str) -> SemanticEvidenceRetrievalService:
        return SemanticEvidenceRetrievalService(
            embedding_provider=self.embedding,
            min_similarity=0.0,
            repository=self.scoped(organisation_id)["semantic"],
            embedding_model_name=MODEL,
            representation_version=VERSION,
        )

    # -- inspection ------------------------------------------------------

    def records(self, organisation_id: str | None = None) -> list:
        records = self.semantic.list_all(organisation_id)
        return sorted(records, key=lambda record: record.evidence_id)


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


def _seed(harness: Harness, organisation_id: str = ORG_A, meeting_id: str = MEETING):
    harness.extractions.save(_extraction(organisation_id, meeting_id))
    harness.meetings.save(_meeting(organisation_id, meeting_id))


def _fact_ids(harness: Harness, organisation_id: str = ORG_A) -> dict:
    """The meeting's fact ids, by fact type.

    A reviewer can only decide on a fact the review store knows about, so
    this follows the real flow: opening the review queue materialises the
    proposals (``ensure_states``), and only then can a fact be confirmed,
    edited or rejected.  The reviewed-fact *index* never materialises
    anything — it reads the derived projection.
    """
    service = harness.review_service(organisation_id)
    states = service.ensure_states(MEETING)
    return {state.fact_type: state.fact_id for state in states}


def _items_by_type(items):
    return {item.metadata["fact_type"]: item for item in items}


def _ground_the_risk(harness: Harness, organisation_id: str = ORG_A):
    """Swap the fixture risk's unverified evidence for a grounded record.

    The default fixture keeps one ungrounded fact on purpose: it is the
    fact the grounding gate excludes.  Tests that need an eligible risk
    (structured-field coverage) give it a worked Stage 37 verdict before
    its identity is ever materialised, by reusing the issue's grounded
    evidence record for the risk.
    """
    extraction = harness.extractions.get_by_meeting_id(MEETING)
    grounded = extraction.issues[0].evidence
    changed = extraction.model_copy(
        update={
            "risks": [
                Risk(description=r.description, severity=r.severity, evidence=grounded)
                for r in extraction.risks
            ]
        }
    )
    harness.extractions.save(changed)


def _pre_gate_risk_item(harness: Harness, organisation_id: str = ORG_A) -> EvidenceItem:
    """A risk item exactly as the adapter emitted it before the gate.

    Recreates the pre-53B.2 output shape — grounded ``False``, review
    status ``proposed`` — so tests can index a record the policy no longer
    permits and prove every consumer refuses it.
    """
    fact_id = _fact_ids(harness, organisation_id)["risk"]
    return EvidenceItem(
        evidence_id=_make_evidence_id(EvidenceType.REVIEWED_FACT, None, MEETING, fact_id),
        evidence_type=EvidenceType.REVIEWED_FACT,
        entity_id=None,
        meeting_id=MEETING,
        mention_id=None,
        source_text=UNVERIFIED_EXCERPT,
        timestamp=MEETING_DATE,
        summary="The rollout may slip.",
        severity_weight=0,
        type_priority=99,
        metadata={
            "provenance": PROVENANCE_AI_PROPOSED,
            "fact_id": fact_id,
            "fact_type": "risk",
            "organisation_id": organisation_id,
            "review_status": "proposed",
            "review_revision_version": None,
            "reviewer_user_id": None,
            "reviewed_at": None,
            "grounded": False,
            "match_type": "unverified",
            "match_score": None,
            "speaker": None,
            "evidence_start": None,
            "evidence_end": None,
            "legacy": False,
            "source_revision": 1,
            "effective_values": {"description": "The rollout may slip."},
            "original_values": {"description": "The rollout may slip."},
            "transcript_verified": False,
        },
        source_reference="Reviewed fact",
    )


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def harness() -> Harness:
    store = Harness()
    _seed(store)
    return store


@pytest.fixture
def set_flag(monkeypatch):
    def _set(value: str) -> None:
        monkeypatch.setattr(settings, "reviewed_facts_in_intelligence", value)

    return _set


# ---------------------------------------------------------------------------
# API-level fixtures (the reconciliation endpoint)
# ---------------------------------------------------------------------------

@pytest.fixture
def client():
    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


#: Identities created by an API test.  The bootstrap endpoint closes once
#: the first owner exists, so a leftover identity would break later tests.
_CREATED: dict[str, list[str]] = {"organisations": [], "users": []}


@pytest.fixture(autouse=True)
def _isolate_identities():
    yield
    from app.api.auth import get_auth_repository

    repository = get_auth_repository()
    for organisation_id in list(_CREATED["organisations"]):
        try:
            repository.delete_organisation(organisation_id)
        except Exception:
            pass
    for user_id in list(_CREATED["users"]):
        try:
            repository.delete_user(user_id)
        except Exception:
            pass
    _CREATED["organisations"].clear()
    _CREATED["users"].clear()


@pytest.fixture
def organisation(client):
    from app.api.meetings import _extraction_repository, _meeting_repository

    slug = f"rev-index-{uuid.uuid4().hex[:8]}"
    response = client.post(
        "/api/v1/auth/bootstrap",
        json={
            "organisation_name": "Reviewed Fact Index Org",
            "slug": slug,
            "admin_email": f"{slug}@example.invalid",
            "password": "Reviewed-Index-1",
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    organisation_id = body["organisation"]["organisation_id"]
    user_id = body["user"]["user_id"]
    _CREATED["organisations"].append(organisation_id)
    _CREATED["users"].append(user_id)

    # A stored extraction and its meeting, as the pipeline would leave them.
    # The meeting id is unique per test: the meeting store is process-wide.
    meeting_id = f"m-review-{uuid.uuid4().hex[:8]}"
    _meeting_repository.save(_meeting(organisation_id, meeting_id))
    _extraction_repository.save(_extraction(organisation_id, meeting_id))

    return {
        "organisation_id": organisation_id,
        "user_id": user_id,
        "meeting_id": meeting_id,
        "token": body["token"]["access_token"],
        "headers": {
            "Authorization": f"Bearer {body['token']['access_token']}",
            "X-Organisation-ID": organisation_id,
        },
    }


# ---------------------------------------------------------------------------
# 1. The feature flag
# ---------------------------------------------------------------------------

class TestFeatureFlag:
    def test_the_flag_defaults_to_off(self):
        default = Settings.model_fields["reviewed_facts_in_intelligence"].default
        assert default == "off"

    def test_an_invalid_flag_value_is_rejected(self):
        with pytest.raises(ValidationError):
            Settings(reviewed_facts_in_intelligence="maybe")

    def test_the_flag_has_exactly_one_interpretation_point(self, set_flag):
        set_flag("indexed")
        assert settings.reviewed_facts_indexed is True
        set_flag("off")
        assert settings.reviewed_facts_indexed is False

    def test_flag_off_indexes_nothing_and_creates_no_embedding_calls(
        self, harness, set_flag
    ):
        set_flag("off")
        result = harness.index_service(ORG_A).sync_meeting(MEETING)

        assert result.enabled is False
        assert result.indexed == 0
        assert result.removed == 0
        assert harness.records() == []
        # No reviewed fact is ever embedded while the flag is off.
        assert harness.embedding.calls == []


# ---------------------------------------------------------------------------
# 2. Indexing
# ---------------------------------------------------------------------------

class TestIndexing:
    def test_flag_indexed_inserts_the_policy_permitted_adapter_items(
        self, harness, set_flag
    ):
        set_flag("indexed")
        desired = harness.adapter(ORG_A).build_evidence_items(MEETING)
        result = harness.index_service(ORG_A).sync_meeting(MEETING)

        assert result.enabled is True
        assert result.indexed == len(desired) == 3
        assert result.failed == 0

        records = harness.records(ORG_A)
        assert {record.evidence_id for record in records} == {
            item.evidence_id for item in desired
        }
        for record in records:
            assert record.organisation_id == ORG_A
            assert record.meeting_id == MEETING
            assert record.source_revision == 1
            assert record.embedding_model == MODEL
            assert record.representation_version == VERSION

    def test_indexed_records_carry_the_review_provenance_in_their_fingerprint(
        self, harness, set_flag
    ):
        set_flag("indexed")
        harness.index_service(ORG_A).sync_meeting(MEETING)
        records = {record.evidence_id: record for record in harness.records(ORG_A)}

        for item in harness.adapter(ORG_A).build_evidence_items(MEETING):
            record = records[item.evidence_id]
            assert record.representation_hash != ""
            assert record.embedding  # a real vector was produced

    def test_observation_records_are_untouched_by_the_reviewed_fact_integration(
        self, harness, set_flag
    ):
        set_flag("indexed")
        # An observation-derived record, indexed through the normal path.
        observation = EvidenceItem(
            evidence_id=_make_evidence_id(EvidenceType.OBSERVATION, "e-1", MEETING, "o1"),
            evidence_type=EvidenceType.OBSERVATION,
            entity_id="e-1",
            meeting_id=MEETING,
            summary="Gateway mentioned in the meeting.",
            timestamp=MEETING_DATE,
            source_text=GROUNDING_EXCERPT,
        )
        repos = harness.scoped(ORG_A)
        SemanticIndexingService(
            embedding_provider=harness.embedding,
            repository=repos["semantic"],
            embedding_model_name=MODEL,
            representation_version=VERSION,
        ).index_evidence(observation, source_revision=1, meeting_id=MEETING)
        before = {r.evidence_id: r for r in harness.records(ORG_A)}

        harness.index_service(ORG_A).sync_meeting(MEETING)

        after = {r.evidence_id: r for r in harness.records(ORG_A)}
        assert set(after) == set(before) | {
            item.evidence_id for item in harness.adapter(ORG_A).build_evidence_items(MEETING)
        }
        observation_record = after[observation.evidence_id]
        assert observation_record.representation_hash == before[observation.evidence_id].representation_hash
        assert observation_record.embedding == before[observation.evidence_id].embedding
        assert observation_record.indexed_at == before[observation.evidence_id].indexed_at

    def test_the_observation_representation_is_unchanged_by_the_new_evidence_type(
        self, harness, set_flag
    ):
        """A new evidence type must not invalidate the observation corpus."""
        set_flag("indexed")
        observation = EvidenceItem(
            evidence_id=_make_evidence_id(EvidenceType.OBSERVATION, "e-1", MEETING, "o1"),
            evidence_type=EvidenceType.OBSERVATION,
            entity_id="e-1",
            meeting_id=MEETING,
            summary="Gateway mentioned in the meeting.",
            timestamp=MEETING_DATE,
            source_text=GROUNDING_EXCERPT,
        )
        from app.services.semantic_evidence_retrieval_service import (
            SemanticEvidenceRetrievalService as _Service,
        )

        representation = _Service._make_evidence_representation(observation)
        assert representation == (
            f"OBSERVATION | e-1 | {observation.summary} | {GROUNDING_EXCERPT}"
        )

    def test_the_sync_is_deterministic_and_idempotent(self, harness, set_flag):
        set_flag("indexed")
        indexer = harness.index_service(ORG_A)

        first = indexer.sync_meeting(MEETING)
        after_first = {r.evidence_id: r for r in harness.records(ORG_A)}
        embeddings_after_first = len(harness.embedding.calls)

        second = indexer.sync_meeting(MEETING)
        after_second = {r.evidence_id: r for r in harness.records(ORG_A)}

        # The first pass writes every record; the second pass writes
        # nothing at all and reports the reuse honestly.
        assert first.inserted == first.indexed == 3
        assert first.updated == first.unchanged == 0
        assert second.unchanged == 3
        assert second.inserted == second.updated == second.indexed == 0
        assert set(after_first) == set(after_second)
        # Nothing changed, so nothing was re-embedded.
        assert len(harness.embedding.calls) == embeddings_after_first
        for evidence_id, record in after_first.items():
            assert after_second[evidence_id].representation_hash == record.representation_hash
            assert after_second[evidence_id].embedding == record.embedding


# ---------------------------------------------------------------------------
# 3. Invalidation: decisions and policy changes
# ---------------------------------------------------------------------------

class TestInvalidation:
    def test_confirming_a_fact_updates_its_indexed_representation(
        self, harness, set_flag
    ):
        set_flag("indexed")
        indexer = harness.index_service(ORG_A)
        indexer.sync_meeting(MEETING)
        before = {r.evidence_id: r for r in harness.records(ORG_A)}
        fact_id = _fact_ids(harness)["issue"]
        evidence_id = _make_evidence_id(EvidenceType.REVIEWED_FACT, None, MEETING, fact_id)

        harness.review_service(ORG_A).confirm(fact_id, "reviewer-1")
        indexer.sync_meeting(MEETING)
        after = {r.evidence_id: r for r in harness.records(ORG_A)}

        # The record is replaced, not duplicated.
        assert set(after) == set(before)
        assert after[evidence_id].representation_hash != before[evidence_id].representation_hash

    def test_editing_a_fact_updates_its_indexed_representation(
        self, harness, set_flag
    ):
        set_flag("indexed")
        indexer = harness.index_service(ORG_A)
        indexer.sync_meeting(MEETING)
        before = {r.evidence_id: r for r in harness.records(ORG_A)}
        fact_id = _fact_ids(harness)["task"]
        evidence_id = _make_evidence_id(EvidenceType.REVIEWED_FACT, None, MEETING, fact_id)

        harness.review_service(ORG_A).edit(
            fact_id, "reviewer-1", {"description": "Chase the vendor for credentials."}
        )
        indexer.sync_meeting(MEETING)
        after = {r.evidence_id: r for r in harness.records(ORG_A)}

        assert set(after) == set(before)
        assert after[evidence_id].representation_hash != before[evidence_id].representation_hash

    def test_rejecting_a_fact_removes_its_index_record(self, harness, set_flag):
        set_flag("indexed")
        indexer = harness.index_service(ORG_A)
        indexer.sync_meeting(MEETING)
        assert len(harness.records(ORG_A)) == 3
        fact_id = _fact_ids(harness)["issue"]
        evidence_id = _make_evidence_id(EvidenceType.REVIEWED_FACT, None, MEETING, fact_id)

        harness.review_service(ORG_A).reject(fact_id, "reviewer-1")
        result = indexer.sync_meeting(MEETING)

        assert result.removed == 1
        remaining = {r.evidence_id for r in harness.records(ORG_A)}
        assert evidence_id not in remaining
        assert len(remaining) == 2

    def test_switching_to_confirmed_only_removes_previously_indexed_proposals(
        self, harness, set_flag
    ):
        set_flag("indexed")
        permissive = harness.index_service(ORG_A, policy_name="confirmed_and_proposed")
        permissive.sync_meeting(MEETING)
        assert len(harness.records(ORG_A)) == 3

        strict = harness.index_service(ORG_A, policy_name="confirmed_only")
        result = strict.sync_meeting(MEETING)

        # Proposed facts are no longer permitted, so their records go.
        assert result.removed == 3
        assert harness.records(ORG_A) == []

    def test_a_stale_record_fails_the_current_eligibility_validation(
        self, harness, set_flag
    ):
        set_flag("indexed")
        indexer = harness.index_service(ORG_A)
        indexer.sync_meeting(MEETING)
        fact_id = _fact_ids(harness)["issue"]
        stale_evidence_id = _make_evidence_id(
            EvidenceType.REVIEWED_FACT, None, MEETING, fact_id
        )

        # The fact changes, but the index is not refreshed: the stored
        # representation no longer matches the current fact.
        harness.review_service(ORG_A).edit(
            fact_id, "reviewer-1", {"description": "Payment gateway is no longer blocked."}
        )
        resolver = harness.resolver(ORG_A)
        matches = harness.retrieval_service(ORG_A).search_persisted(
            query="payment gateway",
            source_lookup={}.get,
            record_resolver=resolver.resolve,
            organisation_id=ORG_A,
            current_revision_lookup=harness.current_revision(ORG_A),
        )
        # The stale record is not passed on as though it were current; the
        # untouched facts are still current and remain retrievable.
        assert stale_evidence_id not in {match.evidence_id for match in matches}

    def test_a_rejected_fact_is_never_returned_even_without_a_resync(
        self, harness, set_flag
    ):
        set_flag("indexed")
        indexer = harness.index_service(ORG_A)
        indexer.sync_meeting(MEETING)
        fact_id = _fact_ids(harness)["issue"]
        rejected_evidence_id = _make_evidence_id(
            EvidenceType.REVIEWED_FACT, None, MEETING, fact_id
        )
        harness.review_service(ORG_A).reject(fact_id, "reviewer-1")
        # Deliberately no resync: the obsolete records stay in the index.
        assert len(harness.records(ORG_A)) == 3

        resolver = harness.resolver(ORG_A)
        matches = harness.retrieval_service(ORG_A).search_persisted(
            query="payment gateway",
            source_lookup={}.get,
            record_resolver=resolver.resolve,
            organisation_id=ORG_A,
            current_revision_lookup=harness.current_revision(ORG_A),
        )
        assert rejected_evidence_id not in {match.evidence_id for match in matches}


# ---------------------------------------------------------------------------
# 4. The fail-closed retrieval boundary
# ---------------------------------------------------------------------------

class TestRetrievalGuard:
    def test_turning_the_flag_off_prevents_indexed_facts_from_reaching_the_answer(
        self, harness, set_flag
    ):
        set_flag("indexed")
        harness.index_service(ORG_A).sync_meeting(MEETING)
        assert len(harness.records(ORG_A)) == 3

        set_flag("off")
        resolver = harness.resolver(ORG_A)
        matches = harness.retrieval_service(ORG_A).search_persisted(
            query="payment gateway",
            source_lookup={}.get,
            record_resolver=resolver.resolve,
            organisation_id=ORG_A,
            current_revision_lookup=harness.current_revision(ORG_A),
        )
        assert matches == []

    def test_an_enabled_flag_returns_the_currently_eligible_fact(
        self, harness, set_flag
    ):
        set_flag("indexed")
        harness.index_service(ORG_A).sync_meeting(MEETING)
        resolver = harness.resolver(ORG_A)
        matches = harness.retrieval_service(ORG_A).search_persisted(
            query="payment gateway",
            source_lookup={}.get,
            record_resolver=resolver.resolve,
            organisation_id=ORG_A,
            current_revision_lookup=harness.current_revision(ORG_A),
        )
        assert len(matches) == 3
        assert all(match.evidence.evidence_type == EvidenceType.REVIEWED_FACT for match in matches)

    def test_a_failing_eligibility_check_fails_closed(self, harness, set_flag):
        set_flag("indexed")
        harness.index_service(ORG_A).sync_meeting(MEETING)

        class _BrokenAdapter:
            def build_evidence_items(self, meeting_id):
                raise RuntimeError("review store unavailable")

        resolver = ReviewedFactResolver(_BrokenAdapter())
        matches = harness.retrieval_service(ORG_A).search_persisted(
            query="payment gateway",
            source_lookup={}.get,
            record_resolver=resolver.resolve,
            organisation_id=ORG_A,
            current_revision_lookup=harness.current_revision(ORG_A),
        )
        assert matches == []

    def test_one_organisation_cannot_index_or_retrieve_another_organisation_s_facts(
        self, harness, set_flag
    ):
        set_flag("indexed")
        org_a_ids = {
            item.evidence_id
            for item in harness.adapter(ORG_A).build_evidence_items(MEETING)
        }

        # Organisation A indexes its meeting.
        harness.index_service(ORG_A).sync_meeting(MEETING)
        # Organisation B has no extraction for that meeting: it indexes
        # nothing, and A's records stay invisible to it.
        org_b_result = harness.index_service(ORG_B).sync_meeting(MEETING)
        assert org_b_result.indexed == 0

        resolver_b = harness.resolver(ORG_B)
        matches = harness.retrieval_service(ORG_B).search_persisted(
            query="payment gateway",
            source_lookup={}.get,
            record_resolver=resolver_b.resolve,
            organisation_id=ORG_B,
            current_revision_lookup=harness.current_revision(ORG_B),
        )
        assert matches == []

        # Organisation B's own meeting indexes and retrieves only its own
        # facts.
        _seed(harness, ORG_B, "m-foreign")
        org_b_foreign = harness.index_service(ORG_B).sync_meeting("m-foreign")
        assert org_b_foreign.indexed == 3
        assert {r.organisation_id for r in harness.records()} == {ORG_A, ORG_B}

        matches = harness.retrieval_service(ORG_B).search_persisted(
            query="payment gateway",
            source_lookup={}.get,
            record_resolver=resolver_b.resolve,
            organisation_id=ORG_B,
            current_revision_lookup=harness.current_revision(ORG_B),
        )
        returned = {match.evidence_id for match in matches}
        assert returned and not (returned & org_a_ids)
        assert {
            match.evidence.metadata["organisation_id"] for match in matches
        } == {ORG_B}

    def test_a_failed_index_sync_cannot_make_stale_facts_reachable(
        self, harness, set_flag
    ):
        set_flag("indexed")
        provider = _FailingEmbeddingProvider()
        indexer = harness.index_service(ORG_A, embedding=provider)
        indexer.sync_meeting(MEETING)
        assert len(harness.records(ORG_A)) == 3

        fact_id = _fact_ids(harness)["issue"]
        stale_evidence_id = _make_evidence_id(
            EvidenceType.REVIEWED_FACT, None, MEETING, fact_id
        )
        harness.review_service(ORG_A).edit(
            fact_id, "reviewer-1", {"description": "Payment gateway is no longer blocked."}
        )
        provider.failing = True
        result = indexer.sync_meeting(MEETING)
        # Only the changed fact needed a new embedding; the unchanged ones
        # reused theirs.  The changed one failed and is reported, the
        # unchanged ones claim no write.
        assert result.failed == 1
        assert result.unchanged == 2
        assert result.inserted == result.updated == result.indexed == 0

        # The stale record is still on disk, but it can never be served.
        resolver = harness.resolver(ORG_A)
        matches = harness.retrieval_service(ORG_A).search_persisted(
            query="payment gateway",
            source_lookup={}.get,
            record_resolver=resolver.resolve,
            organisation_id=ORG_A,
            current_revision_lookup=harness.current_revision(ORG_A),
        )
        assert stale_evidence_id not in {match.evidence_id for match in matches}


# ---------------------------------------------------------------------------
# 4b. The grounding gate (Stage 53B.2)
# ---------------------------------------------------------------------------

class TestGroundingGate:
    """An ungrounded fact is ineligible for intelligence output.

    ``grounded`` is the Stage 37 verdict; a review decision changes a
    fact's status, never its verdict.  Every eligible fact passed BOTH
    rules, every ineligible one is refused by every consumer: the adapter,
    the index sync, the resolver, the semantic retrieval service, the
    hybrid retrieval service, the fallback probe and the full query
    pipeline.
    """

    def test_a_grounded_proposed_fact_stays_eligible(self, harness, set_flag):
        set_flag("indexed")
        harness.index_service(ORG_A).sync_meeting(MEETING)
        ids = _fact_ids(harness)
        issue_evidence_id = _make_evidence_id(
            EvidenceType.REVIEWED_FACT, None, MEETING, ids["issue"]
        )

        items = _items_by_type(harness.adapter(ORG_A).build_evidence_items(MEETING))
        issue = items["issue"]
        assert issue.metadata["grounded"] is True
        assert issue.metadata["provenance"] == PROVENANCE_AI_PROPOSED

        item = harness.resolver(ORG_A).resolve(
            SimpleNamespace(evidence_id=issue_evidence_id, meeting_id=MEETING)
        )
        assert item is not None
        assert item.metadata["fact_id"] == ids["issue"]

    def test_an_ungrounded_fact_is_never_indexed_or_served(self, harness, set_flag):
        set_flag("indexed")
        ids = _fact_ids(harness)
        result = harness.index_service(ORG_A).sync_meeting(MEETING)

        assert result.indexed == 3
        risk_evidence_id = _make_evidence_id(
            EvidenceType.REVIEWED_FACT, None, MEETING, ids["risk"]
        )
        assert risk_evidence_id not in {r.evidence_id for r in harness.records()}
        # The adapter is the gate: the resolver's per-request derivation
        # cannot produce an item for the ungrounded fact either.
        assert "risk" not in _items_by_type(
            harness.adapter(ORG_A).build_evidence_items(MEETING)
        )

    def test_grounded_confirmed_and_edited_facts_stay_eligible(self, harness, set_flag):
        set_flag("indexed")
        indexer = harness.index_service(ORG_A)
        indexer.sync_meeting(MEETING)
        ids = _fact_ids(harness)
        harness.review_service(ORG_A).confirm(ids["issue"], "reviewer-1")
        harness.review_service(ORG_A).edit(ids["task"], "reviewer-1", {"owner": "Nadia"})
        second = indexer.sync_meeting(MEETING)

        # Both grounded facts changed their representation and were
        # re-indexed in place; the decision record was untouched.
        assert second.updated == 2
        assert second.unchanged == 1

        items = _items_by_type(harness.adapter(ORG_A).build_evidence_items(MEETING))
        assert items["issue"].metadata["review_status"] == "confirmed"
        assert items["task"].metadata["provenance"] == PROVENANCE_REVIEWED_FACT
        assert items["task"].metadata["effective_values"]["owner"] == "Nadia"

        task_evidence_id = _make_evidence_id(
            EvidenceType.REVIEWED_FACT, None, MEETING, ids["task"]
        )
        item = harness.resolver(ORG_A).resolve(
            SimpleNamespace(evidence_id=task_evidence_id, meeting_id=MEETING)
        )
        assert item is not None
        assert item.metadata["effective_values"]["owner"] == "Nadia"

    def test_an_ungrounded_confirmed_fact_stays_reviewable_but_has_no_index_record(
        self, harness, set_flag
    ):
        set_flag("indexed")
        ids = _fact_ids(harness)
        harness.review_service(ORG_A).confirm(ids["risk"], "reviewer-1")

        state = harness.reviews.get_state(ids["risk"])
        # The decision exists and is legible in the review workspace...
        assert state.status == ReviewStatus.CONFIRMED
        assert state.grounded is False
        # ...but the fact is not an intelligence item and gets no index
        # record.
        result = harness.index_service(ORG_A).sync_meeting(MEETING)
        risk_evidence_id = _make_evidence_id(
            EvidenceType.REVIEWED_FACT, None, MEETING, ids["risk"]
        )
        assert result.indexed == 3
        assert risk_evidence_id not in {r.evidence_id for r in harness.records()}

    def test_a_rejected_fact_stays_ineligible_even_when_it_was_grounded(
        self, harness, set_flag
    ):
        set_flag("indexed")
        indexer = harness.index_service(ORG_A)
        indexer.sync_meeting(MEETING)
        ids = _fact_ids(harness)
        harness.review_service(ORG_A).reject(ids["issue"], "reviewer-1")

        items = _items_by_type(harness.adapter(ORG_A).build_evidence_items(MEETING))
        # The verdict is grounded=True — the status rule still excludes it.
        assert "issue" not in items
        result = indexer.sync_meeting(MEETING)
        issue_evidence_id = _make_evidence_id(
            EvidenceType.REVIEWED_FACT, None, MEETING, ids["issue"]
        )
        assert result.removed == 1
        assert issue_evidence_id not in {r.evidence_id for r in harness.records(ORG_A)}

    def test_confirmed_only_still_requires_grounding(self, harness, set_flag):
        set_flag("indexed")
        ids = _fact_ids(harness)
        service = harness.review_service(ORG_A)
        # The confirmed issue is grounded; the confirmed risk is not.
        service.confirm(ids["issue"], "reviewer-1")
        service.confirm(ids["risk"], "reviewer-1")

        strict_items = _items_by_type(
            harness.adapter(ORG_A, policy_name="confirmed_only").build_evidence_items(MEETING)
        )
        assert set(strict_items) == {"issue"}

        result = harness.index_service(ORG_A, policy_name="confirmed_only").sync_meeting(MEETING)
        assert result.indexed == 1
        assert {r.evidence_id for r in harness.records()} == {
            _make_evidence_id(EvidenceType.REVIEWED_FACT, None, MEETING, ids["issue"])
        }

    def test_a_review_mutation_never_promotes_grounding(self, harness, set_flag):
        set_flag("indexed")
        ids = _fact_ids(harness)
        service = harness.review_service(ORG_A)
        service.confirm(ids["risk"], "reviewer-1")
        service.edit(ids["risk"], "reviewer-1", {"severity": "high"})

        state = harness.reviews.get_state(ids["risk"])
        assert state.status == ReviewStatus.EDITED
        # A decision corrects a value or a status; it never re-verifies
        # the excerpt against the transcript.
        assert state.grounded is False

        items = _items_by_type(harness.adapter(ORG_A).build_evidence_items(MEETING))
        assert "risk" not in items
        harness.index_service(ORG_A).sync_meeting(MEETING)
        risk_evidence_id = _make_evidence_id(
            EvidenceType.REVIEWED_FACT, None, MEETING, ids["risk"]
        )
        assert risk_evidence_id not in {r.evidence_id for r in harness.records()}

    def test_a_sync_removes_pre_gate_records_of_ungrounded_facts_under_every_key(
        self, harness, set_flag
    ):
        set_flag("indexed")
        stale = _pre_gate_risk_item(harness)
        _index_items(harness, ORG_A, [stale], model=MODEL)
        _index_items(harness, ORG_A, [stale], model="fake-v1")
        assert len(harness.records(ORG_A)) == 2

        result = harness.index_service(ORG_A).sync_meeting(MEETING)

        assert result.removed == 2
        assert stale.evidence_id not in {r.evidence_id for r in harness.records()}
        # The permitted facts are indexed in the same pass.
        assert result.indexed == 3
        assert len(harness.records(ORG_A)) == 3

    def test_the_cleanup_spares_observations_and_foreign_tenants(
        self, harness, set_flag
    ):
        set_flag("indexed")
        stale = _pre_gate_risk_item(harness)
        _index_items(harness, ORG_A, [stale], model=MODEL)
        observation = EvidenceItem(
            evidence_id=_make_evidence_id(EvidenceType.OBSERVATION, "e-1", MEETING, "o1"),
            evidence_type=EvidenceType.OBSERVATION,
            entity_id="e-1",
            meeting_id=MEETING,
            summary="Gateway mentioned in the meeting.",
            timestamp=MEETING_DATE,
            severity_weight=0,
            type_priority=1,
        )
        _index_items(harness, ORG_A, [observation], model="fake-v1")
        _seed(harness, ORG_B, "m-foreign")
        other_items = harness.adapter(ORG_B).build_evidence_items("m-foreign")
        _index_items(harness, ORG_B, other_items, model="fake-v1")

        harness.index_service(ORG_A).sync_meeting(MEETING)

        assert stale.evidence_id not in {r.evidence_id for r in harness.records()}
        kept_observation = [
            r for r in harness.records() if r.evidence_id == observation.evidence_id
        ]
        assert len(kept_observation) == 1
        assert kept_observation[0].embedding_model == "fake-v1"
        foreign_ids = {
            r.evidence_id for r in harness.records() if r.organisation_id == ORG_B
        }
        assert foreign_ids == {item.evidence_id for item in other_items}

    def _stale_setup(self, harness, set_flag):
        """The flag on, the grounded facts indexed, one pre-gate record."""
        set_flag("indexed")
        harness.index_service(ORG_A).sync_meeting(MEETING)
        stale = _pre_gate_risk_item(harness)
        _index_items(harness, ORG_A, [stale], model=MODEL)
        return stale

    def test_a_stale_persisted_record_of_an_ungrounded_fact_is_never_served(
        self, harness, set_flag
    ):
        stale = self._stale_setup(harness, set_flag)
        ids = _fact_ids(harness)

        matches = harness.retrieval_service(ORG_A).search_persisted(
            query="the rollout may slip",
            source_lookup={}.get,
            record_resolver=harness.resolver(ORG_A).resolve,
            organisation_id=ORG_A,
            current_revision_lookup=harness.current_revision(ORG_A),
        )
        returned = {match.evidence_id for match in matches}
        assert stale.evidence_id not in returned
        # The constant embedding provider gives every record the same
        # score, so the exclusion is the eligibility gate, not a ranking
        # miss — and the grounded facts remain servable through the
        # identical call.
        assert returned == {
            _make_evidence_id(EvidenceType.REVIEWED_FACT, None, MEETING, ids[fact_type])
            for fact_type in ("issue", "task", "decision")
        }

    def test_hybrid_retrieval_never_rehydrates_a_stale_ungrounded_record(
        self, harness, set_flag
    ):
        stale = self._stale_setup(harness, set_flag)

        hybrid = HybridEvidenceRetrievalService(
            structured_service=SimpleNamespace(
                retrieve_evidence=lambda **kwargs: [],
                build_semantic_corpus=lambda current_time: [],
            ),
            semantic_service=harness.retrieval_service(ORG_A),
            semantic_corpus_provider=lambda current_time: [],
            current_revision_lookup=harness.current_revision(ORG_A),
            organisation_id=ORG_A,
            reviewed_fact_resolver=harness.resolver(ORG_A),
        )
        items = hybrid.retrieve_evidence(
            intent=QueryIntent.ORGANISATION_RISKS,
            entity_id=None,
            entity_resolution=None,
            query_text="the rollout may slip",
            current_time=NOW,
            max_items=10,
        )

        returned = {item.evidence_id for item in items}
        assert stale.evidence_id not in returned
        assert all(item.evidence_type == EvidenceType.REVIEWED_FACT for item in items)

    def test_the_lexical_fallback_probe_never_serves_a_stale_ungrounded_record(
        self, harness, set_flag
    ):
        from app.services.query_fallback import LexicalSufficiencyFallback

        stale = self._stale_setup(harness, set_flag)
        ids = _fact_ids(harness)

        fallback = LexicalSufficiencyFallback(
            semantic_service=harness.retrieval_service(ORG_A),
            corpus_provider=lambda current_time: [],
            current_revision_lookup=harness.current_revision(ORG_A),
            organisation_id=ORG_A,
            record_resolver=harness.resolver(ORG_A).resolve,
        )
        probed = fallback.probe(
            "the rollout may slip", current_time=NOW, max_items=10
        )
        # The question lexically overlaps the ungrounded fact's summary, so
        # only the resolver gate keeps the stale record out.
        assert stale.evidence_id not in {item.evidence_id for item in probed}

        gateway = fallback.probe(
            "the payment gateway is blocked", current_time=NOW, max_items=10
        )
        # The mechanism is the gate, not the probe: the grounded issue fact
        # IS servable through the identical call.
        issue_id = _make_evidence_id(
            EvidenceType.REVIEWED_FACT, None, MEETING, ids["issue"]
        )
        assert issue_id in {item.evidence_id for item in gateway}

    def test_the_full_query_path_excludes_the_record_and_neither_withholds_nor_trims(
        self, harness, set_flag
    ):
        stale = self._stale_setup(harness, set_flag)

        service = _query_service(harness, ORG_A, resolver=harness.resolver(ORG_A))
        answer = service.query(
            NaturalLanguageQuery(
                query_id="q-gate",
                question="what are the biggest risks across the organisation",
                current_time=NOW,
            )
        )

        # A normal, citable answer: not an abstention, and not a Stage 38
        # citation trim — the fake provider cites everything it is given,
        # so if the record had reached retrieval it would have been cited
        # and returned.  Its absence is proof the eligibility gate refused
        # it before the pipeline ever saw it.
        assert answer.evidence
        returned = {item.evidence_id for item in answer.evidence}
        assert stale.evidence_id not in returned
        assert all(
            item.evidence_type == EvidenceType.REVIEWED_FACT
            for item in answer.evidence
        )
        assert not answer.insufficient_evidence
        assert answer.abstention_reason is None


# ---------------------------------------------------------------------------
# 5. Review-action integration
# ---------------------------------------------------------------------------

class TestReviewIntegration:
    def test_a_decision_reconciles_the_affected_meeting(self, harness, set_flag):
        set_flag("indexed")
        calls: list[tuple[str, list[str]]] = []
        service = harness.review_service(
            ORG_A, on_decision=lambda meeting_id, ids: calls.append((meeting_id, list(ids)))
        )
        fact_id = _fact_ids(harness)["issue"]

        service.confirm(fact_id, "reviewer-1")

        assert calls == [(MEETING, [fact_id])]
        # The confirmed fact is indexed with its human-reviewed provenance.
        resolver = harness.resolver(ORG_A)
        item = resolver.resolve(
            SimpleNamespace(evidence_id=_make_evidence_id(EvidenceType.REVIEWED_FACT, None, MEETING, fact_id), meeting_id=MEETING)
        )
        assert item is not None
        assert item.metadata["provenance"] == PROVENANCE_REVIEWED_FACT

    def test_an_idempotent_decision_does_not_reconcile_again(self, harness, set_flag):
        set_flag("indexed")
        calls: list[tuple[str, list[str]]] = []
        service = harness.review_service(
            ORG_A, on_decision=lambda meeting_id, ids: calls.append((meeting_id, list(ids)))
        )
        fact_id = _fact_ids(harness)["issue"]
        service.confirm(fact_id, "reviewer-1")
        service.confirm(fact_id, "reviewer-1")
        assert len(calls) == 1

    def test_partial_bulk_confirmation_reconciles_only_the_facts_that_changed(
        self, harness, set_flag
    ):
        set_flag("indexed")
        calls: list[tuple[str, list[str]]] = []
        service = harness.review_service(
            ORG_A, on_decision=lambda meeting_id, ids: calls.append((meeting_id, list(ids)))
        )
        fact_ids = _fact_ids(harness)
        already = fact_ids["issue"]
        service.confirm(already, "reviewer-1")
        calls.clear()

        result = service.bulk_confirm(
            [fact_ids["task"], "fact-does-not-exist"], "reviewer-1"
        )

        assert result.affected == 1
        assert result.fact_ids == [fact_ids["task"]]
        assert [entry["fact_id"] for entry in result.skipped] == ["fact-does-not-exist"]
        # Only the fact that actually changed is reconciled.
        assert calls == [(MEETING, [fact_ids["task"]])]

    def test_review_actions_do_not_change_the_meeting_revision_or_schedule_work(
        self, harness, set_flag
    ):
        set_flag("indexed")
        indexer = harness.index_service(ORG_A)
        indexer.sync_meeting(MEETING)
        meeting_before = harness.meetings.get_by_id(MEETING).model_dump()
        extraction_before = harness.extractions.get_by_meeting_id(MEETING).model_dump()
        fact_id = _fact_ids(harness)["issue"]

        service = harness.review_service(ORG_A)
        service.confirm(fact_id, "reviewer-1")
        service.edit(fact_id, "reviewer-1", {"description": "Payment gateway is blocked."})
        service.reject(_fact_ids(harness)["decision"], "reviewer-1")

        assert harness.meetings.get_by_id(MEETING).model_dump() == meeting_before
        assert harness.extractions.get_by_meeting_id(MEETING).model_dump() == extraction_before
        # No processing job was created by a review decision.
        assert set(harness.jobs.counts().values()) == {0}

    def test_a_failing_integration_never_rolls_back_a_committed_decision(
        self, harness, set_flag
    ):
        set_flag("indexed")

        def _explode(meeting_id, fact_ids):
            raise RuntimeError("index unavailable")

        service = harness.review_service(ORG_A, on_decision=_explode)
        fact_id = _fact_ids(harness)["issue"]

        state = service.confirm(fact_id, "reviewer-1")

        # The decision is committed, even though the integration failed.
        assert state.status == ReviewStatus.CONFIRMED
        assert state.revision_version == 2


# ---------------------------------------------------------------------------
# 6. Backfill
# ---------------------------------------------------------------------------

class TestBackfill:
    def test_pre_existing_meetings_can_be_backfilled_without_re_extraction(
        self, harness, set_flag
    ):
        set_flag("indexed")
        extraction_before = harness.extractions.get_by_meeting_id(MEETING).model_dump()

        outcome = harness.index_service(ORG_A).sync_organisation()
        results = outcome.results

        assert len(results) == 1
        assert results[0].meeting_id == MEETING
        assert results[0].inserted == results[0].indexed == 3
        # One meeting, fewer than the page size: there is nothing to continue.
        assert outcome.next_cursor is None
        assert len(harness.records(ORG_A)) == 3
        # The stored extraction was read, never rewritten or re-run.
        assert harness.extractions.get_by_meeting_id(MEETING).model_dump() == extraction_before
        assert set(harness.jobs.counts().values()) == {0}

    def test_the_backfill_is_bounded(self, harness, set_flag):
        set_flag("indexed")
        for index in range(5):
            _seed(harness, ORG_A, f"m-bulk-{index}")
        outcome = harness.index_service(ORG_A).sync_organisation(limit=2)
        assert len(outcome.results) == 2
        # Six meetings exist and the page is full: the pass continues.
        assert outcome.next_cursor is not None

    def test_the_backfill_does_nothing_while_the_flag_is_off(self, harness, set_flag):
        set_flag("off")
        outcome = harness.index_service(ORG_A).sync_organisation()
        assert outcome.results == []
        assert outcome.next_cursor is None
        assert harness.records() == []


# ---------------------------------------------------------------------------
# 7. The answer context
# ---------------------------------------------------------------------------

def _context_text(items) -> str:
    return EvidenceContextBuilder().build_context(list(items), max_items=20).context_text


def _query_service(harness, organisation_id, *, resolver, provider=None):
    """A query service whose only evidence source is the persisted index."""
    structured = SimpleNamespace(
        retrieve_evidence=lambda **kwargs: [],
        build_semantic_corpus=lambda current_time: [],
    )
    hybrid = HybridEvidenceRetrievalService(
        structured_service=structured,
        semantic_service=harness.retrieval_service(organisation_id),
        semantic_corpus_provider=lambda current_time: [],
        current_revision_lookup=harness.current_revision(organisation_id),
        organisation_id=organisation_id,
        reviewed_fact_resolver=resolver,
    )
    resolver_stub = SimpleNamespace(
        resolve=lambda question: SimpleNamespace(
            status="unresolved", entity_id=None, extracted_name="", candidate_names=[]
        ),
        resolve_by_id=lambda entity_id: SimpleNamespace(
            status="unresolved", entity_id=None, extracted_name="", candidate_names=[]
        ),
    )
    return NaturalLanguageQueryService(
        intent_svc=QueryIntentService(),
        entity_resolver=resolver_stub,
        retrieval_svc=structured,
        context_builder=EvidenceContextBuilder(),
        provider=provider or FakeNaturalLanguageAnswerProvider(),
        hybrid_retrieval_svc=hybrid,
    )


class TestAnswerContext:
    def test_a_reviewed_fact_reaches_the_answer_context(self, harness, set_flag):
        set_flag("indexed")
        harness.index_service(ORG_A).sync_meeting(MEETING)
        service = _query_service(
            harness, ORG_A, resolver=harness.resolver(ORG_A)
        )
        answer = service.query(
            NaturalLanguageQuery(
                query_id="q1",
                question="what are the biggest risks across the organisation",
                current_time=NOW,
            )
        )
        assert answer.intent == QueryIntent.ORGANISATION_RISKS
        assert answer.evidence
        assert all(
            item.evidence_type == EvidenceType.REVIEWED_FACT for item in answer.evidence
        )
        assert not answer.insufficient_evidence

    def test_the_context_labels_effective_value_review_status_and_grounding(
        self, harness, set_flag
    ):
        set_flag("indexed")
        items = harness.adapter(ORG_A).build_evidence_items(MEETING)
        by_type = _items_by_type(items)

        text = _context_text([by_type["issue"]])
        assert "Type: REVIEWED_FACT" in text
        assert "Effective Value: Payment gateway is blocked." in text
        assert "Review: proposed - a machine suggestion, not yet human-reviewed" in text
        assert "Grounding: excerpt located in the transcript" in text
        assert f'Transcript Excerpt: "{GROUNDING_EXCERPT}"' in text

    def test_an_ungrounded_fact_is_excluded_from_intelligence_after_a_human_decision(
        self, harness, set_flag
    ):
        set_flag("indexed")
        fact_id = _fact_ids(harness)["risk"]
        harness.review_service(ORG_A).confirm(fact_id, "reviewer-1")

        items = _items_by_type(harness.adapter(ORG_A).build_evidence_items(MEETING))

        # The decision is real, but it cannot make the excerpt grounded:
        # the confirmed risk is not an eligible evidence item.
        assert "risk" not in items
        state = harness.reviews.get_state(fact_id)
        assert state.status == ReviewStatus.CONFIRMED
        assert state.grounded is False
        indexer = harness.index_service(ORG_A)
        result = indexer.sync_meeting(MEETING)
        assert result.indexed == 3
        risk_evidence_id = _make_evidence_id(
            EvidenceType.REVIEWED_FACT, None, MEETING, fact_id
        )
        assert risk_evidence_id not in {r.evidence_id for r in harness.records(ORG_A)}

    def test_the_context_renderer_still_labels_an_ungrounded_item_honestly(
        self, harness
    ):
        """Display-layer contract: if an ungrounded item ever reaches a
        context (e.g. a consumer outside the retrieval gate), the renderer
        refuses to gloss over it — specified here via the item shape the
        adapter used to emit before the gate.
        """
        base = _pre_gate_risk_item(harness)
        item = base.model_copy(
            update={
                "metadata": {
                    **base.metadata,
                    "provenance": PROVENANCE_REVIEWED_FACT,
                    "review_status": "confirmed",
                    "reviewer_user_id": "reviewer-1",
                }
            }
        )

        text = _context_text([item])
        assert "Review: confirmed by a human reviewer" in text
        assert "Grounding: excerpt NOT located in the transcript (unverified)" in text

    def test_a_legacy_record_is_excluded_from_intelligence_and_stays_in_the_store(
        self, harness, set_flag
    ):
        set_flag("indexed")
        # A legacy record: a review row that predates the review workflow,
        # carrying no human decision.
        from app.models.review import ReviewAction, ReviewRevision, ReviewState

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
        harness.reviews.apply_review(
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
                revision_version=1,
                created_at=NOW,
                updated_at=NOW,
            ),
            ReviewRevision(
                revision_id="r-legacy",
                fact_id=legacy_id,
                meeting_id=MEETING,
                organisation_id=ORG_A,
                fact_type="issue",
                sequence=1,
                action=ReviewAction.PROPOSED,
                resulting_status=ReviewStatus.PROPOSED,
                reviewer_user_id=None,
                reviewed_at=NOW,
                created_at=NOW,
            ),
            expected_version=0,
        )

        emitted = {
            item.metadata["fact_type"]
            for item in harness.adapter(ORG_A).build_evidence_items(MEETING)
        }
        # The legacy row replaces the machine's derived proposal for the
        # issue fact, and its grounding verdict is unknown: one gate, no
        # exceptions.
        assert emitted == {"task", "decision"}
        state = harness.reviews.get_state(legacy_id)
        assert state is not None
        assert state.legacy is True

    def test_the_context_renderer_labels_a_legacy_item_as_unreviewed(self, harness):
        """Display-layer contract: a legacy item is never presented as a
        machine proposal made now, and never as a human decision.
        """
        base = _pre_gate_risk_item(harness)
        item = base.model_copy(
            update={
                "metadata": {
                    **base.metadata,
                    "legacy": True,
                    "match_type": "legacy",
                    "match_score": None,
                    "reviewer_user_id": None,
                    "reviewed_at": None,
                }
            }
        )

        text = _context_text([item])
        assert "Review: legacy record (predates the review workflow) - " in text
        assert "no human decision" in text

    def test_re_extraction_removes_the_records_of_facts_that_no_longer_exist(
        self, harness, set_flag
    ):
        set_flag("indexed")
        indexer = harness.index_service(ORG_A)
        indexer.sync_meeting(MEETING)
        old_ids = {r.evidence_id for r in harness.records(ORG_A)}
        assert len(old_ids) == 3

        # The meeting is re-extracted with different content: every fact
        # gets a new identity, so the old records are obsolete.
        changed = _extraction(ORG_A, MEETING)
        changed.issues = [
            Issue(
                description="The payment gateway was unblocked.",
                evidence=changed.issues[0].evidence,
            )
        ]
        changed.tasks = []
        changed.decisions = []
        changed.risks = []
        harness.extractions.save(changed)

        result = indexer.sync_meeting(MEETING)
        new_ids = {r.evidence_id for r in harness.records(ORG_A)}

        assert result.indexed == 1
        assert result.removed == 3
        assert not (old_ids & new_ids)
        assert len(new_ids) == 1

    def test_the_effective_value_and_the_original_machine_value_stay_distinct(
        self, harness, set_flag
    ):
        set_flag("indexed")
        fact_id = _fact_ids(harness)["task"]
        harness.review_service(ORG_A).edit(
            fact_id,
            "reviewer-1",
            {"description": "Chase the vendor for credentials.", "owner": "Nadia"},
        )
        item = _items_by_type(harness.adapter(ORG_A).build_evidence_items(MEETING))["task"]
        text = _context_text([item])

        assert "Effective Value: Chase the vendor for credentials." in text
        assert "Original Extracted Value: Chase the vendor." in text
        # The transcript excerpt is never rewritten by a human correction.
        assert f'Transcript Excerpt: "{GROUNDING_EXCERPT}"' in text
        assert item.metadata["effective_values"]["owner"] == "Nadia"
        assert item.metadata["original_values"]["owner"] == "Ravi"

    def test_the_citation_allowlist_is_not_widened_for_reviewed_facts(self, harness):
        fact_id = "abcdef012345"
        allowed = ["0123456789ab"]

        result = validate_answer_integrity(
            ProviderAnswer(
                answer_text=f"Answer citing [{fact_id}] and [{allowed[0]}].",
                cited_evidence_ids=[fact_id, allowed[0]],
                insufficient_evidence=False,
            ),
            allowed,
        )
        # The foreign identifier is removed; only the supplied one survives.
        assert result.cited_evidence_ids == allowed
        assert result.invalid_citation_count == 1
        assert fact_id not in result.answer_text

        withheld = validate_answer_integrity(
            ProviderAnswer(
                answer_text=f"Answer citing [{fact_id}].",
                cited_evidence_ids=[fact_id],
                insufficient_evidence=False,
            ),
            allowed,
        )
        assert withheld.insufficient_evidence is True
        assert withheld.cited_evidence_ids == []

    def test_a_reviewed_fact_never_displaces_observation_evidence(self, harness, set_flag):
        set_flag("indexed")
        observation = EvidenceItem(
            evidence_id=_make_evidence_id(EvidenceType.OBSERVATION, "e-1", MEETING, "o1"),
            evidence_type=EvidenceType.OBSERVATION,
            entity_id="e-1",
            meeting_id=MEETING,
            summary="Gateway mentioned in the meeting.",
            timestamp=MEETING_DATE,
            severity_weight=0,
            type_priority=1,
        )
        fact = harness.adapter(ORG_A).build_evidence_items(MEETING)[0]
        assert fact.type_priority == 99
        context = EvidenceContextBuilder().build_context(
            [fact, observation], max_items=20
        )
        assert [item.evidence_type for item in context.evidence_items] == [
            EvidenceType.OBSERVATION,
            EvidenceType.REVIEWED_FACT,
        ]


# ---------------------------------------------------------------------------
# 8. The reconciliation endpoint (API level)
# ---------------------------------------------------------------------------

class TestSyncEndpoint:
    def test_the_sync_endpoint_reports_that_it_is_disabled(self, client, organisation, set_flag):
        set_flag("off")
        response = client.post(
            "/api/v1/reviews/sync",
            json={},
            headers=organisation["headers"],
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["enabled"] is False
        assert body["meetings"] == 0
        assert body["indexed"] == 0

    def test_the_sync_endpoint_reconciles_the_organisation(self, client, organisation, set_flag):
        set_flag("indexed")
        response = client.post(
            "/api/v1/reviews/sync",
            json={},
            headers=organisation["headers"],
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["enabled"] is True
        assert body["meetings"] == 1
        assert body["indexed"] == 3
        assert body["failed"] == 0
        assert body["details"][0]["meeting_id"] == organisation["meeting_id"]


# ---------------------------------------------------------------------------
# 9. Stage 53B audit follow-up (correction findings 1-5)
# ---------------------------------------------------------------------------


def _unit(values: list[float]) -> list[float]:
    norm = sum(v * v for v in values) ** 0.5
    return [v / norm for v in values]


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


class _KeywordEmbeddingProvider:
    """A provider with an explicit mapping from text to unit vector.

    Every text that is ever embedded (the query and each candidate's
    representation) must be in the mapping: an unexpected embedding call
    fails the test instead of silently ranking something arbitrary.
    """

    def __init__(self, vectors: dict[str, list[float]]) -> None:
        self.vectors = dict(vectors)
        self.calls: list[str] = []

    def embed_text(self, text: str) -> list[float]:
        if text not in self.vectors:
            raise AssertionError(
                f"unexpected embedding call ({len(text)} chars of text)"
            )
        self.calls.append(text)
        return list(self.vectors[text])


class TestEffectiveStructuredValues:
    """Finding 2: owner/deadline/severity corrections must be visible."""

    def test_the_representation_carries_effective_structured_fields(
        self, harness, set_flag
    ):
        set_flag("indexed")
        _ground_the_risk(harness)
        items = _items_by_type(harness.adapter(ORG_A).build_evidence_items(MEETING))

        task = SemanticEvidenceRetrievalService._make_evidence_representation(
            items["task"]
        )
        assert "owner=Ravi | deadline=Friday" in task
        risk = SemanticEvidenceRetrievalService._make_evidence_representation(
            items["risk"]
        )
        assert "severity=(none)" in risk
        issue = SemanticEvidenceRetrievalService._make_evidence_representation(
            items["issue"]
        )
        assert "owner=" not in issue
        assert "deadline=" not in issue
        assert "severity=" not in issue

    def test_observation_representations_carry_never_structured_fields(
        self, harness, set_flag
    ):
        set_flag("indexed")
        observation = EvidenceItem(
            evidence_id=_make_evidence_id(EvidenceType.OBSERVATION, "e-1", MEETING, "o1"),
            evidence_type=EvidenceType.OBSERVATION,
            entity_id="e-1",
            meeting_id=MEETING,
            summary="Gateway mentioned in the meeting.",
            timestamp=MEETING_DATE,
            severity_weight=0,
            type_priority=1,
        )
        representation = SemanticEvidenceRetrievalService._make_evidence_representation(
            observation
        )
        assert "owner=" not in representation
        assert "deadline=" not in representation
        assert "severity=" not in representation
        assert "review_status=" not in representation

    def test_an_owner_only_edit_changes_the_fingerprint_and_reembeds_exactly_that_record(
        self, harness, set_flag
    ):
        set_flag("indexed")
        indexer = harness.index_service(ORG_A)
        first = indexer.sync_meeting(MEETING)
        assert first.indexed == 3
        before = {r.evidence_id: r for r in harness.records(ORG_A)}
        embeddings_after_first_indexing = len(harness.embedding.calls)

        ids = _fact_ids(harness)
        harness.review_service(ORG_A).edit(ids["task"], "reviewer-1", {"owner": "Nadia"})
        second = indexer.sync_meeting(MEETING)

        after = {r.evidence_id: r for r in harness.records(ORG_A)}
        task_id = _make_evidence_id(EvidenceType.REVIEWED_FACT, None, MEETING, ids["task"])
        assert second.updated == second.indexed == 1
        assert second.unchanged == 2
        assert after[task_id].representation_hash != before[task_id].representation_hash
        # Exactly one re-embed: the owned record only.
        assert len(harness.embedding.calls) == embeddings_after_first_indexing + 1
        for evidence_id in after:
            if evidence_id != task_id:
                assert after[evidence_id].representation_hash == before[evidence_id].representation_hash

    def test_corrected_structured_values_reach_the_stored_representation(
        self, harness, set_flag
    ):
        set_flag("indexed")
        _ground_the_risk(harness)
        indexer = harness.index_service(ORG_A)
        indexer.sync_meeting(MEETING)
        ids = _fact_ids(harness)
        service = harness.review_service(ORG_A)
        service.edit(ids["task"], "reviewer-1", {"owner": "Priya", "deadline": "Monday"})
        service.edit(ids["risk"], "reviewer-1", {"severity": "high"})
        indexer.sync_meeting(MEETING)

        item = _items_by_type(
            harness.adapter(ORG_A).build_evidence_items(MEETING)
        )["task"]
        task_representation = SemanticEvidenceRetrievalService._make_evidence_representation(item)
        assert "owner=Priya" in task_representation
        assert "deadline=Monday" in task_representation
        # A corrected assertion value is data, never quoted transcript text.
        assert '"Priya"' not in task_representation
        assert '"Monday"' not in task_representation

        task_record = next(
            record
            for record in harness.records(ORG_A)
            if record.evidence_id
            == _make_evidence_id(EvidenceType.REVIEWED_FACT, None, MEETING, ids["task"])
        )
        # The stored fingerprint is exactly the hash of this representation -
        # retrieval therefore serves the corrected values, not a stale
        # embedding.
        assert (
            SemanticIndexingService._compute_representation_hash(task_representation)
            == task_record.representation_hash
        )

        risk = _items_by_type(
            harness.adapter(ORG_A).build_evidence_items(MEETING)
        )["risk"]
        risk_representation = SemanticEvidenceRetrievalService._make_evidence_representation(risk)
        assert "severity=high" in risk_representation

    def test_the_answer_context_shows_effective_and_original_structured_fields(
        self, harness, set_flag
    ):
        set_flag("indexed")
        indexer = harness.index_service(ORG_A)
        indexer.sync_meeting(MEETING)
        ids = _fact_ids(harness)
        harness.review_service(ORG_A).edit(
            ids["task"], "reviewer-1", {"owner": "Priya"}
        )
        indexer.sync_meeting(MEETING)

        item = _items_by_type(
            harness.adapter(ORG_A).build_evidence_items(MEETING)
        )["task"]
        text = _context_text([item])
        assert "Owner: Priya" in text
        assert "Original Extracted Owner: Ravi" in text
        # Friday was never changed: no line invents an "original" for it.
        assert "Deadline: Friday" in text
        assert "Original Extracted Deadline" not in text

    def test_retrieval_serves_the_corrected_structured_values(self, harness, set_flag):
        set_flag("indexed")
        indexer = harness.index_service(ORG_A)
        indexer.sync_meeting(MEETING)
        ids = _fact_ids(harness)
        harness.review_service(ORG_A).edit(ids["task"], "reviewer-1", {"owner": "Priya"})
        indexer.sync_meeting(MEETING)

        resolver = harness.resolver(ORG_A)
        matches = harness.retrieval_service(ORG_A).search_persisted(
            query="vendor chase",
            source_lookup={}.get,
            record_resolver=resolver.resolve,
            organisation_id=ORG_A,
            current_revision_lookup=harness.current_revision(ORG_A),
        )
        task_matches = [
            match
            for match in matches
            if match.evidence.metadata.get("fact_type") == "task"
        ]
        assert task_matches, "the edited task should still be reachable"
        item = task_matches[0].evidence
        assert item.metadata["effective_values"]["owner"] == "Priya"
        representation = SemanticEvidenceRetrievalService._make_evidence_representation(item)
        assert "owner=Priya" in representation

    def test_the_full_query_path_carries_the_correction_into_the_context(
        self, harness, set_flag
    ):
        set_flag("indexed")
        _ground_the_risk(harness)
        indexer = harness.index_service(ORG_A)
        indexer.sync_meeting(MEETING)
        ids = _fact_ids(harness)
        harness.review_service(ORG_A).edit(ids["risk"], "reviewer-1", {"severity": "high"})
        indexer.sync_meeting(MEETING)

        service = _query_service(harness, ORG_A, resolver=harness.resolver(ORG_A))
        answer = service.query(
            NaturalLanguageQuery(
                query_id="q-owner",
                question="what are the biggest risks across the organisation",
                current_time=NOW,
            )
        )
        assert answer.evidence
        context = EvidenceContextBuilder().build_context(answer.evidence, max_items=20)
        text = context.context_text
        risk = [item for item in answer.evidence if item.metadata.get("fact_type") == "risk"]
        assert risk, "the corrected risk should reach the answer"
        assert "Severity: high" in text


class TestCandidateSelectionThroughRetrieval:
    """Finding 5: observations are reserved before reviewed-fact candidates."""

    def _corpus(self, harness):
        """One observation plus six reviewed-fact records via the real services."""
        observation = EvidenceItem(
            evidence_id=_make_evidence_id(EvidenceType.OBSERVATION, "e-1", MEETING, "o1"),
            evidence_type=EvidenceType.OBSERVATION,
            entity_id="e-1",
            meeting_id=MEETING,
            summary="Gateway mentioned in the meeting.",
            timestamp=MEETING_DATE,
            severity_weight=0,
            type_priority=1,
        )
        base = _items_by_type(harness.adapter(ORG_A).build_evidence_items(MEETING))["issue"]
        reviewed = []
        for number in range(6):
            summary = f"{base.summary} follow-up {number}"
            metadata = {**base.metadata}
            metadata["effective_values"] = {
                **metadata.get("effective_values", {}),
                "description": summary,
            }
            reviewed.append(
                base.model_copy(
                    update={
                        "evidence_id": _make_evidence_id(
                            EvidenceType.REVIEWED_FACT, None, MEETING, f"v{number}"
                        ),
                        "summary": summary,
                        "metadata": metadata,
                        "timestamp": MEETING_DATE,
                    }
                )
            )
        return observation, reviewed

    def _ranked_setup(self, harness, observation, reviewed):
        """Index the corpus under a similarity order that challenges the rule.

        Every reviewed fact - down to the weakest one (0.74 similarity) -
        outranks the observation (0.30), so plain similarity truncation at
        top-3 would drop the observation entirely.
        """
        query = "gateway"
        representations = [
            SemanticEvidenceRetrievalService._make_evidence_representation(item)
            for item in [observation, *reviewed]
        ]
        vectors = {query: [1.0, 0.0, 0.0, 0.0]}
        for rep, similarity in zip(
            representations[1:], (0.98, 0.94, 0.90, 0.86, 0.83, 0.74), strict=True
        ):
            vectors[rep] = _unit([similarity, 1 - similarity, 0.0, 0.0])
        # The observation is the *least* similar candidate of the corpus.
        vectors[representations[0]] = _unit([0.30, 0.95, 0.0, 0.0])

        reviewed_sims = [
            _cosine(vectors["gateway"], vectors[rep]) for rep in representations[1:]
        ]
        observation_sim = _cosine(vectors["gateway"], vectors[representations[0]])
        assert min(reviewed_sims) > observation_sim

        provider = _KeywordEmbeddingProvider(vectors)
        repository = harness.scoped(ORG_A)["semantic"]
        indexing = SemanticIndexingService(
            embedding_provider=provider,
            repository=repository,
            embedding_model_name=MODEL,
            representation_version=VERSION,
            current_revision_lookup=harness.current_revision(ORG_A),
        )
        for item in [observation, *reviewed]:
            indexing.index_evidence(item, source_revision=1)
        retriever = SemanticEvidenceRetrievalService(
            embedding_provider=provider,
            min_similarity=0.0,
            repository=repository,
            embedding_model_name=MODEL,
            representation_version=VERSION,
        )
        return retriever

    @staticmethod
    def _variant_resolver(reviewed):
        """Resolve each variant record to exactly the item that was indexed.

        This test cares about candidate *order*, not eligibility:
        eligibility is the subject of the resolver tests.  Each variant
        item is the item currently indexed for its id, so this return
        behaves like the real resolver's "still current" path, decided
        independently above.
        """
        by_id = {item.evidence_id: item for item in reviewed}
        return lambda record: by_id.get(getattr(record, "evidence_id", None))

    def test_an_observation_is_reserved_before_reviewed_fact_candidates(
        self, harness, set_flag
    ):
        set_flag("indexed")
        observation, reviewed = self._corpus(harness)
        retriever = self._ranked_setup(harness, observation, reviewed)

        matches = retriever.search_persisted(
            query="gateway",
            source_lookup=lambda evidence_id: (
                observation if evidence_id == observation.evidence_id else None
            ),
            top_k=3,
            record_resolver=self._variant_resolver(reviewed),
            organisation_id=ORG_A,
            current_revision_lookup=harness.current_revision(ORG_A),
        )

        ids = [match.evidence.evidence_id for match in matches]
        assert len(ids) == 3
        assert observation.evidence_id in ids
        kept_reviewed = [evidence_id for evidence_id in ids if evidence_id != observation.evidence_id]
        assert len(kept_reviewed) == 2
        # The two kept reviewed facts are the highest-ranked ones.
        assert reviewed[0].evidence_id in kept_reviewed
        assert reviewed[1].evidence_id in kept_reviewed

    def test_hybrid_retrieval_carries_the_same_guarantee(self, harness, set_flag):
        set_flag("indexed")
        observation, reviewed = self._corpus(harness)
        retriever = self._ranked_setup(harness, observation, reviewed)

        hybrid = HybridEvidenceRetrievalService(
            structured_service=SimpleNamespace(
                retrieve_evidence=lambda **kwargs: [],
                build_semantic_corpus=lambda current_time: [],
            ),
            semantic_service=retriever,
            # The hybrid looks observation sources up through the corpus;
            # the reviewed facts reach it through the resolver.
            semantic_corpus_provider=lambda current_time: [observation],
            current_revision_lookup=harness.current_revision(ORG_A),
            organisation_id=ORG_A,
            reviewed_fact_resolver=self._variant_resolver(reviewed),
        )
        items = hybrid.retrieve_evidence(
            intent=QueryIntent.ORGANISATION_RISKS,
            entity_id=None,
            entity_resolution=None,
            query_text="gateway",
            current_time=NOW,
            max_items=3,
        )

        ids = [item.evidence_id for item in items]
        assert len(ids) == 3
        assert observation.evidence_id in ids
        # The context ranks the observation before the reviewed facts.
        context = EvidenceContextBuilder().build_context(items, max_items=20)
        assert context.evidence_items[0].evidence_type == EvidenceType.OBSERVATION


def _index_items(harness, organisation_id, items, *, model):
    indexing = SemanticIndexingService(
        embedding_provider=harness.embedding,
        repository=harness.scoped(organisation_id)["semantic"],
        embedding_model_name=model,
        representation_version=VERSION,
        current_revision_lookup=harness.current_revision(organisation_id),
    )
    for item in items:
        indexing.index_evidence(item, source_revision=1)


class TestCrossModelCleanup:
    """Finding 4: reconciliation cleans up under inactive model keys too."""

    def test_duplicates_under_a_replaced_model_key_are_removed(self, harness, set_flag):
        set_flag("indexed")
        items = harness.adapter(ORG_A).build_evidence_items(MEETING)
        _index_items(harness, ORG_A, items, model="fake-v1")
        assert len(harness.records(ORG_A)) == 3

        outcome = harness.index_service(ORG_A).sync_meeting(MEETING)

        assert outcome.inserted == outcome.indexed == 3
        assert outcome.removed == 3
        active = {r for r in harness.records(ORG_A) if r.embedding_model == MODEL}
        abandoned = [r for r in harness.records(ORG_A) if r.embedding_model == "fake-v1"]
        assert len(active) == 3
        assert abandoned == []

    def test_removed_facts_are_removed_under_every_model_key(self, harness, set_flag):
        set_flag("indexed")
        items = harness.adapter(ORG_A).build_evidence_items(MEETING)
        _index_items(harness, ORG_A, items, model="fake-v1")
        ids = _fact_ids(harness)
        harness.review_service(ORG_A).reject(ids["issue"], "reviewer-1")

        outcome = harness.index_service(ORG_A).sync_meeting(MEETING)

        issue_id = _make_evidence_id(EvidenceType.REVIEWED_FACT, None, MEETING, ids["issue"])
        all_ids = {record.evidence_id for record in harness.records()}
        assert issue_id not in all_ids
        assert outcome.removed >= 1
        active_kept = {
            record.evidence_id
            for record in harness.records(ORG_A)
            if record.embedding_model == MODEL
        }
        assert len(active_kept) == 2

    def test_an_observation_record_is_never_removed_by_a_reconciliation(
        self, harness, set_flag
    ):
        set_flag("indexed")
        observation = EvidenceItem(
            evidence_id=_make_evidence_id(EvidenceType.OBSERVATION, "e-1", MEETING, "o1"),
            evidence_type=EvidenceType.OBSERVATION,
            entity_id="e-1",
            meeting_id=MEETING,
            summary="Gateway mentioned in the meeting.",
            timestamp=MEETING_DATE,
            severity_weight=0,
            type_priority=1,
        )
        _index_items(harness, ORG_A, [observation], model="fake-v1")

        harness.index_service(ORG_A).sync_meeting(MEETING)

        remaining = [
            record
            for record in harness.records(ORG_A)
            if record.evidence_id == observation.evidence_id
        ]
        assert len(remaining) == 1
        assert remaining[0].embedding_model == "fake-v1"

    def test_records_of_another_tenant_survive_the_reconciliation(
        self, harness, set_flag
    ):
        set_flag("indexed")
        _seed(harness, ORG_B, "m-foreign")
        other_items = harness.adapter(ORG_B).build_evidence_items("m-foreign")
        _index_items(harness, ORG_B, other_items, model="fake-v1")

        indexer = harness.index_service(ORG_A)
        indexer.sync_meeting(MEETING)

        other_keys = {
            (record.organisation_id, record.embedding_model)
            for record in harness.records()
        }
        assert (ORG_B, "fake-v1") in other_keys
        assert (ORG_B, MODEL) not in other_keys


class TestOrganisationBackfillPagination:
    """Finding 3: an organisation-wide pass is progressive and complete."""

    def test_successive_pages_cover_every_meeting_exactly_once(self, harness, set_flag):
        set_flag("indexed")
        _seed(harness, ORG_A, "m-tie-a")
        _seed(harness, ORG_A, "m-tie-b")
        for suffix, day in (("-d1", 19), ("-d2", 18), ("-d3", 15), ("-d4", 1)):
            meeting = _meeting(ORG_A, f"m{suffix}").model_copy(
                update={"meeting_date": MEETING_DATE.replace(day=day)}
            )
            harness.meetings.save(meeting)
        # Newest date first; within a date, meeting id ascending.  The tie
        # pair shares the newest date, so the keyset must resume with the
        # meeting id, not just the date.
        expected_order = [
            MEETING,
            "m-tie-a",
            "m-tie-b",
            "m-d1",
            "m-d2",
            "m-d3",
            "m-d4",
        ]
        extraction_before = harness.extractions.get_by_meeting_id(MEETING).model_dump()

        indexer = harness.index_service(ORG_A)
        visited = []
        cursor = None
        for _ in range(10):  # page loop bound: every page below must fit
            outcome = indexer.sync_organisation(limit=3, cursor=cursor)
            page_ids = [result.meeting_id for result in outcome.results]
            assert len(page_ids) <= 3
            visited.extend(page_ids)
            cursor = outcome.next_cursor
            if not cursor:
                break
        else:  # pragma: no cover - the corpus needs 3 pages
            pytest.fail("the reconciliation pass did not exhaust its corpus")

        assert visited == expected_order
        assert len(visited) == len(set(visited))
        # Reading the corpus never re-extracted anything and scheduled nothing.
        assert harness.extractions.get_by_meeting_id(MEETING).model_dump() == extraction_before
        assert set(harness.jobs.counts().values()) == {0}

    def test_a_malformed_cursor_is_refused(self, harness, set_flag):
        set_flag("indexed")
        with pytest.raises(ValueError):
            harness.index_service(ORG_A).sync_organisation(cursor="bogus")

    def test_the_sync_endpoint_pages_progressively(self, client, organisation, set_flag):
        set_flag("indexed")
        from app.api.meetings import _extraction_repository, _meeting_repository

        organisation_id = organisation["organisation_id"]
        for number in range(2):
            meeting_id = f"{organisation['meeting_id']}-extra-{number}"
            _extraction_repository.save(_extraction(organisation_id, meeting_id))
            _meeting_repository.save(_meeting(organisation_id, meeting_id))

        visited = []
        cursor = None
        for _ in range(10):
            body: dict = {"limit": 1}
            if cursor:
                body["cursor"] = cursor
            response = client.post(
                "/api/v1/reviews/sync", json=body, headers=organisation["headers"]
            )
            assert response.status_code == 200, response.text
            body_out = response.json()
            visited.extend(
                detail["meeting_id"] for detail in body_out["details"]
            )
            cursor = body_out["next_cursor"]
            if not cursor:
                break

        assert len(visited) == 3
        assert len(set(visited)) == 3
        expected = {organisation["meeting_id"]} | {
            f"{organisation['meeting_id']}-extra-{number}" for number in range(2)
        }
        assert set(visited) == expected

    def test_a_malformed_cursor_is_refused_by_the_endpoint(
        self, client, organisation, set_flag
    ):
        set_flag("indexed")
        response = client.post(
            "/api/v1/reviews/sync",
            json={"cursor": "bogus"},
            headers=organisation["headers"],
        )
        assert response.status_code == 400, response.text

    def test_the_sync_endpoint_reports_accurate_pass_counts(
        self, client, organisation, set_flag
    ):
        set_flag("indexed")
        first = client.post(
            "/api/v1/reviews/sync", json={}, headers=organisation["headers"]
        )
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["inserted"] == 3
        assert body["updated"] == 0
        assert body["unchanged"] == 0
        assert body["indexed"] == 3
        assert body["removed"] == 0
        assert body["failed"] == 0

        second = client.post(
            "/api/v1/reviews/sync", json={}, headers=organisation["headers"]
        )
        assert second.status_code == 200, second.text
        body = second.json()
        assert body["unchanged"] == 3
        assert body["inserted"] == 0
        assert body["updated"] == 0
        assert body["indexed"] == 0
        assert body["details"][0]["unchanged"] == 3
        assert body["details"][0]["indexed"] == 0
