"""Regression tests for persistence and derived-intelligence audit fixes."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from app.models.dependency import ExplicitDependency, RelationshipType
from app.models.entity import CanonicalEntity, EntityMention, EntityType
from app.models.extraction import ExtractionResult
from app.models.meeting import Meeting
from app.models.natural_language import QueryIntent
from app.models.semantic_index import SemanticIndexRecord
from app.models.timeline import TimelineEvent, TimelineEventType, UnifiedEntityTimeline
from app.persistence.sqlite_store import SQLiteSourceStore
from app.repositories.background_job_repository import (
    BackgroundJobStatus,
    InMemoryBackgroundJobRepository,
)
from app.repositories.dependency_repository import InMemoryDependencyRepository
from app.repositories.entity_repository import InMemoryEntityRepository
from app.repositories.meeting_repository import InMemoryMeetingRepository
from app.repositories.mention_repository import InMemoryMentionRepository
from app.repositories.scoped_repositories import TenantScopeMismatchError
from app.repositories.semantic_index_repository import InMemorySemanticIndexRepository
from app.repositories.sqlite_source_repositories import (
    SQLiteExtractionRepository,
    SQLiteMeetingRepository,
    SQLiteMentionRepository,
)
from app.services.evidence_retrieval_service import EvidenceRetrievalService
from app.services.processing_consistency_service import get_consistency_status
from app.temporal.state_interpreter import KeywordStateInterpreter
from app.temporal.transition_policy import DefaultTransitionPolicy
from app.services.portfolio_intelligence_service import PortfolioIntelligenceService
from app.services.entity_relationship_service import EntityRelationshipService

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


class _NullSvc:
    def __getattr__(self, _name):
        def _empty(*_a, **_k):
            return []
        return _empty


def _retrieval(timeline_svc=None):
    return EvidenceRetrievalService(
        entity_repo=InMemoryEntityRepository(),
        meeting_repo=InMemoryMeetingRepository(),
        timeline_svc=timeline_svc or _NullSvc(),
        memory_svc=_NullSvc(),
        insight_svc=_NullSvc(),
        attention_svc=_NullSvc(),
        action_svc=_NullSvc(),
        dependency_graph_svc=_NullSvc(),
        impact_svc=_NullSvc(),
        org_change_svc=_NullSvc(),
        portfolio_svc=_NullSvc(),
        relationship_svc=_NullSvc(),
    )


class TestTimelineEvidence:
    def test_state_change_and_observation_excerpts_become_evidence(self):
        events = [
            TimelineEvent(
                event_id="ev-obs", entity_id="e1",
                event_type=TimelineEventType.OBSERVATION, occurred_at=NOW,
                related_meeting_id="m1", title="Entity observed",
                description="Observation in meeting: gateway is blocked.",
                event_metadata={"source_text": "gateway is blocked.", "is_valid_transition": True},
            ),
            TimelineEvent(
                event_id="ev-change", entity_id="e1",
                event_type=TimelineEventType.STATE_CHANGE, occurred_at=NOW,
                related_meeting_id="m1", title="State changed to BLOCKED",
                description="Observation in meeting: gateway is blocked.",
                event_metadata={"from_state": "UNKNOWN", "to_state": "BLOCKED"},
            ),
        ]
        timeline = UnifiedEntityTimeline(
            entity_id="e1", first_observed_at=NOW, last_observed_at=NOW, events=events,
        )
        retrieval = _retrieval(SimpleNamespace(get_unified_timeline=lambda *_a, **_k: timeline))
        items = retrieval._fetch_timeline_evidence(QueryIntent.ENTITY_STATUS, "e1", NOW, True)
        assert len(items) == 2
        state_item = [i for i in items if i.evidence_type.value == "STATE_TRANSITION"][0]
        obs_item = [i for i in items if i.evidence_type.value == "OBSERVATION"][0]
        assert state_item.evidence_type.value == "STATE_TRANSITION"
        assert "State changed from UNKNOWN to BLOCKED" in state_item.summary
        assert state_item.source_text == "Observation in meeting: gateway is blocked."
        assert obs_item.source_text == "gateway is blocked."


class TestConsistencyStatus:
    def test_stale_dependencies_and_meetingless_semantic_records(self):
        meeting_repo = InMemoryMeetingRepository()
        meeting_repo.save(Meeting(
            meeting_id="m1", title="M1", transcript="Alice: gateway is blocked.",
            meeting_date=NOW, ingested_at=NOW, participants=["Alice"], organisation_id="org-1", source_revision=2,
        ))
        mention_repo = InMemoryMentionRepository()
        mention_repo.create(EntityMention(
            mention_id="men-1", entity_id="e1", entity_type=EntityType.ISSUE,
            text="gateway", meeting_id="m1", source_text="gateway is blocked.",
            organisation_id="org-1", source_revision=1, created_at=NOW,
        ))
        dep_repo = InMemoryDependencyRepository()
        dep_repo.save(ExplicitDependency(
            dependency_id="dep-1", source_entity_id="e1", target_entity_id="e2",
            relationship_type=RelationshipType.DEPENDS_ON, meeting_id="m1",
            organisation_id="org-1", source_revision=1, source_text="e1 depends on e2",
            mention_id="men-1",
        ))
        semantic_repo = InMemorySemanticIndexRepository()
        # A meeting-less corpus record must not poison m1's revision.
        semantic_repo.upsert(SemanticIndexRecord(
            evidence_id="org-wide", organisation_id="org-1",
            embedding_model="fake", representation_version="1.0",
            embedding=[0.1, 0.2], embedding_dimension=2, representation_hash="h",
            indexed_at=NOW, source_revision=99, meeting_id=None,
        ))
        semantic_repo.upsert(SemanticIndexRecord(
            evidence_id="m1-ev", organisation_id="org-1",
            embedding_model="fake", representation_version="1.0",
            embedding=[0.1, 0.2], embedding_dimension=2, representation_hash="h",
            indexed_at=NOW, source_revision=2, meeting_id="m1",
        ))
        status = get_consistency_status(
            "m1", meeting_repository=meeting_repo, mention_repository=mention_repo,
            dependency_repository=dep_repo, semantic_repository=semantic_repo,
        )
        assert status["semantic_revision"] == 2
        assert status["stale_mentions"] == 1
        assert status["stale_dependencies"] == 1


class TestSQLiteTenantGuard:
    def test_derived_write_cannot_steal_another_tenants_meeting(self, tmp_path):
        store = SQLiteSourceStore(tmp_path / "guard.db")
        try:
            meeting_repo = SQLiteMeetingRepository(store)
            meeting_repo.save(Meeting(
                meeting_id="m-org-a", title="A", transcript="A says hi.",
                meeting_date=NOW, ingested_at=NOW, participants=["A"], organisation_id="org-a", source_revision=1,
            ))
            extraction = ExtractionResult(meeting_id="m-org-a", extracted_at=NOW, organisation_id="org-b")
            with __import__("pytest").raises(TenantScopeMismatchError):
                SQLiteExtractionRepository(store).save(extraction)
            mention = EntityMention(
                mention_id="men-x", entity_id="e1", entity_type=EntityType.ISSUE,
                text="gateway", meeting_id="m-org-a", source_text="gateway is blocked.",
                organisation_id="org-b", source_revision=1, created_at=NOW,
            )
            with __import__("pytest").raises(TenantScopeMismatchError):
                SQLiteMentionRepository(store).create(mention)
            with __import__("pytest").raises(TenantScopeMismatchError):
                meeting_repo.save(Meeting(
                    meeting_id="m-org-a", title="Hijack", transcript="stolen",
                    meeting_date=NOW, ingested_at=NOW, participants=[], organisation_id="org-b", source_revision=2,
                ))
        finally:
            store.close()


class TestInMemoryParity:
    def test_recover_stale_clears_lease_and_records_error(self):
        repo = InMemoryBackgroundJobRepository()
        from app.models.background_job import BackgroundJob, BackgroundJobType
        clock = {"now": NOW}
        repo._clock = lambda: clock["now"]
        job = BackgroundJob(
            job_id="j1", job_type=BackgroundJobType.MEETING_PROCESSING,
            payload_id="m1", status=BackgroundJobStatus.RUNNING,
            attempts=3, max_attempts=3, created_at=NOW,
            worker_id="w1", lease_until=NOW,
        )
        repo.enqueue(job)
        recovered = repo.recover_stale()
        assert len(recovered) == 1
        assert recovered[0].status == BackgroundJobStatus.FAILED
        assert recovered[0].lease_until is None
        assert recovered[0].last_error == "lease expired"
        assert recovered[0].error_type == "TRANSIENT"

    def test_portfolio_uses_current_revision_lookup(self):
        entity_repo = InMemoryEntityRepository()
        entity_repo.create(CanonicalEntity(
            entity_id="e1", entity_type=EntityType.ISSUE, canonical_name="gateway",
            organisation_id="org-1", created_at=NOW,
        ))
        dependency_repo = InMemoryDependencyRepository()
        dependency_repo.save(ExplicitDependency(
            dependency_id="dep-stale", source_entity_id="e1", target_entity_id="e2",
            relationship_type=RelationshipType.DEPENDS_ON, meeting_id="m1",
            organisation_id="org-1", source_revision=1, source_text="e1 depends on e2",
            mention_id="men-1",
        ))
        lookup = lambda meeting_id: 2 if meeting_id == "m1" else None
        rel = EntityRelationshipService(
            entity_repo=entity_repo, mention_repo=InMemoryMentionRepository(),
            dependency_repo=dependency_repo, current_revision_lookup=lookup,
        )
        assert rel.get_dependency_relationships("e1") == []
        portfolio = PortfolioIntelligenceService(
            entity_repo=entity_repo, mention_repo=InMemoryMentionRepository(),
            meeting_repo=InMemoryMeetingRepository(),
            interpreter=KeywordStateInterpreter(), policy=DefaultTransitionPolicy(),
            dependency_repo=dependency_repo, current_revision_lookup=lookup,
        )
        assert portfolio._impact_service._relationship_service._current_revision_lookup("m1") == 2
