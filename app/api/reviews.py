"""Fact review API router (Stage 51).

HTTP concerns only: routing, request parsing, response serialisation and
error translation.  All review logic lives in ``FactReviewService``.

Every endpoint is organisation-scoped through the shared tenant-scoped
repositories, and every mutating endpoint requires the ``FACT_REVIEW``
permission.  Hiding a control in a client is not authorisation, so the
check happens here, at the API boundary.
"""

from __future__ import annotations

import logging

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.api.auth import Authorisation, get_request_context
from app.auth.models import Permission
from app.core.config import settings
from app.models.review import ReviewRevision, ReviewState
from app.persistence.sqlite_store import SQLiteSourceStore
from app.persistence.source_backend import build_sqlite_source_store
from app.repositories.review_repository import (
    AbstractFactReviewRepository,
    InMemoryFactReviewRepository,
)
from app.repositories.sqlite_review_repository import SQLiteFactReviewRepository
from app.schemas.review import (
    ReviewActionResponse,
    ReviewBulkConfirmRequest,
    ReviewBulkConfirmResponse,
    ReviewConfirmRequest,
    ReviewEditRequest,
    ReviewFactDetailSchema,
    ReviewFactSchema,
    ReviewListResponse,
    ReviewRejectRequest,
    ReviewRevisionSchema,
)
from app.services.review_service import (
    FactNotFoundError,
    FactReviewService,
    InvalidFactPatchError,
    InvalidReviewTransitionError,
    ReviewConflictError,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/reviews", tags=["Fact review"])


# ---------------------------------------------------------------------------
# Shared repository singletons
# ---------------------------------------------------------------------------

_source_store: SQLiteSourceStore | None = None
if settings.source_repository_backend.lower() == "database":
    _source_store = build_sqlite_source_store()
    _review_repository: AbstractFactReviewRepository = SQLiteFactReviewRepository(
        _source_store
    )
else:
    _review_repository = InMemoryFactReviewRepository()


def get_review_repository() -> AbstractFactReviewRepository:
    """Return the shared fact review repository singleton.

    The tenant-scoped view of this repository is what request handlers
    receive, so the scope always wins over any caller-supplied filter.
    """
    return _review_repository


# ---------------------------------------------------------------------------
# Dependency injection
# ---------------------------------------------------------------------------

def get_review_service(
    ctx: Authorisation = Depends(get_request_context),
) -> FactReviewService:
    """FastAPI dependency providing a tenant-scoped review service."""
    return FactReviewService(
        review_repository=ctx.repos.reviews,
        extraction_repository=ctx.repos.extractions,
    )


def require_fact_review(
    ctx: Authorisation = Depends(get_request_context),
) -> Authorisation:
    """Dependency gating a review endpoint on the FACT_REVIEW permission."""
    if ctx.anonymous:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="authentication required",
        )
    if not _has_review_permission(ctx):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"role '{ctx.role.value if ctx.role else None}' lacks permission "
                f"'{Permission.FACT_REVIEW.value}'"
            ),
        )
    return ctx


def _has_review_permission(ctx: Authorisation) -> bool:
    from app.auth.models import has_permission

    return has_permission(ctx.role, Permission.FACT_REVIEW)


# ---------------------------------------------------------------------------
# Serialisation
# ---------------------------------------------------------------------------

def _fact_to_schema(state: ReviewState) -> ReviewFactSchema:
    return ReviewFactSchema(
        fact_id=state.fact_id,
        meeting_id=state.meeting_id,
        fact_type=state.fact_type,
        status=state.status,
        values=dict(state.effective_values),
        original_values=dict(state.original_values),
        evidence_excerpt=state.evidence_excerpt,
        transcript_start=state.evidence_start,
        transcript_end=state.evidence_end,
        match_type=state.match_type,
        match_score=state.match_score,
        speaker=state.speaker,
        grounded=state.grounded,
        legacy=state.legacy,
        reviewer_user_id=state.reviewer_user_id,
        reviewed_at=state.reviewed_at,
        reason=state.reason,
        revision_version=state.revision_version,
        source_revision=state.source_revision,
    )


