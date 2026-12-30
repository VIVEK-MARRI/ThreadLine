"""Human-in-the-Loop review domain models (Stage 51).

A reviewable fact is one extracted item (issue, task, decision or risk) with
its supporting evidence.  This module defines:

- the review **state** vocabulary,
- the review **action** vocabulary,
- the immutable revision record,
- the deterministic identity of a fact inside its meeting.

Design rules
------------
1. The original extraction is never modified.  A review decision is recorded
   beside it, never written over it.
2. Evidence is immutable.  A review decision can change the *structured
   fields* of a fact (description, owner, deadline, severity) but never its
   excerpt, its offsets, its grounding status, its match type, its score or
   its speaker.
3. History is append-only.  Every genuine review action appends a revision;
   nothing is ever overwritten or deleted.
4. A fact without a review decision is ``proposed``: the machine's
   suggestion, not a human statement.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field


class ReviewStatus(str, Enum):
    """The current review state of one extracted fact.

    PROPOSED
        The machine's suggestion.  No human decision has been made.  A
        record that predates the review workflow is reported as proposed
        with ``legacy=True`` — it is *not* treated as a human decision.
    CONFIRMED
        A reviewer accepted the fact as extracted.
    REJECTED
        A reviewer rejected the fact.  Rejected facts are always excluded
        from effective facts, under every inclusion policy.
    EDITED
        A reviewer corrected the fact's structured fields.  The original
        machine values remain recoverable from the revision history.
    """

    PROPOSED = "proposed"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    EDITED = "edited"


class ReviewAction(str, Enum):
    """The decision an append-only revision represents."""

    PROPOSED = "proposed"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    EDITED = "edited"


#: Fields a reviewer may correct, per fact type.  The evidence is never in
#: this set: excerpts, offsets, grounding and speaker are immutable.
EDITABLE_FIELDS: dict[str, tuple[str, ...]] = {
    "issue": ("description",),
    "task": ("description", "owner", "deadline"),
    "decision": ("description",),
    "risk": ("description", "severity"),
}

#: Every field that carries a fact's structured values, per fact type.
FACT_VALUE_FIELDS: dict[str, tuple[str, ...]] = {
    "issue": ("description",),
    "task": ("description", "owner", "deadline"),
    "decision": ("description",),
    "risk": ("description", "severity"),
}


def compute_fact_id(
    organisation_id: str,
    meeting_id: str,
    fact_type: str,
    description: str,
    evidence_excerpt: str,
    evidence_start: Optional[int],
    evidence_end: Optional[int],
    occurrence: int = 0,
) -> str:
    """Compute the stable identity of one extracted fact.

    The identity is derived from the *content* of the stored extraction
    record — its organisation, meeting, type, description and evidence span
    — so reading the same stored extraction twice always yields the same
    fact ID.  It is never a random or per-request value.

    The organisation is part of the identity because a fact belongs to
    exactly one organisation: the same content in two organisations must
    never share a fact ID, or one organisation's review decision could be
    read as another's.

    ``occurrence`` disambiguates two facts inside one extraction that are
    byte-identical (same description and same evidence).  It counts only
    identical siblings, so it does not change when unrelated facts are
    added or removed.

    Semantics on reprocessing
    -------------------------
    If a meeting is re-extracted and the resulting facts differ, their
    fact IDs differ: the new facts are new records and begin as
    ``proposed``.  A review decision is **not** carried over automatically,
    because the reviewer judged the previous content.  The old review rows
    remain as history.  A fact whose content is unchanged keeps its ID and
    its review state.
    """
    parts = [
        organisation_id,
        meeting_id,
        fact_type,
        description,
        evidence_excerpt,
        "" if evidence_start is None else str(evidence_start),
        "" if evidence_end is None else str(evidence_end),
        str(occurrence),
    ]
    # Legacy IDs joined fields with an unescaped '|', which collides when a
    # field itself contains '|'.  Preserve legacy IDs for delimiter-free
    # fields and use a length-safe JSON encoding only when a field contains
    # the delimiter, so existing review histories stay valid.
    if any("|" in part for part in parts):
        import json

        raw = "v2|" + json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    else:
        raw = "|".join(parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class ReviewRevision(BaseModel):
    """One append-only entry in a fact's review history.

    A revision records *what changed*, not the whole record.  The evidence
    excerpt is deliberately not duplicated here: it lives once on the review
    state, and the revision references the span it applied to.
    """

    revision_id: str = Field(..., description="Unique revision identifier.")
    fact_id: str = Field(..., description="The reviewed fact.")
    meeting_id: str = Field(..., description="The meeting the fact belongs to.")
    organisation_id: str = Field(..., description="Owning organisation.")
    fact_type: str = Field(..., description="issue, task, decision or risk.")
    sequence: int = Field(
        ..., ge=1, description="Per-fact revision number, starting at 1."
    )
    action: ReviewAction = Field(..., description="The decision this revision records.")
    resulting_status: ReviewStatus = Field(
        ..., description="The review state after this revision."
    )
    reviewer_user_id: Optional[str] = Field(
        default=None,
        description="The reviewing user. Null only for the automatic proposal.",
    )
    reviewed_at: datetime = Field(..., description="When the decision was made.")
    reason: Optional[str] = Field(
        default=None, description="Optional reviewer explanation."
    )
    previous_values: dict[str, Any] = Field(
        default_factory=dict,
        description="The structured values before this revision.",
    )
    resulting_values: dict[str, Any] = Field(
        default_factory=dict,
        description="The structured values after this revision.",
    )
    evidence_start: Optional[int] = Field(
        default=None, description="Evidence span the decision applied to."
    )
    evidence_end: Optional[int] = Field(
        default=None, description="Evidence span the decision applied to."
    )
    source_revision: int = Field(
        default=1, ge=1, description="Meeting source revision the fact came from."
    )
    created_at: datetime = Field(..., description="When the revision was written.")


class ReviewState(BaseModel):
    """The current review state of one fact.

    This is the *current* view: one row per fact.  The full history lives
    in the append-only revision rows.
    """

    fact_id: str = Field(..., description="Stable fact identity.")
    meeting_id: str = Field(..., description="The meeting the fact belongs to.")
    organisation_id: str = Field(..., description="Owning organisation.")
    fact_type: str = Field(..., description="issue, task, decision or risk.")
    status: ReviewStatus = Field(..., description="Current review status.")
    effective_values: dict[str, Any] = Field(
        default_factory=dict,
        description="The current structured values of the fact.",
    )
    original_values: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Snapshot of the machine-extracted values, preserved so the "
            "original is always recoverable."
        ),
    )
    evidence_excerpt: str = Field(
        default="", description="The original evidence excerpt (immutable)."
    )
    evidence_start: Optional[int] = Field(
        default=None, description="Evidence span in the original transcript."
    )
    evidence_end: Optional[int] = Field(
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
        default=False, description="Stage 37 grounding verdict."
    )
    legacy: bool = Field(
        default=False,
        description=(
            "True when the record predates the review workflow: it carries no "
            "human decision and must not be read as one."
        ),
    )
    source_revision: int = Field(
        default=1, ge=1, description="Meeting source revision the fact came from."
    )
    reviewer_user_id: Optional[str] = Field(
        default=None, description="The user who made the last decision."
    )
    reviewed_at: Optional[datetime] = Field(
        default=None, description="When the last decision was made."
    )
    reason: Optional[str] = Field(
        default=None, description="Reason given with the last decision."
    )
    revision_version: int = Field(
        default=1,
        ge=1,
        description="The current revision number; incremented on every mutation.",
    )
    created_at: datetime = Field(..., description="When the review state was created.")
    updated_at: datetime = Field(..., description="When the review state last changed.")
