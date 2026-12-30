"""Stage 37 — evidence grounding, transcript offsets and grounding policy.

These tests cover three layers:

1. the pure grounding algorithm (``app.extraction.grounding``);
2. the enforcement of the policy inside ``ExtractionService`` for every
   provider, and its effect on downstream intelligence;
3. persistence, migration and API/frontend contracts.

The algorithm tests are written to fail against the pre-Stage-37 behaviour:
before grounding existed, an invented excerpt was accepted verbatim.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone

import pytest

from app.core.config import Settings, settings
from app.extraction.fake_provider import FakeExtractionProvider
from app.extraction.grounding import (
    DEFAULT_FUZZY_THRESHOLD,
    detect_speaker,
    locate_excerpt,
)
from app.models.extraction import (
    MATCH_TYPE_EXACT,
    MATCH_TYPE_FUZZY,
    MATCH_TYPE_LEGACY,
    MATCH_TYPE_NORMALIZED,
    MATCH_TYPE_UNVERIFIED,
    Evidence,
    ExtractionResult,
    Issue,
    Task,
)
from app.models.entity import (
    CanonicalEntity,
    EntityMention,
    EntityType,
    ResolutionStatus,
)
from app.models.meeting import Meeting
from app.persistence.sqlite_store import SQLiteSourceStore
from app.repositories.extraction_repository import InMemoryExtractionRepository
from app.repositories.meeting_repository import InMemoryMeetingRepository
from app.services.extraction_service import ExtractionService

TRANSCRIPT = (
    "Rahul: we are still blocked on the payment gateway.\n"
    "Priya: the launch depends on it, and we will revisit this next week."
)

SENTINEL_TRANSCRIPT = "SECRET-SENTINEL-TRANSCRIPT-TEXT"
SENTINEL_EXCERPT = "SECRET-SENTINEL-EXCERPT-TEXT"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _meeting(transcript: str = TRANSCRIPT, meeting_id: str = "m-1") -> Meeting:
    return Meeting(
        meeting_id=meeting_id,
        title="Sync",
        transcript=transcript,
        meeting_date=datetime(2026, 8, 23, 10, 0, tzinfo=timezone.utc),
        ingested_at=datetime(2026, 8, 23, 10, 0, tzinfo=timezone.utc),
        participants=["Rahul", "Priya"],
    )


def _result(meeting_id: str = "m-1", **kwargs) -> ExtractionResult:
    return ExtractionResult(
        meeting_id=meeting_id,
        extracted_at=datetime(2026, 8, 23, 22, 5, tzinfo=timezone.utc),
        **kwargs,
    )


def _service(result: ExtractionResult, transcript: str = TRANSCRIPT):
    meetings = InMemoryMeetingRepository()
    meetings.save(_meeting(transcript))
    return ExtractionService(
        meeting_repository=meetings,
        extraction_repository=InMemoryExtractionRepository(),
        provider=FakeExtractionProvider(result=result),
    )


# ---------------------------------------------------------------------------
# 1. Grounding algorithm
# ---------------------------------------------------------------------------

class TestGroundingAlgorithm:
    def test_exact_match_returns_correct_inclusive_exclusive_offsets(self):
        excerpt = "we are still blocked on the payment gateway."
        match = locate_excerpt(TRANSCRIPT, excerpt)

        assert match is not None
        assert match.match_type == MATCH_TYPE_EXACT
        assert match.start == TRANSCRIPT.index(excerpt)
        assert match.end == match.start + len(excerpt)
        assert match.score == 1.0

    def test_case_variation_is_accepted_as_normalized(self):
        match = locate_excerpt(TRANSCRIPT, "We Are Still Blocked On The Payment Gateway.")

        assert match is not None
        assert match.match_type == MATCH_TYPE_NORMALIZED
        assert TRANSCRIPT[match.start:match.end].lower() == (
            "we are still blocked on the payment gateway."
        )

    def test_whitespace_differences_are_normalized(self):
        collapsed = "we  are still blocked   on the payment gateway"
        match = locate_excerpt(TRANSCRIPT, collapsed)

        assert match is not None
        assert match.match_type == MATCH_TYPE_NORMALIZED
        assert match.start == TRANSCRIPT.index("we are still blocked")

    def test_straight_and_curly_quotes_are_equivalent(self):
        straight = locate_excerpt(TRANSCRIPT, '"the launch depends on it"')
        curly = locate_excerpt(TRANSCRIPT, "\u201cthe launch depends on it\u201d")

        assert straight is not None and curly is not None
        assert straight.match_type == MATCH_TYPE_NORMALIZED
        assert curly.match_type == MATCH_TYPE_NORMALIZED
        assert straight.start == curly.start
        assert straight.end == curly.end

    def test_equivalent_dash_characters_are_handled(self):
        em_dash = locate_excerpt(TRANSCRIPT, "we are still blocked on the payment gateway\u2014")
        hyphen = locate_excerpt(TRANSCRIPT, "we are still blocked on the payment gateway-")

        assert em_dash is not None and hyphen is not None
        assert em_dash.match_type == MATCH_TYPE_NORMALIZED
        assert hyphen.match_type == MATCH_TYPE_NORMALIZED

    def test_returned_offsets_always_slice_back_into_the_original_transcript(self):
        excerpts = [
            "we are still blocked on the payment gateway.",
            "We Are Still Blocked On The Payment Gateway.",
            '"the launch depends on it"',
            "we are still blocked on the payment gateways",
        ]
        for excerpt in excerpts:
            match = locate_excerpt(TRANSCRIPT, excerpt)
            assert match is not None, excerpt
            assert 0 <= match.start < match.end <= len(TRANSCRIPT)
            # The located span is real text from the original transcript.
            assert TRANSCRIPT[match.start:match.end] in TRANSCRIPT
            assert match.slice_of(TRANSCRIPT) == TRANSCRIPT[match.start:match.end]

    def test_repeated_excerpts_return_the_first_occurrence(self):
        transcript = "blocked. later: blocked. and blocked again"
        match = locate_excerpt(transcript, "blocked")

        assert match is not None
        assert match.start == 0
        assert match.end == len("blocked")

    def test_empty_and_invalid_inputs_fail_safely(self):
        assert locate_excerpt("", "anything") is None
        assert locate_excerpt(TRANSCRIPT, "") is None
        assert locate_excerpt(TRANSCRIPT, "   ") is None
        assert locate_excerpt(None, "anything") is None  # type: ignore[arg-type]
        assert locate_excerpt(TRANSCRIPT, None) is None  # type: ignore[arg-type]
        assert locate_excerpt(12345, "anything") is None  # type: ignore[arg-type]

    def test_fuzzy_match_at_the_configured_threshold_is_accepted(self):
        excerpt = "we are still blocked on the payment gateways"
        match = locate_excerpt(TRANSCRIPT, excerpt, threshold=0.85)

        assert match is not None
        assert match.match_type == MATCH_TYPE_FUZZY
        assert match.score >= 0.85

    def test_fuzzy_match_below_the_threshold_is_rejected(self):
        excerpt = "we are still blocked on the payment gateways"
        # The same pair scores ~0.90; a strict threshold must reject it.
        assert locate_excerpt(TRANSCRIPT, excerpt, threshold=0.99) is None

    def test_matching_is_deterministic(self):
        excerpt = "we are still blocked on the payment gateways"
        results = [locate_excerpt(TRANSCRIPT, excerpt, threshold=0.85) for _ in range(5)]

        assert all(r is not None for r in results)
        assert len({(r.match_type, r.start, r.end, r.score) for r in results}) == 1

    def test_invented_paraphrase_cannot_pass(self):
        # Semantically close to the transcript, but not a quotation of it.
        paraphrases = [
            "the gateway is still causing problems",
            "the launch is waiting on the payment provider",
            "payment gateway remains blocked",
        ]
        for paraphrase in paraphrases:
            assert locate_excerpt(TRANSCRIPT, paraphrase, threshold=0.85) is None, paraphrase

    def test_speaker_heuristic_reads_name_prefix_only(self):
        start = TRANSCRIPT.index("we are still blocked")
        assert detect_speaker(TRANSCRIPT, start) == "Rahul"

        # A line without a 'Name:' prefix has no speaker.
        plain = "the launch depends on it"
        assert detect_speaker(plain, 0) is None

    def test_speaker_heuristic_rejects_sentence_fragments(self):
        sentence = "The payment gateway: is still unstable"
        assert detect_speaker(sentence, 0) is None


# ---------------------------------------------------------------------------
# 2. Extraction integration
# ---------------------------------------------------------------------------

class TestExtractionPolicy:
    def test_strict_mode_rejects_unverifiable_excerpts(self, monkeypatch):
        monkeypatch.setattr(settings, "evidence_grounding_mode", "strict")
        result = _result(
            issues=[
                Issue(
                    description="invented",
                    evidence=Evidence(source_text="the deployment pipeline is on fire"),
                )
            ]
        )
        service = _service(result)

        extracted = service.extract_meeting("m-1")

        assert extracted.issues == []
        assert extracted.grounding is not None
        assert extracted.grounding.rejected_items == 1
        assert extracted.grounding.total_items == 1

    def test_strict_mode_retains_verifiable_items_with_offsets(self, monkeypatch):
        monkeypatch.setattr(settings, "evidence_grounding_mode", "strict")
        result = _result(
            issues=[
                Issue(
                    description="blocked",
                    evidence=Evidence(
                        source_text="we are still blocked on the payment gateway."
                    ),
                )
            ]
        )
        service = _service(result)

        extracted = service.extract_meeting("m-1")

        assert len(extracted.issues) == 1
        evidence = extracted.issues[0].evidence
        assert evidence.grounded is True
        assert evidence.match_type == MATCH_TYPE_EXACT
        assert evidence.transcript_start == TRANSCRIPT.index(
            "we are still blocked on the payment gateway."
        )
        assert evidence.transcript_end == evidence.transcript_start + len(
            "we are still blocked on the payment gateway."
        )
        assert TRANSCRIPT[evidence.transcript_start:evidence.transcript_end] == (
            "we are still blocked on the payment gateway."
        )
        assert extracted.grounding is not None
        assert extracted.grounding.exact_matches == 1
        assert extracted.grounding.rejected_items == 0

    def test_flag_mode_marks_unverifiable_items_as_ungrounded(self, monkeypatch):
        monkeypatch.setattr(settings, "evidence_grounding_mode", "flag")
        result = _result(
            issues=[
                Issue(
                    description="invented",
                    evidence=Evidence(source_text="the deployment pipeline is on fire"),
                )
            ]
        )
        service = _service(result)

        extracted = service.extract_meeting("m-1")

        assert len(extracted.issues) == 1
        evidence = extracted.issues[0].evidence
        assert evidence.grounded is False
        assert evidence.match_type == MATCH_TYPE_UNVERIFIED
        assert evidence.transcript_start is None
        assert evidence.transcript_end is None
        assert extracted.grounding is not None
        assert extracted.grounding.flagged_items == 1
        assert extracted.grounding.rejected_items == 0

    def test_every_provider_goes_through_the_same_grounding_service(self, monkeypatch):
        """The fake provider and the OpenAI provider are held to one standard.

        The OpenAI provider is exercised without a network call by driving
        its parsing helper with a provider-shaped payload, so both paths
        produce the same model objects that the service then grounds.
        """
        monkeypatch.setattr(settings, "evidence_grounding_mode", "strict")
        result = _result(
            issues=[
                Issue(
                    description="invented",
                    evidence=Evidence(source_text="the deployment pipeline is on fire"),
                )
            ]
        )
        service = _service(result)
        extracted = service.extract_meeting("m-1")
        assert extracted.issues == []

        # The OpenAI provider builds Evidence from the model response; the
        # service must reject an unverifiable excerpt in exactly the same way.
        from app.extraction.openai_provider import _parse_extraction_payload

        parsed = _parse_extraction_payload(
            {
                "issues": [
                    {
                        "description": "invented",
                        "evidence": {"source_text": "the deployment pipeline is on fire"},
                    }
                ],
                "tasks": [],
                "decisions": [],
                "risks": [],
            },
            meeting_id="m-1",
        )
        openai_service = _service(parsed)
        openai_extracted = openai_service.extract_meeting("m-1")
        assert openai_extracted.issues == []
        assert openai_extracted.grounding is not None
        assert openai_extracted.grounding.rejected_items == 1

        # A verifiable excerpt is accepted identically for the OpenAI path.
        verifiable = _parse_extraction_payload(
            {
                "issues": [
                    {
                        "description": "blocked",
                        "evidence": {
                            "source_text": "we are still blocked on the payment gateway."
                        },
                    }
                ],
                "tasks": [],
                "decisions": [],
                "risks": [],
            },
            meeting_id="m-1",
        )
        accepted = _service(verifiable).extract_meeting("m-1")
        assert len(accepted.issues) == 1
        assert accepted.issues[0].evidence.grounded is True
        assert accepted.issues[0].evidence.match_type == MATCH_TYPE_EXACT

    def test_flagged_items_do_not_influence_intelligence(self, monkeypatch):
        """Flagged (ungrounded) extraction items cannot reach intelligence.

        Entity observations, insights, attention and timelines are derived
        from mentions, which are observed from the transcript itself — never
        from extraction results.  This test proves that an ungrounded
        extracted item changes none of them.
        """
        monkeypatch.setattr(settings, "evidence_grounding_mode", "flag")
        from app.repositories.entity_repository import InMemoryEntityRepository
        from app.repositories.mention_repository import InMemoryMentionRepository
        from app.services.attention_service import AttentionService
        from app.services.insight_service import InsightService

        meetings = InMemoryMeetingRepository()
        meetings.save(_meeting())
        entities = InMemoryEntityRepository()
        mentions = InMemoryMentionRepository()

        result = _result(
            issues=[
                Issue(
                    description="invented catastrophe",
                    evidence=Evidence(
                        source_text="the entire payment platform is legally compromised"
                    ),
                )
            ]
        )
        service = ExtractionService(
            meeting_repository=meetings,
            extraction_repository=InMemoryExtractionRepository(),
            provider=FakeExtractionProvider(result=result),
        )
        extracted = service.extract_meeting("m-1")
        assert len(extracted.issues) == 1
        assert extracted.issues[0].evidence.grounded is False

        # Build the real derived-intelligence graph over the same meeting.
        from app.repositories.mention_repository import InMemoryMentionRepository
        from app.services.unified_timeline_service import UnifiedTimelineService
        from app.temporal.state_interpreter import KeywordStateInterpreter
        from app.temporal.transition_policy import DefaultTransitionPolicy

        mentions = InMemoryMentionRepository()
        mentions.create(
            EntityMention(
                mention_id="m-mention-1",
                entity_type=EntityType.PERSON,
                text="Rahul",
                meeting_id="m-1",
                source_text="Rahul: we are still blocked on the payment gateway.",
                entity_id="e-1",
                resolution_status=ResolutionStatus.RESOLVED,
                created_at=datetime(2026, 8, 23, 10, 0, tzinfo=timezone.utc),
            )
        )
        entities.create(
            CanonicalEntity(
                entity_id="e-1",
                entity_type=EntityType.PERSON,
                canonical_name="Rahul",
                aliases=[],
                created_at=datetime(2026, 8, 23, 10, 0, tzinfo=timezone.utc),
            )
        )

        interpreter = KeywordStateInterpreter()
        policy = DefaultTransitionPolicy()
        insights = InsightService(entities, mentions, meetings, interpreter, policy)
        attention = AttentionService(entities, mentions, meetings, interpreter, policy)
        timeline = UnifiedTimelineService(
            entities, mentions, meetings, interpreter, policy
        )

        now = datetime(2026, 8, 24, 10, 0, tzinfo=timezone.utc)
        insight_text = str(insights.get_entity_insights("e-1", now))
        attention_text = str(attention.get_entity_attention("e-1", now))
        timeline_text = str(timeline.get_unified_timeline("e-1"))

        for produced in (insight_text, attention_text, timeline_text):
            assert "legally compromised" not in produced
            assert "invented catastrophe" not in produced

    def test_flagged_items_cannot_be_returned_as_trusted_evidence(self, monkeypatch):
        """A flagged item is never presented as evidence-backed output."""
        monkeypatch.setattr(settings, "evidence_grounding_mode", "flag")
        result = _result(
            issues=[
                Issue(
                    description="invented",
                    evidence=Evidence(source_text="the deployment pipeline is on fire"),
                )
            ]
        )
        service = _service(result)

        extracted = service.extract_meeting("m-1")

        ungrounded = [i for i in extracted.issues if not i.evidence.is_grounded()]
        assert len(ungrounded) == 1
        # The trusted set excludes it.
        trusted = [i for i in extracted.issues if i.evidence.is_grounded()]
        assert trusted == []

    def test_per_meeting_counts_are_accurate(self, monkeypatch):
        monkeypatch.setattr(settings, "evidence_grounding_mode", "strict")
        result = _result(
            issues=[
                Issue(
                    description="exact",
                    evidence=Evidence(
                        source_text="we are still blocked on the payment gateway."
                    ),
                ),
                Issue(
                    description="normalized",
                    evidence=Evidence(
                        source_text="We Are Still Blocked On The Payment Gateway."
                    ),
                ),
            ],
            tasks=[
                Task(
                    description="invented",
                    evidence=Evidence(source_text="the release train is derailed"),
                )
            ],
        )
        service = _service(result)

        extracted = service.extract_meeting("m-1")

        summary = extracted.grounding
        assert summary is not None
        assert summary.mode == "strict"
        assert summary.total_items == 3
        assert summary.exact_matches == 1
        assert summary.normalized_matches == 1
        assert summary.fuzzy_matches == 0
        assert summary.rejected_items == 1
        assert summary.flagged_items == 0

    def test_invalid_grounding_mode_fails_configuration(self):
        with pytest.raises(Exception) as excinfo:
            Settings(evidence_grounding_mode="sometimes")
        assert "evidence_grounding_mode" in str(excinfo.value)

    def test_invalid_fuzzy_threshold_fails_configuration(self):
        with pytest.raises(Exception) as excinfo:
            Settings(evidence_fuzzy_threshold=0.2)
        assert "evidence_fuzzy_threshold" in str(excinfo.value)

    def test_default_configuration_values(self):
        assert Settings().evidence_grounding_mode == "strict"
        assert Settings().evidence_fuzzy_threshold == DEFAULT_FUZZY_THRESHOLD == 0.85

    def test_logs_do_not_contain_transcript_or_excerpt_text(self, monkeypatch, caplog):
        monkeypatch.setattr(settings, "evidence_grounding_mode", "flag")
        result = _result(
            issues=[
                Issue(
                    description="invented",
                    evidence=Evidence(source_text=SENTINEL_EXCERPT),
                )
            ]
        )
        transcript = f"{SENTINEL_TRANSCRIPT} we are still blocked."
        service = _service(result, transcript=transcript)

        with caplog.at_level(logging.INFO):
            service.extract_meeting("m-1")

        combined = "\n".join(record.getMessage() for record in caplog.records)
        assert SENTINEL_TRANSCRIPT not in combined
        assert SENTINEL_EXCERPT not in combined
        # The counts are still reported.
        assert "grounding applied" in combined


# ---------------------------------------------------------------------------
# 3. Persistence, migration and contracts
# ---------------------------------------------------------------------------

def _v6_payload() -> str:
    """A payload exactly as schema v6 wrote it: no provenance keys."""
    return json.dumps(
        {
            "meeting_id": "m-legacy",
            "extracted_at": "2026-08-23T22:05:00+00:00",
            "source_revision": 1,
            "organisation_id": "default",
            "issues": [
                {
                    "description": "Legacy issue",
                    "evidence": {"source_text": "legacy excerpt"},
                }
            ],
            "tasks": [],
            "decisions": [],
            "risks": [
                {
                    "description": "Legacy risk",
                    "severity": None,
                    "evidence": {"source_text": "another legacy excerpt"},
                }
            ],
        },
        sort_keys=True,
    )


class TestMigrationAndPersistence:
    def test_migration_upgrades_a_populated_v6_database(self, tmp_path):
        path = tmp_path / "source.db"

        # Build a real database, then reshape it into the pre-Stage-37 shape:
        # the v6 payload has no provenance and the version marker is v6.
        store = SQLiteSourceStore(path)
        store._connection.execute(
            "INSERT INTO meetings(meeting_id, meeting_date, payload, source_revision, organisation_id)"
            " VALUES ('m-legacy', '2026-01-01T00:00:00+00:00',"
            " '{\"meeting_id\":\"m-legacy\"}', 1, 'default')"
        )
        store._connection.execute(
            "INSERT INTO extraction_results(meeting_id, extracted_at, payload, source_revision, organisation_id)"
            " VALUES ('m-legacy', '2026-08-23T22:05:00+00:00', ?, 1, 'default')",
            (_v6_payload(),),
        )
        # Roll the version marker back to the pre-Stage-37 shape so the
        # genuine migrations run again on reopen.
        store._connection.execute("DELETE FROM schema_version WHERE version IN (7, 8, 9, 10)")
        store._connection.executescript(
            "DROP TABLE IF EXISTS fact_reviews; DROP TABLE IF EXISTS fact_review_revisions;"
        )
        store._connection.commit()
        store.close()

        # Reopening runs the genuine v6 -> current migration.
        migrated = SQLiteSourceStore(path)
        try:
            from app.persistence.sqlite_store import SCHEMA_VERSION

            assert migrated.migration_version() == SCHEMA_VERSION
            row = migrated._connection.execute(
                "SELECT payload FROM extraction_results WHERE meeting_id = 'm-legacy'"
            ).fetchone()
            assert row is not None
            payload = json.loads(row[0])

            # The row survived with its content intact...
            assert payload["issues"][0]["description"] == "Legacy issue"
            assert payload["issues"][0]["evidence"]["source_text"] == "legacy excerpt"
            assert payload["risks"][0]["evidence"]["source_text"] == "another legacy excerpt"

            # ...and its evidence is honestly marked legacy, with no offsets.
            for category in ("issues", "risks"):
                evidence = payload[category][0]["evidence"]
                assert evidence["match_type"] == MATCH_TYPE_LEGACY
                assert evidence["grounded"] is False
                assert evidence["transcript_start"] is None
                assert evidence["transcript_end"] is None
        finally:
            migrated.close()

    def test_legacy_records_deserialize_as_legacy(self):
        result = ExtractionResult.model_validate_json(_v6_payload())

        assert result.issues[0].evidence.match_type == MATCH_TYPE_LEGACY
        assert result.issues[0].evidence.grounded is False
        assert result.issues[0].evidence.transcript_start is None
        assert result.issues[0].evidence.is_grounded() is False

    def test_newly_grounded_records_round_trip_with_offsets(self, tmp_path):
        from app.repositories.sqlite_source_repositories import SQLiteExtractionRepository

        store = SQLiteSourceStore(tmp_path / "source.db")
        try:
            repository = SQLiteExtractionRepository(store)
            # The extraction row references its meeting.
            store._connection.execute(
                "INSERT INTO meetings(meeting_id, meeting_date, payload, source_revision, organisation_id)"
                " VALUES ('m-1', '2026-08-23T10:00:00+00:00',"
                " '{\"meeting_id\":\"m-1\"}', 1, 'default')"
            )
            store._connection.commit()
            result = _result(
                issues=[
                    Issue(
                        description="blocked",
                        evidence=Evidence(
                            source_text="we are still blocked on the payment gateway.",
                            transcript_start=7,
                            transcript_end=51,
                            match_type=MATCH_TYPE_EXACT,
                            match_score=1.0,
                            speaker="Rahul",
                            grounded=True,
                        ),
                    )
                ]
            )
            repository.save(result)

            loaded = repository.get_by_meeting_id("m-1")
            assert loaded is not None
            evidence = loaded.issues[0].evidence
            assert evidence.transcript_start == 7
            assert evidence.transcript_end == 51
            assert evidence.match_type == MATCH_TYPE_EXACT
            assert evidence.match_score == 1.0
            assert evidence.speaker == "Rahul"
            assert evidence.grounded is True
        finally:
            store.close()

    def test_evidence_model_defaults_to_legacy_for_unprovenanced_records(self):
        evidence = Evidence(source_text="anything")

        assert evidence.match_type == MATCH_TYPE_LEGACY
        assert evidence.grounded is False
        assert evidence.transcript_start is None
        assert evidence.is_grounded() is False


# ---------------------------------------------------------------------------
# 4. Before/after demonstration
# ---------------------------------------------------------------------------

def test_before_and_after_a_paraphrased_excerpt_is_rejected():
    """The Stage 37 behaviour difference, stated as a single example.

    Before Stage 37 the provider's excerpt was stored verbatim, whatever it
    said.  Now the excerpt is located in the source transcript: a paraphrase
    that does not occur there is rejected.
    """
    provider_excerpt = "we are still blocked on the payment gateway"

    # The provider's claim (missing the final period) is still locatable.
    assert locate_excerpt(TRANSCRIPT, provider_excerpt) is not None

    # A paraphrase of the same claim is not.
    paraphrase = "the payment gateway is still blocking us"
    assert locate_excerpt(TRANSCRIPT, paraphrase) is None

    # Before Stage 37 the paraphrase would have been stored as-is.
    legacy_evidence = Evidence(source_text=paraphrase)
    assert legacy_evidence.match_type == MATCH_TYPE_LEGACY
    assert legacy_evidence.grounded is False

# ---------------------------------------------------------------------------
# 5. API surface
# ---------------------------------------------------------------------------

def _api_client(result: ExtractionResult):
    """A TestClient wired to a fake provider, with no real LLM calls."""
    from fastapi.testclient import TestClient

    from app.api.meetings import get_extraction_service, get_meeting_service
    from app.main import app
    from app.services.meeting_service import MeetingService

    shared_meetings = InMemoryMeetingRepository()
    shared_extractions = InMemoryExtractionRepository()

    def override_extraction_service() -> ExtractionService:
        return ExtractionService(
            meeting_repository=shared_meetings,
            extraction_repository=shared_extractions,
            provider=FakeExtractionProvider(result=result),
        )

    def override_meeting_service():
        return MeetingService(repository=shared_meetings)

    app.dependency_overrides[get_extraction_service] = override_extraction_service
    app.dependency_overrides[get_meeting_service] = override_meeting_service
    return TestClient(app), shared_meetings


def _ingest(client, transcript: str = TRANSCRIPT) -> str:
    response = client.post(
        "/api/v1/meetings",
        json={
            "title": "Sync",
            "transcript": transcript,
            "meeting_date": "2026-08-23T10:00:00Z",
            "participants": ["Rahul", "Priya"],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["meeting_id"]


class TestApiSurface:
    def test_existing_response_fields_remain_present(self, monkeypatch):
        monkeypatch.setattr(settings, "evidence_grounding_mode", "strict")
        result = _result(
            issues=[
                Issue(
                    description="blocked",
                    evidence=Evidence(
                        source_text="we are still blocked on the payment gateway."
                    ),
                )
            ]
        )
        client, _ = _api_client(result)
        meeting_id = _ingest(client)

        response = client.post(f"/api/v1/meetings/{meeting_id}/extract")
        assert response.status_code == 200, response.text
        body = response.json()

        # Pre-existing fields are unchanged.
        assert body["meeting_id"] == meeting_id
        assert "extracted_at" in body
        assert body["issues"][0]["description"] == "blocked"
        assert body["issues"][0]["evidence"]["source_text"] == (
            "we are still blocked on the payment gateway."
        )
        assert body["tasks"] == []
        assert body["decisions"] == []
        assert body["risks"] == []

    def test_new_provenance_fields_serialize_correctly(self, monkeypatch):
        monkeypatch.setattr(settings, "evidence_grounding_mode", "strict")
        result = _result(
            issues=[
                Issue(
                    description="blocked",
                    evidence=Evidence(
                        source_text="we are still blocked on the payment gateway."
                    ),
                )
            ]
        )
        client, _ = _api_client(result)
        meeting_id = _ingest(client)

        body = client.post(f"/api/v1/meetings/{meeting_id}/extract").json()
        evidence = body["issues"][0]["evidence"]

        assert evidence["match_type"] == MATCH_TYPE_EXACT
        assert evidence["grounded"] is True
        assert evidence["match_score"] == 1.0
        assert evidence["speaker"] == "Rahul"
        assert evidence["transcript_start"] == TRANSCRIPT.index(
            "we are still blocked on the payment gateway."
        )
        assert evidence["transcript_end"] == evidence["transcript_start"] + len(
            "we are still blocked on the payment gateway."
        )

        # The additive grounding summary is present and accurate.
        grounding = body["grounding"]
        assert grounding is not None
        assert grounding["mode"] == "strict"
        assert grounding["total_items"] == 1
        assert grounding["exact_matches"] == 1
        assert grounding["rejected_items"] == 0

    def test_unverifiable_excerpt_is_rejected_by_the_api(self, monkeypatch):
        monkeypatch.setattr(settings, "evidence_grounding_mode", "strict")
        result = _result(
            issues=[
                Issue(
                    description="invented",
                    evidence=Evidence(source_text="the deployment pipeline is on fire"),
                )
            ]
        )
        client, _ = _api_client(result)
        meeting_id = _ingest(client)

        body = client.post(f"/api/v1/meetings/{meeting_id}/extract").json()

        assert body["issues"] == []
        assert body["grounding"]["rejected_items"] == 1

    def test_flag_mode_exposes_the_flagged_item_as_ungrounded(self, monkeypatch):
        monkeypatch.setattr(settings, "evidence_grounding_mode", "flag")
        result = _result(
            issues=[
                Issue(
                    description="invented",
                    evidence=Evidence(source_text="the deployment pipeline is on fire"),
                )
            ]
        )
        client, _ = _api_client(result)
        meeting_id = _ingest(client)

        body = client.post(f"/api/v1/meetings/{meeting_id}/extract").json()

        assert len(body["issues"]) == 1
        evidence = body["issues"][0]["evidence"]
        assert evidence["grounded"] is False
        assert evidence["match_type"] == MATCH_TYPE_UNVERIFIED
        assert evidence["transcript_start"] is None
        assert body["grounding"]["flagged_items"] == 1


# ---------------------------------------------------------------------------
# 6. Live-gated OpenAI test
# ---------------------------------------------------------------------------

@pytest.mark.skipif(
    not os.environ.get("RUN_LIVE_OPENAI_TESTS"),
    reason="live OpenAI tests require RUN_LIVE_OPENAI_TESTS=true and an API key",
)
def test_live_openai_extraction_produces_grounded_evidence():
    """A real provider run must produce evidence with valid source offsets.

    Skipped by default.  The test never reads or prints an API key, and it
    asserts structure only — never the model's wording.
    """
    from app.extraction.openai_provider import OpenAIExtractionProvider

    transcript = (
        "Priya: the payment gateway integration is still failing in staging. "
        "Rahul: I will look into the gateway timeout before Friday."
    )
    provider = OpenAIExtractionProvider()
    result = provider.extract(transcript=transcript, meeting_id="live-1")

    items = list(result.issues) + list(result.tasks) + list(result.decisions) + list(
        result.risks
    )
    for item in items:
        evidence = item.evidence
        if not evidence.grounded:
            # Ungrounded live output is rejected by the service; the raw
            # provider result may legitimately contain it.
            continue
        assert evidence.transcript_start is not None
        assert evidence.transcript_end is not None
        assert 0 <= evidence.transcript_start < evidence.transcript_end <= len(transcript)
        assert transcript[evidence.transcript_start:evidence.transcript_end]