def _revision_to_schema(revision: ReviewRevision) -> ReviewRevisionSchema:
    return ReviewRevisionSchema(
        revision_id=revision.revision_id,
        fact_id=revision.fact_id,
        sequence=revision.sequence,
        action=revision.action,
        resulting_status=revision.resulting_status,
        reviewer_user_id=revision.reviewer_user_id,
        reviewed_at=revision.reviewed_at,
        reason=revision.reason,
        previous_values=dict(revision.previous_values),
        resulting_values=dict(revision.resulting_values),
    )


def _translate(exc: Exception) -> HTTPException:
    if isinstance(exc, FactNotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        )
    if isinstance(exc, ReviewConflictError):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        )
    if isinstance(exc, (InvalidReviewTransitionError, InvalidFactPatchError)):
        return HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        )
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="review failed"
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get(
    "/meetings/{meeting_id}/facts",
    response_model=ReviewListResponse,
    summary="List reviewable facts for a meeting",
    description=(
        "Return the extracted facts of a meeting with their current review "
        "status.  Facts nobody has reviewed yet are reported as 'proposed'."
    ),
)
def list_reviewable_facts(
    meeting_id: str,
    status_filter: Optional[str] = Query(
        default=None,
        alias="status",
        description="Filter by review status.",
    ),
    fact_type: Optional[str] = Query(
        default=None, description="Filter by fact type."
    ),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: Authorisation = Depends(get_request_context),
    service: FactReviewService = Depends(get_review_service),
) -> ReviewListResponse:
    states = service.list_reviewable_facts(
        meeting_id,
        status=status_filter,
        fact_type=fact_type,
        limit=limit,
        offset=offset,
    )
    total = len(
        service.list_reviewable_facts(
            meeting_id,
            status=status_filter,
            fact_type=fact_type,
            limit=10_000,
            offset=0,
        )
    )
    _ = ctx
    return ReviewListResponse(
        meeting_id=meeting_id,
        facts=[_fact_to_schema(state) for state in states],
        returned_count=len(states),
        total_count=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/facts/{fact_id}",
    response_model=ReviewFactDetailSchema,
    summary="Get a fact's review detail and history",
)
def get_review_detail(
    fact_id: str,
    service: FactReviewService = Depends(get_review_service),
) -> ReviewFactDetailSchema:
    try:
        state = service.get_fact(fact_id)
        history = service.get_history(fact_id)
    except FactNotFoundError as exc:
        raise _translate(exc) from exc
    detail = _fact_to_schema(state).model_dump()
    return ReviewFactDetailSchema(
        **detail, history=[_revision_to_schema(revision) for revision in history]
    )


@router.post(
    "/facts/{fact_id}/confirm",
    response_model=ReviewActionResponse,
    summary="Confirm an extracted fact",
    description=(
        "Confirm that the fact is true.  The original extraction and its "
        "evidence are never modified.  Confirming an already-confirmed fact "
        "is a no-op and records no new revision."
    ),
)
def confirm_fact(
    fact_id: str,
    payload: ReviewConfirmRequest | None = None,
    ctx: Authorisation = Depends(require_fact_review),
    service: FactReviewService = Depends(get_review_service),
) -> ReviewActionResponse:
    reason = payload.reason if payload else None
    try:
        state = service.confirm(fact_id, ctx.user.user_id if ctx.user else None, reason)
        history = service.get_history(fact_id)
    except FactNotFoundError as exc:
        raise _translate(exc) from exc
    except (InvalidReviewTransitionError, ReviewConflictError) as exc:
        raise _translate(exc) from exc
    revision = history[-1] if history else None
    return ReviewActionResponse(
        fact=_fact_to_schema(state),
        revision=_revision_to_schema(revision) if revision else _empty_revision(),
    )


