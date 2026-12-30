"""Human-in-the-Loop fact review workflow (Stage 51).

The service owns the review state machine over the *actual* stored
extraction facts.  It never modifies the extraction record: the original
machine output and its Stage 37 evidence provenance are preserved, and a
review decision is recorded beside them.

State machine
-------------
    proposed  --confirm-->  confirmed
    proposed  --reject-->   rejected
    proposed  --edit-->     edited
    confirmed --edit-->     edited
    edited    --confirm-->  confirmed
    edited    --reject-->   rejected
    rejected  --confirm-->  confirmed      (a reviewer may reverse a rejection)
    rejected  --edit-->     <refused>      (a rejected fact cannot be edited)
    confirmed --confirm-->  confirmed     (no-op: no new revision)
    rejected  --reject-->   rejected       (no-op: no new revision)

The two no-op rows are the idempotence rule: repeating the same decision
does not append a duplicate revision and does not change the state.

Any other transition request is rejected with
:class:`InvalidReviewTransitionError`.

Facts, identities and immutability
----------------------------------
- A fact's identity is derived from the stored extraction content
  (:func:`app.models.review.compute_fact_id`), so it is stable across
  repeated reads of the same stored extraction.
- The review API can change the *structured fields* of a fact only
  (description, and owner/deadline/severity where the fact type has them).
  The evidence excerpt, its offsets, the grounding verdict, the match type,
  the match score and the speaker are never writable.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from app.models.extraction import Evidence, ExtractionResult
from app.models.review import (
    EDITABLE_FIELDS,
    FACT_VALUE_FIELDS,
    ReviewAction,
    ReviewRevision,
    ReviewState,
    ReviewStatus,
    compute_fact_id,
)
from app.repositories.extraction_repository import AbstractExtractionRepository
from app.repositories.review_repository import (
    AbstractFactReviewRepository,
    StaleReviewWriteError,
)

logger = logging.getLogger(__name__)


class FactReviewError(Exception):
    """Base class for review errors (mapped to HTTP by the API layer)."""


class FactNotFoundError(FactReviewError):
    """The requested fact does not exist in the caller's scope."""


class InvalidReviewTransitionError(FactReviewError):
    """The requested review action is not allowed from the current status."""


class InvalidFactPatchError(FactReviewError):
    """The submitted edit contains an unknown, immutable or invalid field."""


class ReviewConflictError(FactReviewError):
    """The fact changed since it was read; the write was rejected."""


class FactNotFound(FactReviewError):
    """Alias kept for readability at call sites."""


def _assert_expected_version(
    state: ReviewState, expected_revision_version: Optional[int]
) -> None:
    """Refuse a decision that was made against a version nobody read.

    Client-version concurrency (Stage 53B audit follow-up): a client that
    loads a fact is shown its ``revision_version``; a decision request
    carries the version it was shown.  When the durable fact has since
    moved on (another reviewer confirmed, rejected or edited it), the
    decision is refused *before* the state machine runs — an "already
    confirmed" idempotent no-op must not swallow a stale write, and a
    stale confirmation must never reverse a newer rejection.  The
    repository's compare-and-write (``apply_review`` with the version the
    service read) remains the second guard against a race after this
    comparison.  ``None`` opts out explicitly for callers that manage
    concurrency themselves (service-level use is not the HTTP contract;
    the API always supplies the version).
    """
    if expected_revision_version is None:
        return
    if expected_revision_version != state.revision_version:
        raise ReviewConflictError(
            f"stale write for fact '{state.fact_id}': the request expected "
            f"revision version {expected_revision_version} but the fact is "
            f"at version {state.revision_version}"
        )


# ---------------------------------------------------------------------------
# Field validation
# ---------------------------------------------------------------------------

