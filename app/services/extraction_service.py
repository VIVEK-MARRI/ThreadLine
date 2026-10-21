"""Extraction service layer.

Orchestrates information extraction for a stored meeting.  The service:
  - Knows about domain models, repositories, and the provider interface.
  - Has no awareness of HTTP, Pydantic API schemas, or storage mechanics.
  - Never directly imports any concrete LLM provider — it depends only on
    AbstractExtractionProvider, keeping the service testable and provider-agnostic.

Raised exceptions (caught and translated to HTTP errors by the API layer):
  - MeetingNotFoundError   → 404
  - ExtractionProviderNotConfiguredError → 503
  - ExtractionError        → 503
"""

import logging
from typing import Optional

from app.core.config import settings
from app.extraction.base import (
    AbstractExtractionProvider,
)
from app.extraction.grounding import (
    detect_speaker,
    locate_excerpt,
)
from app.models.extraction import (
    MATCH_TYPE_EXACT,
    MATCH_TYPE_FUZZY,
    MATCH_TYPE_NORMALIZED,
    MATCH_TYPE_UNVERIFIED,
    ExtractionResult,
    GroundingSummary,
)
from app.repositories.extraction_repository import AbstractExtractionRepository
from app.repositories.meeting_repository import AbstractMeetingRepository

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Service-layer exception (not HTTP-aware)
# ---------------------------------------------------------------------------

class MeetingNotFoundError(Exception):
    """Raised when the requested meeting does not exist in the repository."""


# ---------------------------------------------------------------------------
# Grounding policy
# ---------------------------------------------------------------------------

def _ground_evidence(evidence, transcript: str, threshold: float):
    """Locate one evidence excerpt in the transcript.

    Returns
    -------
    (evidence, match)
        The evidence with provenance filled in, and the located match (or
        ``None`` when the excerpt could not be located).
    """
    match = locate_excerpt(transcript, evidence.source_text, threshold=threshold)
    if match is None:
        return evidence, None
    speaker = detect_speaker(transcript, match.start)
    return (
        evidence.model_copy(
            update={
                "transcript_start": match.start,
                "transcript_end": match.end,
                "match_type": match.match_type,
                "match_score": match.score,
                "speaker": speaker,
                "grounded": True,
            }
        ),
        match,
    )


def _apply_grounding(
    items: list,
    transcript: str,
    threshold: float,
    mode: str,
) -> tuple[list, dict[str, int]]:
    """Ground every item of one extracted category.

    This is the single place where the grounding policy is applied.  It runs
    for every provider, so a fake provider and the OpenAI provider are held
    to exactly the same standard.

    In ``strict`` mode an excerpt that cannot be located is rejected: it is
    never persisted as accepted evidence.  In ``flag`` mode it is retained
    for review with ``grounded=False`` and an ``unverified`` match type.

    Counts returned cover only categories and reasons — never excerpt text.
    """
    counts = {
        "exact": 0,
        "normalized": 0,
        "fuzzy": 0,
        "rejected": 0,
        "flagged": 0,
    }
    kept = []
    for item in items:
        grounded_evidence, match = _ground_evidence(
            item.evidence, transcript, threshold
        )
        if match is not None:
            if match.match_type == MATCH_TYPE_EXACT:
                counts["exact"] += 1
            elif match.match_type == MATCH_TYPE_NORMALIZED:
                counts["normalized"] += 1
            elif match.match_type == MATCH_TYPE_FUZZY:
                counts["fuzzy"] += 1
            kept.append(item.model_copy(update={"evidence": grounded_evidence}))
            continue
        if mode == "flag":
            flagged = item.model_copy(
                update={
                    "evidence": item.evidence.model_copy(
                        update={
                            "transcript_start": None,
                            "transcript_end": None,
                            "match_type": MATCH_TYPE_UNVERIFIED,
                            "match_score": None,
                            "speaker": None,
                            "grounded": False,
                        }
                    )
                }
            )
            counts["flagged"] += 1
            kept.append(flagged)
            continue
        counts["rejected"] += 1
    return kept, counts


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------

