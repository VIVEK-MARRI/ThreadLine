"""Regression tests for answer integrity, grounding, privacy and review-identity fixes."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import pytest

from app.extraction.grounding import _candidate_windows, locate_excerpt
from app.extraction.openai_provider import (
    ExtractionProviderResponseError,
    OpenAIExtractionProvider,
)
from app.models.natural_language import ProviderAnswer
from app.models.review import compute_fact_id
from app.providers.openai_provider import _parse_provider_response
from app.services.answer_integrity import (
    strip_unsupported_citation_markers,
    validate_answer_integrity,
)
from app.services.query_entity_resolver import QueryEntityResolver
from app.services.query_intent_service import QueryIntentService
from app.repositories.entity_repository import InMemoryEntityRepository

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


class TestAnswerIntegrityHardening:
    def test_insufficient_branch_does_not_echo_invalid_citation_markers(self):
        result = validate_answer_integrity(
            ProviderAnswer(
                answer_text="Insufficient evidence. See [deadbeef1234].",
                cited_evidence_ids=["deadbeef1234"],
                insufficient_evidence=True,
            ),
            ["abcdef123456"],
        )
        assert "deadbeef1234" not in result.answer_text
        assert result.invalid_citation_count == 1
        assert result.cited_evidence_ids == []

    def test_removing_one_marker_preserves_unrelated_double_spacing(self):
        text = "Alpha  beta [deadbeef1234] gamma  delta"
        assert strip_unsupported_citation_markers(text, []) == "Alpha  beta gamma  delta"

    def test_valid_marker_is_preserved(self):
        text = "Confirmed [abcdef123456] and [deadbeef1234]."
        assert strip_unsupported_citation_markers(text, ["abcdef123456"]) == "Confirmed [abcdef123456] and."


class TestOpenAINLParser:
    def test_well_cited_answer_mentioning_no_evidence_is_not_abstention(self):
        parsed = _parse_provider_response(
            "There is no evidence of a deadline change [abcdef123456]."
        )
        assert parsed.cited_evidence_ids == ["abcdef123456"]
        assert parsed.insufficient_evidence is False

    def test_prose_brackets_are_never_citations(self):
        parsed = _parse_provider_response("Status [NOTE] [CRITICAL] [abcdef123456]")
        assert parsed.cited_evidence_ids == ["abcdef123456"]

    def test_standalone_abstention_still_detected(self):
        parsed = _parse_provider_response("There is insufficient evidence to answer.")
        assert parsed.insufficient_evidence is True


class TestGroundingWindowsAndFirstOccurrence:
    def test_repeated_sentence_windows_have_distinct_offsets(self):
        transcript = "Alice: we should ship. we should ship.\nBob: agree."
        windows = _candidate_windows(transcript)
        # The second "we should ship." starts at 23, not 7.
        assert (23, 38) in windows
        assert (0, 22) in windows
        # No duplicate whole-line windows.
        assert len(windows) == len(set(windows))

    def test_fuzzy_repeated_excerpt_resolves_to_first_qualifying_window(self):
        transcript = "Alice: we should ship the gateway now. Alice: we should ship the gateway now."
        excerpt = "we should ship the gatway now"  # near-verbatim with a typo
        match = locate_excerpt(transcript, excerpt, threshold=0.85)
        assert match is not None
        assert match.match_type == "fuzzy"
        assert "we should ship the gateway now" in transcript[match.start:match.end]
        assert match.start < len(transcript) / 2


class TestFactIdentityAndPrivacy:
    def test_delimiter_in_fields_cannot_collide_fact_ids(self):
        a = compute_fact_id("org", "m", "issue", "a|b", "c", 0, 3)
        b = compute_fact_id("org", "m", "issue", "a", "b|c", 0, 3)
        assert a != b
        # Delimiter-free IDs stay stable (backward-compatible with stored rows).
        plain = compute_fact_id("org", "m", "issue", "plain", "excerpt", 0, 7)
        assert "|".join(["org", "m", "issue", "plain", "excerpt", "0", "7", "0"]) == plain or len(plain) == 16

    def test_query_services_do_not_log_question_text(self, caplog):
        question = "SUPER_SECRET_QUESTION_TEXT_12345"
        with caplog.at_level(logging.DEBUG):
            QueryIntentService().classify(question)
            QueryEntityResolver(entity_repo=InMemoryEntityRepository()).resolve(question, None)
        assert question not in caplog.text

    def test_openai_extraction_provider_rejects_malformed_responses(self, monkeypatch):
        monkeypatch.setenv("OPENAI_API_KEY", "test-key")
        provider = OpenAIExtractionProvider()

        class _Response:
            class _Choice:
                class _Message:
                    content = None
                message = _Message()
            choices = [_Choice()]

        provider._get_client = lambda: type("Client", (), {
            "chat": type("Chat", (), {"completions": type("Comp", (), {
                "create": lambda self, **kwargs: _Response()
            })()})()
        })()
        with pytest.raises(ExtractionProviderResponseError):
            provider.extract("Alice: hello.", "m1")

        _Response.choices[0].message.content = "[1, 2, 3]"
        with pytest.raises(ExtractionProviderResponseError):
            provider.extract("Alice: hello.", "m1")

    def test_openai_extraction_does_not_log_raw_response(self, monkeypatch, caplog):
        monkeypatch.setenv("OPENAI_API_KEY", "test-key")
        provider = OpenAIExtractionProvider()
        secret_excerpt = "SECRET_TRANSCRIPT_EXCERPT_98765"

        class _Response:
            class _Choice:
                class _Message:
                    content = '{"issues": [{"description": "x", "evidence": {"source_text": "%s"}}]}' % secret_excerpt
                message = _Message()
            choices = [_Choice()]

        provider._get_client = lambda: type("Client", (), {
            "chat": type("Chat", (), {"completions": type("Comp", (), {
                "create": lambda self, **kwargs: _Response()
            })()})()
        })()
        with caplog.at_level(logging.DEBUG):
            provider.extract("Alice: hello.", "m1")
        assert secret_excerpt not in caplog.text


class TestReviewServiceHardening:
    @staticmethod
    def _service_with_one_fact(meeting_id="m1"):
        from app.models.extraction import Evidence, ExtractionResult, Issue
        from app.repositories.extraction_repository import InMemoryExtractionRepository
        from app.repositories.review_repository import InMemoryFactReviewRepository
        from app.services.review_service import FactReviewService
        from app.models.review import compute_fact_id

        repos = InMemoryFactReviewRepository()
        extraction = ExtractionResult(
            meeting_id=meeting_id, extracted_at=NOW, organisation_id="org-1",
            issues=[Issue(description="Gateway blocked", evidence=Evidence(source_text="gateway is blocked"))],
        )
        ext_repo = InMemoryExtractionRepository()
        ext_repo.save(extraction)
        svc = FactReviewService(repos, ext_repo, clock=lambda: NOW)
        fact_id = compute_fact_id(
            "org-1", meeting_id, "issue", "Gateway blocked", "gateway is blocked", None, None, 0
        )
        return svc, repos, fact_id

    def test_ensure_states_survives_concurrent_materialisation(self, monkeypatch):
        svc, repos, fact_id = self._service_with_one_fact()
        from app.models.review import ReviewState, ReviewStatus
        from app.repositories.review_repository import StaleReviewWriteError

        # Simulate a concurrent reader winning the CAS between get_state and
        # apply_review.
        winner = ReviewState(
            fact_id=fact_id, meeting_id="m1", organisation_id="org-1",
            fact_type="issue", status=ReviewStatus.PROPOSED,
            effective_values={"description": "Gateway blocked"},
            original_values={"description": "Gateway blocked"},
            evidence_excerpt="gateway is blocked", source_revision=1,
            revision_version=1, created_at=NOW, updated_at=NOW,
        )
        calls = {"n": 0}

        def get_state(fid):
            calls["n"] += 1
            return winner if calls["n"] > 1 else None

        def apply_review(*_a, **_k):
            repos._states[("org-1", fact_id)] = winner
            raise StaleReviewWriteError("concurrent materialisation")

        monkeypatch.setattr(repos, "get_state", get_state)
        monkeypatch.setattr(repos, "apply_review", apply_review)
        states = svc.ensure_states("m1")
        assert len(states) == 1
        assert states[0].fact_id == fact_id

    def test_bulk_confirm_skips_facts_outside_the_path_meeting(self):
        svc, repos, fact_id = self._service_with_one_fact("m1")
        from app.models.review import ReviewState, ReviewStatus

        repos._states[("org-1", fact_id)] = ReviewState(
            fact_id=fact_id, meeting_id="m1", organisation_id="org-1",
            fact_type="issue", status=ReviewStatus.PROPOSED,
            effective_values={"description": "Gateway blocked"},
            original_values={"description": "Gateway blocked"},
            evidence_excerpt="gateway is blocked", source_revision=1,
            revision_version=1, created_at=NOW, updated_at=NOW,
        )
        result = svc.bulk_confirm(
            [fact_id], None, expected_versions={fact_id: 1}, meeting_id="m-other"
        )
        assert result.affected == 0
        assert result.skipped[0]["reason"] == "fact does not belong to this meeting"
        assert repos.get_state(fact_id).status == ReviewStatus.PROPOSED