def _validate_patch_value(field: str, value: Any) -> Any:
    """Validate one submitted field value against the fact schema."""
    if field == "description":
        if not isinstance(value, str) or not value.strip():
            raise InvalidFactPatchError("description must be a non-empty string")
        return value.strip()
    if field in ("owner", "deadline", "severity"):
        if value is None:
            return None
        if not isinstance(value, str):
            raise InvalidFactPatchError(f"{field} must be a string or null")
        cleaned = value.strip()
        return cleaned or None
    raise InvalidFactPatchError(f"field '{field}' cannot be edited")


# ---------------------------------------------------------------------------
# Extraction introspection
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ExtractedFact:
    """One fact read out of a stored extraction result."""

    fact_type: str
    description: str
    evidence: Evidence
    owner: Optional[str] = None
    deadline: Optional[str] = None
    severity: Optional[str] = None

    def values(self) -> dict[str, Any]:
        return {
            field: getattr(self, field)
            for field in FACT_VALUE_FIELDS[self.fact_type]
        }


def iter_extracted_facts(result: ExtractionResult) -> list[ExtractedFact]:
    """Return every fact of a stored extraction result, in a stable order."""
    facts: list[ExtractedFact] = []
    for fact_type, items in (
        ("issue", result.issues),
        ("task", result.tasks),
        ("decision", result.decisions),
        ("risk", result.risks),
    ):
        for item in items:
            facts.append(
                ExtractedFact(
                    fact_type=fact_type,
                    description=item.description,
                    evidence=item.evidence,
                    owner=getattr(item, "owner", None),
                    deadline=getattr(item, "deadline", None),
                    severity=getattr(item, "severity", None),
                )
            )
    return facts


def _fact_id_for(
    fact: ExtractedFact, organisation_id: str, meeting_id: str, occurrence: int
) -> str:
    return compute_fact_id(
        organisation_id=organisation_id,
        meeting_id=meeting_id,
        fact_type=fact.fact_type,
        description=fact.description,
        evidence_excerpt=fact.evidence.source_text,
        evidence_start=fact.evidence.transcript_start,
        evidence_end=fact.evidence.transcript_end,
        occurrence=occurrence,
    )


def _occurrence_index(
    fact: ExtractedFact, organisation_id: str, meeting_id: str, seen: dict[str, int]
) -> int:
    """Count identical siblings so byte-identical facts get distinct IDs."""
    key = _fact_id_for(fact, organisation_id, meeting_id, 0)
    index = seen.get(key, 0)
    seen[key] = index + 1
    return index


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------

@dataclass
class BulkReviewResult:
    """The outcome of a bulk review operation."""

    affected: int = 0
    fact_ids: list[str] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)
    revisions: list[ReviewRevision] = field(default_factory=list)