@router.post(
    "/facts/{fact_id}/reject",
    response_model=ReviewActionResponse,
    summary="Reject an extracted fact",
    description=(
        "Reject the fact.  A rejected fact is never an effective fact, under "
        "any inclusion policy.  Rejecting an already-rejected fact is a "
        "no-op and records no new revision."
    ),
)
def reject_fact(
    fact_id: str,
    payload: ReviewRejectRequest | None = None,
    ctx: Authorisation = Depends(require_fact_review),
    service: FactReviewService = Depends(get_review_service),
) -> ReviewActionResponse:
    reason = payload.reason if payload else None
    try:
        state = service.reject(fact_id, ctx.user.user_id if ctx.user else None, reason)
        history = service.get_history(fact_id)
    except FactNotFoundError as exc:
        raise _translate(exc) from exc
    except (InvalidReviewTransitionError, ReviewConflictError) as exc:
        raise _translate(exc) from exc
    revision = history[-1] if history else None
    return ReviewActionResponse(
        fact=_fact_to_schema(state),
        revision=_revision_to_schema(revision) if revision else _empty_revision(),
    )


@router.post(
    "/facts/{fact_id}/edit",
    response_model=ReviewActionResponse,
    summary="Correct an extracted fact's structured fields",
    description=(
        "Correct the description, owner, deadline or severity of a fact.  The "
        "evidence excerpt, its offsets, the grounding verdict, the match type, "
        "the match score and the speaker cannot be edited."
    ),
)
def edit_fact(
    fact_id: str,
    payload: ReviewEditRequest,
    ctx: Authorisation = Depends(require_fact_review),
    service: FactReviewService = Depends(get_review_service),
) -> ReviewActionResponse:
    # Only the fields the caller actually supplied are corrected.  An
    # explicit null clears a field; it is not the same as omitting it.
    patch = {
        name: value
        for name, value in payload.model_dump(exclude_unset=True).items()
        if name != "reason"
    }
    if not patch:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="no fields to edit were supplied",
        )
    try:
        state = service.edit(
            fact_id,
            ctx.user.user_id if ctx.user else None,
            patch,
            payload.reason,
        )
        history = service.get_history(fact_id)
    except FactNotFoundError as exc:
        raise _translate(exc) from exc
    except (InvalidReviewTransitionError, InvalidFactPatchError) as exc:
        raise _translate(exc) from exc
    except ReviewConflictError as exc:
        raise _translate(exc) from exc
    revision = history[-1] if history else None
    return ReviewActionResponse(
        fact=_fact_to_schema(state),
        revision=_revision_to_schema(revision) if revision else _empty_revision(),
    )


@router.post(
    "/meetings/{meeting_id}/confirm",
    response_model=ReviewBulkConfirmResponse,
    summary="Confirm several facts at once",
    description=(
        "Confirm a set of facts.  Identifiers that do not exist or are not "
        "eligible are reported explicitly rather than silently skipped."
    ),
)
def bulk_confirm_facts(
    meeting_id: str,
    payload: ReviewBulkConfirmRequest,
    ctx: Authorisation = Depends(require_fact_review),
    service: FactReviewService = Depends(get_review_service),
) -> ReviewBulkConfirmResponse:
    service.list_reviewable_facts(meeting_id, limit=1)
    try:
        result = service.bulk_confirm(
            payload.fact_ids, ctx.user.user_id if ctx.user else None, payload.reason
        )
    except ReviewConflictError as exc:
        raise _translate(exc) from exc
    return ReviewBulkConfirmResponse(
        affected=result.affected,
        fact_ids=result.fact_ids,
        skipped=result.skipped,
    )


def _empty_revision() -> ReviewRevisionSchema:
    from datetime import datetime, timezone

    from app.models.review import ReviewAction, ReviewStatus

    return ReviewRevisionSchema(
        revision_id="",
        fact_id="",
        sequence=0,
        action=ReviewAction.PROPOSED,
        resulting_status=ReviewStatus.PROPOSED,
        reviewed_at=datetime.now(tz=timezone.utc),
    )