class ExtractionService:
    """Encapsulates all extraction-related business operations."""

    def __init__(
        self,
        meeting_repository: AbstractMeetingRepository,
        extraction_repository: AbstractExtractionRepository,
        provider: AbstractExtractionProvider,
        ownership_checker=None,
    ) -> None:
        self._meeting_repo = meeting_repository
        self._extraction_repo = extraction_repository
        self._provider = provider
        self._ownership_checker = ownership_checker

    def set_ownership_checker(self, checker) -> None:
        self._ownership_checker = checker

    def _assert_owned(self) -> None:
        if self._ownership_checker is not None:
            self._ownership_checker()

    def _apply_grounding_policy(
        self, result: ExtractionResult, transcript: str
    ) -> ExtractionResult:
        """Verify every extracted excerpt against the original transcript.

        This method is the authoritative grounding choke point: it is applied
        to the output of whichever provider is configured, so no provider can
        bypass the policy.  It never trusts a provider's word that an excerpt
        came from the transcript — the excerpt is located independently.

        The returned result carries a grounding summary describing what was
        verified, what was rejected and what was flagged.  Only counts and
        match types are recorded; transcript and excerpt text are never
        logged.
        """
        mode = settings.evidence_grounding_mode
        threshold = settings.evidence_fuzzy_threshold

        total = (
            len(result.issues)
            + len(result.tasks)
            + len(result.decisions)
            + len(result.risks)
        )
        counts = {
            "exact": 0,
            "normalized": 0,
            "fuzzy": 0,
            "rejected": 0,
            "flagged": 0,
        }
        issues, issue_counts = _apply_grounding(
            list(result.issues), transcript, threshold, mode
        )
        tasks, task_counts = _apply_grounding(
            list(result.tasks), transcript, threshold, mode
        )
        decisions, decision_counts = _apply_grounding(
            list(result.decisions), transcript, threshold, mode
        )
        risks, risk_counts = _apply_grounding(
            list(result.risks), transcript, threshold, mode
        )
        for category in (issue_counts, task_counts, decision_counts, risk_counts):
            for key, value in category.items():
                counts[key] += value

        summary = GroundingSummary(
            mode=mode,
            total_items=total,
            exact_matches=counts["exact"],
            normalized_matches=counts["normalized"],
            fuzzy_matches=counts["fuzzy"],
            rejected_items=counts["rejected"],
            flagged_items=counts["flagged"],
            legacy_items=0,
        )
        # Counts only — never transcript or excerpt content.
        logger.info(
            "ExtractionService: grounding applied meeting=%s mode=%s total=%d "
            "exact=%d normalized=%d fuzzy=%d rejected=%d flagged=%d",
            result.meeting_id,
            mode,
            summary.total_items,
            summary.exact_matches,
            summary.normalized_matches,
            summary.fuzzy_matches,
            summary.rejected_items,
            summary.flagged_items,
        )
        return result.model_copy(
            update={
                "issues": issues,
                "tasks": tasks,
                "decisions": decisions,
                "risks": risks,
                "grounding": summary,
            }
        )

    def extract_meeting(self, meeting_id: str) -> ExtractionResult:
        """Run information extraction on a stored meeting transcript.

        Steps
        -----
        1. Fetch the meeting from the meeting repository.
        2. Raise MeetingNotFoundError if it does not exist.
        3. Delegate extraction to the configured provider.
        4. Persist the result via the extraction repository.
        5. Return the validated ExtractionResult.

        Raises
        ------
        MeetingNotFoundError
            If no meeting with meeting_id exists.
        ExtractionProviderNotConfiguredError
            If the provider is not properly configured (e.g. missing API key).
        ExtractionError
            If the provider fails for any other reason.
        """
        meeting = self._meeting_repo.get_by_id(meeting_id)
        if meeting is None:
            raise MeetingNotFoundError(
                f"Meeting '{meeting_id}' not found.  "
                "Ingest it first via POST /api/v1/meetings before extracting."
            )

        logger.info("ExtractionService: starting extraction for meeting=%s", meeting_id)

        # Provider raises ExtractionError subclasses on failure — let them
        # propagate to the API layer which maps them to HTTP status codes.
        result = self._provider.extract(
            transcript=meeting.transcript,
            meeting_id=meeting_id,
        )
        result = result.model_copy(update={"source_revision": meeting.source_revision})
        result = self._apply_grounding_policy(result, meeting.transcript)

        # A stale worker that lost its lease must not overwrite extraction
        # derived from a newer source revision with older state.
        if self._ownership_checker is not None:
            self._ownership_checker()
        existing = self._extraction_repo.get_by_meeting_id(meeting_id)
        if existing is not None and int(result.source_revision) < int(existing.source_revision):
            from app.repositories.background_job_repository import StaleJobOwnershipError

            raise StaleJobOwnershipError(
                f"stale extraction write rejected for {meeting_id}: "
                f"incoming revision {result.source_revision} < durable revision {existing.source_revision}"
            )
        self._extraction_repo.save(result)
        logger.info(
            "ExtractionService: saved extraction result for meeting=%s", meeting_id
        )
        return result

    def get_extraction_result(self, meeting_id: str) -> Optional[ExtractionResult]:
        """Return the most recent extraction result for a meeting, or None."""
        return self._extraction_repo.get_by_meeting_id(meeting_id)