class FactReviewService:
    """The authoritative review workflow over stored extraction facts."""

    def __init__(
        self,
        review_repository: AbstractFactReviewRepository,
        extraction_repository: AbstractExtractionRepository,
        *,
        clock=None,
        on_decision=None,
    ) -> None:
        """
        Parameters
        ----------
        review_repository:
            Storage for the current review state and its revision history.
        extraction_repository:
            Storage for the stored extraction results.
        clock:
            Callable returning the current time (injectable for tests).
        on_decision:
            Optional callable ``(meeting_id, fact_ids)`` invoked **after** a
            decision has been durably committed (Stage 53B).  It is the
            integration point for derived data — the semantic index
            reconciliation — and it never decides whether a fact is
            eligible.  A no-op decision (confirming an already-confirmed
            fact) does not invoke it, and a hook that fails never rolls the
            committed decision back.
        """
        self._reviews = review_repository
        self._extractions = extraction_repository
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._on_decision = on_decision

    # -- helpers ----------------------------------------------------------

    def _now(self) -> datetime:
        return self._clock()

    def _extraction_for(self, meeting_id: str) -> Optional[ExtractionResult]:
        return self._extractions.get_by_meeting_id(meeting_id)

    def ensure_states(self, meeting_id: str) -> list[ReviewState]:
        """Materialise the review state of every fact of a meeting.

        Facts that already have a state keep it.  Facts without one are
        created as ``proposed`` — the machine's suggestion, with no human
        decision attached.  The operation is idempotent.
        """
        return self._states_of(meeting_id, materialise=True)

    def derive_states(self, meeting_id: str) -> list[ReviewState]:
        """Return every fact's review state as a projection, without writing.

        A **read**: facts that already have a persisted state are returned
        exactly as stored; facts without one are derived in memory as
        ``proposed`` and are **not** written — no review row, no proposal
        revision, no revision-version change, ever.  A caller that only
        reads (an adapter, a report) uses this; a caller that manages the
        review workflow uses :meth:`ensure_states`, which is the only
        path that materialises.

        A derived fact carries exactly what :meth:`ensure_states` would
        persist if it ran next: the same fact identity, the same
        ``proposed`` status and values, the same evidence and grounding
        fields, ``revision_version=1``.  Its timestamps describe when the
        projection was computed and are never stored.
        """
        return self._states_of(meeting_id, materialise=False)

    def _states_of(self, meeting_id: str, *, materialise: bool) -> list[ReviewState]:
        """The one traversal both the materialising and the derived read use."""
        result = self._extraction_for(meeting_id)
        if result is None:
            return []
        now = self._now()
        seen: dict[str, int] = {}
        states: list[ReviewState] = []
        for fact in iter_extracted_facts(result):
            fact_id = _fact_id_for(
                fact,
                result.organisation_id,
                meeting_id,
                _occurrence_index(fact, result.organisation_id, meeting_id, seen),
            )
            existing = self._reviews.get_state(fact_id)
            if existing is not None:
                states.append(existing)
                continue
            state = self._proposal_state(fact, fact_id, result, meeting_id, now)
            if materialise:
                revision = ReviewRevision(
                    revision_id=str(uuid.uuid4()),
                    fact_id=fact_id,
                    meeting_id=meeting_id,
                    organisation_id=result.organisation_id,
                    fact_type=fact.fact_type,
                    sequence=1,
                    action=ReviewAction.PROPOSED,
                    resulting_status=ReviewStatus.PROPOSED,
                    reviewer_user_id=None,
                    reviewed_at=now,
                    reason=None,
                    previous_values={},
                    resulting_values=fact.values(),
                    evidence_start=fact.evidence.transcript_start,
                    evidence_end=fact.evidence.transcript_end,
                    source_revision=int(result.source_revision or 1),
                    created_at=now,
                )
                try:
                    self._reviews.apply_review(state, revision, expected_version=0)
                except StaleReviewWriteError:
                    # Another reader materialised the same proposed fact
                    # between our get_state and apply_review; that write is
                    # authoritative and idempotent materialisation succeeds.
                    concurrent = self._reviews.get_state(fact_id)
                    if concurrent is None:
                        raise
                    state = concurrent
            states.append(state)
        return states

    def _proposal_state(
        self,
        fact: ExtractedFact,
        fact_id: str,
        result: ExtractionResult,
        meeting_id: str,
        now: datetime,
    ) -> ReviewState:
        """Build the in-memory ``proposed`` state of a not-yet-reviewed fact.

        Shared by :meth:`ensure_states` (which then persists it) and
        :meth:`derive_states` (which returns it as a projection), so both
        paths can never drift apart on identity, values or provenance.
        """
        return ReviewState(
            fact_id=fact_id,
            meeting_id=meeting_id,
            organisation_id=result.organisation_id,
            fact_type=fact.fact_type,
            status=ReviewStatus.PROPOSED,
            effective_values=fact.values(),
            original_values=fact.values(),
            evidence_excerpt=fact.evidence.source_text,
            evidence_start=fact.evidence.transcript_start,
            evidence_end=fact.evidence.transcript_end,
            match_type=fact.evidence.match_type,
            match_score=fact.evidence.match_score,
            speaker=fact.evidence.speaker,
            grounded=fact.evidence.grounded,
            legacy=False,
            source_revision=int(result.source_revision or 1),
            revision_version=1,
            created_at=now,
            updated_at=now,
        )

    def _state_for(self, fact_id: str) -> ReviewState:
        state = self._reviews.get_state(fact_id)
        if state is None:
            raise FactNotFoundError(f"fact '{fact_id}' was not found")
        return state

    def _next_revision(
        self,
        state: ReviewState,
        action: ReviewAction,
        resulting_status: ReviewStatus,
        reviewer_user_id: Optional[str],
        reason: Optional[str],
        previous_values: dict[str, Any],
        resulting_values: dict[str, Any],
    ) -> ReviewRevision:
        now = self._now()
        return ReviewRevision(
            revision_id=str(uuid.uuid4()),
            fact_id=state.fact_id,
            meeting_id=state.meeting_id,
            organisation_id=state.organisation_id,
            fact_type=state.fact_type,
            sequence=state.revision_version + 1,
            action=action,
            resulting_status=resulting_status,
            reviewer_user_id=reviewer_user_id,
            reviewed_at=now,
            reason=reason,
            previous_values=previous_values,
            resulting_values=resulting_values,
            evidence_start=state.evidence_start,
            evidence_end=state.evidence_end,
            source_revision=state.source_revision,
            created_at=now,
        )

    def _commit(
        self,
        state: ReviewState,
        new_status: ReviewStatus,
        new_values: dict[str, Any],
        action: ReviewAction,
        reviewer_user_id: Optional[str],
        reason: Optional[str],
        notify: bool = True,
    ) -> ReviewState:
        now = self._now()
        previous_values = dict(state.effective_values)
        revision = self._next_revision(
            state=state,
            action=action,
            resulting_status=new_status,
            reviewer_user_id=reviewer_user_id,
            reason=reason,
            previous_values=previous_values,
            resulting_values=dict(new_values),
        )
        updated = state.model_copy(
            update={
                "status": new_status,
                "effective_values": dict(new_values),
                "reviewer_user_id": reviewer_user_id,
                "reviewed_at": now,
                "reason": reason,
                "revision_version": state.revision_version + 1,
                "updated_at": now,
            }
        )
        try:
            self._reviews.apply_review(
                updated, revision, expected_version=state.revision_version
            )
        except StaleReviewWriteError as exc:
            raise ReviewConflictError(str(exc)) from exc
        if notify:
            # Only after the durable write succeeded: a stale or failed
            # write must never reach a derived store.
            self._notify_decision(updated.meeting_id, [updated.fact_id])
        return updated

    def _notify_decision(self, meeting_id: str, fact_ids: list[str]) -> None:
        """Tell the integration boundary that a decision was committed.

        The hook is best-effort by design: the review decision is already
        durable, and a failing integration (for example a failed index
        reconciliation) must never be reported as a rolled-back review.
        """
        if self._on_decision is None:
            return
        try:
            self._on_decision(meeting_id, list(fact_ids))
        except Exception as exc:  # a committed decision is never undone
            logger.warning(
                "review decision hook failed for meeting %s: %s",
                meeting_id,
                type(exc).__name__,
            )

    # -- reads ------------------------------------------------------------

    def list_reviewable_facts(
        self,
        meeting_id: str,
        *,
        status: Optional[str] = None,
        fact_type: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ReviewState]:
        """List the reviewable facts of a meeting."""
        self.ensure_states(meeting_id)
        return self._reviews.list_states(
            meeting_id=meeting_id,
            status=status,
            fact_type=fact_type,
            limit=limit,
            offset=offset,
        )

    def count_reviewable_facts(
        self,
        meeting_id: str,
        *,
        status: Optional[str] = None,
        fact_type: Optional[str] = None,
    ) -> int:
        """Return exact count without materialising or listing fact states."""
        count_method = getattr(self._reviews, "count_states", None)
        if callable(count_method):
            return int(count_method(
                meeting_id=meeting_id,
                status=status,
                fact_type=fact_type,
            ))
        return len(self.ensure_states(meeting_id))

    def get_fact(self, fact_id: str) -> ReviewState:
        """Return one fact's review state."""
        return self._state_for(fact_id)

    def get_history(self, fact_id: str) -> list[ReviewRevision]:
        """Return one fact's append-only revision history, oldest first."""
        self._state_for(fact_id)
        return sorted(
            self._reviews.list_revisions(fact_id), key=lambda revision: revision.sequence
        )

    def get_revision(self, revision_id: str) -> Optional[ReviewRevision]:
        return self._reviews.get_revision(revision_id)

    # -- decisions --------------------------------------------------------

    def confirm(
        self,
        fact_id: str,
        reviewer_user_id: Optional[str],
        reason: Optional[str] = None,
        *,
        expected_revision_version: Optional[int] = None,
    ) -> ReviewState:
        """Confirm a fact, or record a rejection reversal.

        ``expected_revision_version`` is the version the caller read; when
        supplied and no longer current, the decision is refused with
        :class:`ReviewConflictError` and the fact stays untouched.
        """
        return self._confirm(
            fact_id,
            reviewer_user_id,
            reason,
            expected_revision_version=expected_revision_version,
        )

    def _confirm(
        self,
        fact_id: str,
        reviewer_user_id: Optional[str],
        reason: Optional[str] = None,
        notify: bool = True,
        *,
        expected_revision_version: Optional[int] = None,
    ) -> ReviewState:
        """Confirm a fact; ``notify`` controls the post-commit hook."""
        state = self._state_for(fact_id)
        # The version gate runs before the idempotence shortcut below, so a
        # stale client can never ride a no-op past a concurrent decision.
        _assert_expected_version(state, expected_revision_version)
        if state.status == ReviewStatus.CONFIRMED:
            # Idempotent: no duplicate revision, no state change.
            return state
        if state.status == ReviewStatus.REJECTED:
            return self._commit(
                state,
                ReviewStatus.CONFIRMED,
                dict(state.effective_values),
                ReviewAction.CONFIRMED,
                reviewer_user_id,
                reason,
                notify=notify,
            )
        if state.status in (ReviewStatus.PROPOSED, ReviewStatus.EDITED):
            return self._commit(
                state,
                ReviewStatus.CONFIRMED,
                dict(state.effective_values),
                ReviewAction.CONFIRMED,
                reviewer_user_id,
                reason,
                notify=notify,
            )
        raise InvalidReviewTransitionError(
            f"cannot confirm a fact in status '{state.status.value}'"
        )

    def reject(
        self,
        fact_id: str,
        reviewer_user_id: Optional[str],
        reason: Optional[str] = None,
        *,
        expected_revision_version: Optional[int] = None,
    ) -> ReviewState:
        """Reject a fact.

        ``expected_revision_version`` is the version the caller read; when
        supplied and no longer current, the decision is refused with
        :class:`ReviewConflictError` — a stale confirmation can never
        reverse a newer rejection this way, and vice versa.
        """
        state = self._state_for(fact_id)
        _assert_expected_version(state, expected_revision_version)
        if state.status == ReviewStatus.REJECTED:
            # Idempotent: no duplicate revision, no state change.
            return state
        return self._commit(
            state,
            ReviewStatus.REJECTED,
            dict(state.effective_values),
            ReviewAction.REJECTED,
            reviewer_user_id,
            reason,
        )

    def edit(
        self,
        fact_id: str,
        reviewer_user_id: Optional[str],
        patch: dict[str, Any],
        reason: Optional[str] = None,
        *,
        expected_revision_version: Optional[int] = None,
    ) -> ReviewState:
        """Correct the permitted structured fields of a fact.

        ``expected_revision_version`` is the version the caller read; when
        supplied and no longer current, the edit is refused with
        :class:`ReviewConflictError` so a stale edit can never overwrite a
        newer owner, deadline or description.
        """
        state = self._state_for(fact_id)
        _assert_expected_version(state, expected_revision_version)
        if state.status == ReviewStatus.REJECTED:
            raise InvalidReviewTransitionError(
                "cannot edit a rejected fact; confirm it first"
            )
        if not patch:
            raise InvalidFactPatchError("no fields to edit were supplied")
        allowed = EDITABLE_FIELDS.get(state.fact_type, ())
        for name, _value in patch.items():
            if name in ("evidence", "evidence_excerpt", "transcript_start",
                        "transcript_end", "match_type", "match_score", "speaker",
                        "grounded", "source_text"):
                raise InvalidFactPatchError(
                    f"field '{name}' is evidence or provenance and cannot be edited"
                )
            if name not in allowed:
                raise InvalidFactPatchError(
                    f"field '{name}' cannot be edited for a {state.fact_type} fact; "
                    f"editable fields are {list(allowed)}"
                )
        new_values = dict(state.effective_values)
        for name, value in patch.items():
            new_values[name] = _validate_patch_value(name, value)
        return self._commit(
            state,
            ReviewStatus.EDITED,
            new_values,
            ReviewAction.EDITED,
            reviewer_user_id,
            reason,
        )

    def bulk_confirm(
        self,
        fact_ids: list[str],
        reviewer_user_id: Optional[str],
        reason: Optional[str] = None,
        *,
        expected_versions: Optional[dict[str, int]] = None,
        meeting_id: Optional[str] = None,
    ) -> BulkReviewResult:
        """Confirm a set of facts.

        Every identifier must exist and be eligible.  Ineligible or unknown
        identifiers are reported explicitly and are **not** silently skipped:
        the operation reports what it did and what it could not do.

        ``expected_versions`` (Stage 53B audit follow-up) carries the
        revision version each selected fact showed the reviewer, by fact
        id.  When supplied, a fact without a version for it is skipped
        explicitly, and a fact whose current version differs from the
        expected one is skipped with the stale-write reason — a stale
        selection is never silently confirmed, so one reviewer's refresh
        cannot bulldoze another reviewer's newer decision.
        """
        result = BulkReviewResult()
        seen: set[str] = set()
        # Facts that actually changed, grouped by meeting.  Skipped facts
        # are never included: an unchanged fact must not be reconciled as
        # though it had changed.
        changed: dict[str, list[str]] = {}
        for fact_id in fact_ids:
            if fact_id in seen:
                result.skipped.append(
                    {"fact_id": fact_id, "reason": "duplicate identifier in request"}
                )
                continue
            seen.add(fact_id)
            try:
                state = self._state_for(fact_id)
            except FactNotFoundError:
                result.skipped.append(
                    {"fact_id": fact_id, "reason": "fact was not found"}
                )
                continue
            if expected_versions is not None:
                expected = expected_versions.get(fact_id)
                if expected is None:
                    result.skipped.append(
                        {
                            "fact_id": fact_id,
                            "reason": (
                                "no expected revision version was supplied "
                                "for this fact"
                            ),
                        }
                    )
                    continue
                try:
                    _assert_expected_version(state, expected)
                except ReviewConflictError as exc:
                    result.skipped.append({"fact_id": fact_id, "reason": str(exc)})
                    continue
            if meeting_id is not None and state.meeting_id != meeting_id:
                result.skipped.append(
                    {
                        "fact_id": fact_id,
                        "reason": "fact does not belong to this meeting",
                    }
                )
                continue
            if state.status == ReviewStatus.CONFIRMED:
                result.skipped.append(
                    {"fact_id": fact_id, "reason": "already confirmed"}
                )
                continue
            try:
                updated = self._confirm(
                    fact_id, reviewer_user_id, reason, notify=False
                )
            except (InvalidReviewTransitionError, ReviewConflictError) as exc:
                result.skipped.append({"fact_id": fact_id, "reason": str(exc)})
                continue
            result.affected += 1
            result.fact_ids.append(fact_id)
            result.revisions.append(
                self._reviews.list_revisions(fact_id)[-1]
            )
            changed.setdefault(updated.meeting_id, []).append(fact_id)
            _ = updated
        # One notification per meeting, carrying only the changed facts.
        for meeting_id, changed_ids in changed.items():
            self._notify_decision(meeting_id, changed_ids)
        return result
