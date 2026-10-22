"""Pydantic schemas for the fact review API (Stage 51).

The public contract of the Human-in-the-Loop workflow.  These schemas are
additive: no existing response shape changes, and the review API adds new
endpoints rather than altering the extraction endpoint.
"""

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from app.models.review import ReviewAction, ReviewStatus


class ReviewFactSchema(BaseModel):
    """One reviewable extracted fact."""

    fact_id: str = Field(..., description="Stable identity of the fact.")
    meeting_id: str = Field(..., description="Meeting the fact belongs to.")
    fact_type: str = Field(..., description="issue, task, decision or risk.")
    status: ReviewStatus = Field(..., description="Current review status.")
    values: dict = Field(
        default_factory=dict,
        description="The current structured values of the fact.",
    )
    original_values: dict = Field(
        default_factory=dict,
        description="The machine-extracted values, preserved unchanged.",
    )
    evidence_excerpt: str = Field(
        default="", description="The original evidence excerpt (immutable)."
    )
    transcript_start: Optional[int] = Field(
        default=None, description="Evidence span in the original transcript."
    )
    transcript_end: Optional[int] = Field(
        default=None, description="Evidence span in the original transcript."
    )
    match_type: Optional[str] = Field(
        default=None, description="Stage 37 grounding match type."
    )
    match_score: Optional[float] = Field(
        default=None, description="Stage 37 grounding match score."
    )
    speaker: Optional[str] = Field(
        default=None, description="Stage 37 detected speaker."
    )
    grounded: bool = Field(
        default=False,
        description="Stage 37 grounding verdict. Never changed by review.",
    )
    legacy: bool = Field(
        default=False,
        description=(
            "True when the record predates the review workflow: it carries no "
            "human decision."
        ),
    )
    reviewer_user_id: Optional[str] = Field(
        default=None, description="User who made the last decision."
    )
    reviewed_at: Optional[datetime] = Field(
        default=None, description="When the last decision was made."
    )
    reason: Optional[str] = Field(
        default=None, description="Reason given with the last decision."
    )
    revision_version: int = Field(
        ..., ge=1, description="Current revision number of the fact."
    )
    source_revision: int = Field(
        ..., ge=1, description="Meeting source revision the fact came from."
    )


class ReviewRevisionSchema(BaseModel):
    """One entry in a fact's append-only review history."""

    revision_id: str = Field(..., description="Unique revision identifier.")
    fact_id: str = Field(..., description="The reviewed fact.")
    sequence: int = Field(..., ge=1, description="Per-fact revision number.")
    action: ReviewAction = Field(..., description="The recorded decision.")
    resulting_status: ReviewStatus = Field(
        ..., description="The review state after this revision."
    )
    reviewer_user_id: Optional[str] = Field(
        default=None, description="The reviewing user, null for the proposal."
    )
    reviewed_at: datetime = Field(..., description="When the decision was made.")
    reason: Optional[str] = Field(
        default=None, description="Optional reviewer explanation."
    )
    previous_values: dict = Field(
        default_factory=dict, description="Values before this revision."
    )
    resulting_values: dict = Field(
        default_factory=dict, description="Values after this revision."
    )


class ReviewFactDetailSchema(ReviewFactSchema):
    """A fact with its complete revision history."""

    history: list[ReviewRevisionSchema] = Field(
        default_factory=list, description="Append-only history, oldest first."
    )


class ReviewListResponse(BaseModel):
    """Response body for listing reviewable facts."""

    meeting_id: str = Field(..., description="Meeting the facts belong to.")
    facts: list[ReviewFactSchema] = Field(default_factory=list)
    returned_count: int = Field(..., ge=0, description="Facts returned.")
    total_count: int = Field(..., ge=0, description="Facts matching the filter.")
    limit: int = Field(..., ge=1, description="Maximum facts requested.")
    offset: int = Field(..., ge=0, description="Facts skipped before the page.")


class ReviewConfirmRequest(BaseModel):
    """Request body for confirming a fact."""

    reason: Optional[str] = Field(
        default=None, max_length=500, description="Optional reviewer reason."
    )


class ReviewRejectRequest(BaseModel):
    """Request body for rejecting a fact."""

    reason: Optional[str] = Field(
        default=None, max_length=500, description="Optional reviewer reason."
    )


class ReviewEditRequest(BaseModel):
    """Request body for correcting a fact's structured fields.

    Only the fields the fact type supports may be supplied.  Evidence and
    provenance are not editable: unknown fields are rejected outright.
    """

    model_config = ConfigDict(extra="forbid")

    description: Optional[str] = Field(
        default=None, description="Corrected description."
    )
    owner: Optional[str] = Field(
        default=None, description="Corrected owner, or null to clear it."
    )
    deadline: Optional[str] = Field(
        default=None, description="Corrected deadline, or null to clear it."
    )
    severity: Optional[str] = Field(
        default=None, description="Corrected severity, or null to clear it."
    )
    reason: Optional[str] = Field(
        default=None, max_length=500, description="Optional reviewer reason."
    )


class ReviewBulkConfirmRequest(BaseModel):
    """Request body for bulk confirmation."""

    fact_ids: list[str] = Field(
        ..., min_length=1, description="The facts to confirm."
    )
    reason: Optional[str] = Field(
        default=None, max_length=500, description="Optional reviewer reason."
    )


class ReviewBulkConfirmResponse(BaseModel):
    """Response body for a bulk confirmation."""

    affected: int = Field(..., ge=0, description="Facts confirmed.")
    fact_ids: list[str] = Field(
        default_factory=list, description="The facts that were confirmed."
    )
    skipped: list[dict] = Field(
        default_factory=list,
        description="Facts that were not confirmed, with the reason.",
    )


class ReviewActionResponse(BaseModel):
    """Response body for a single review decision."""

    fact: ReviewFactSchema = Field(..., description="The fact after the decision.")
    revision: ReviewRevisionSchema = Field(
        ..., description="The revision the decision produced."
    )


class ReviewSyncRequest(BaseModel):
    """Request body for reconciling reviewed facts with the semantic index.

    Additive endpoint (Stage 53B).  With no meeting id the whole
    organisation is reconciled, bounded by ``limit`` — never an unbounded
    per-request rebuild, and never a re-extraction.
    """

    meeting_id: Optional[str] = Field(
        default=None, description="Reconcile one meeting only."
    )
    limit: int = Field(
        default=100,
        ge=1,
        le=1000,
        description="Maximum number of meetings to reconcile.",
    )


class ReviewSyncMeetingResult(BaseModel):
    """The reconciliation outcome for one meeting."""

    meeting_id: str = Field(..., description="The meeting that was reconciled.")
    indexed: int = Field(..., ge=0, description="Facts written to the index.")
    removed: int = Field(
        ..., ge=0, description="Index records removed for ineligible facts."
    )
    failed: int = Field(..., ge=0, description="Facts that could not be indexed.")


class ReviewSyncResponse(BaseModel):
    """Response body for a reviewed-fact index reconciliation."""

    enabled: bool = Field(
        ...,
        description=(
            "Whether reviewed-fact indexing is enabled.  When it is off "
            "nothing is indexed and nothing is removed."
        ),
    )
    meetings: int = Field(..., ge=0, description="Meetings reconciled.")
    indexed: int = Field(..., ge=0, description="Facts written to the index.")
    removed: int = Field(
        ..., ge=0, description="Index records removed for ineligible facts."
    )
    failed: int = Field(..., ge=0, description="Facts that could not be indexed.")
    details: list[ReviewSyncMeetingResult] = Field(
        default_factory=list, description="Per-meeting outcome."
    )
