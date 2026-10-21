"""Pydantic schemas for the Extraction API.

These are the *public contract* of the extraction endpoint — what clients
receive.  They mirror the internal domain models closely today but are kept
separate so the API surface can remain stable while domain models evolve.
"""

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Evidence (public representation)
# ---------------------------------------------------------------------------

class EvidenceSchema(BaseModel):
    """Supporting transcript text for an extracted fact.

    The provenance fields are additive: clients that ignore them keep
    working, and clients that read them can tell a verified excerpt from one
    that could not be located in the transcript.
    """

    source_text: str = Field(
        ...,
        description="Verbatim or near-verbatim excerpt from the transcript.",
    )
    transcript_start: Optional[int] = Field(
        default=None,
        ge=0,
        description=(
            "Inclusive character offset of the excerpt in the original "
            "transcript, or null when the excerpt was never located."
        ),
    )
    transcript_end: Optional[int] = Field(
        default=None,
        ge=0,
        description=(
            "Exclusive character offset of the excerpt in the original "
            "transcript, or null when the excerpt was never located."
        ),
    )
    match_type: Optional[str] = Field(
        default=None,
        description=(
            "How the excerpt was located: 'exact', 'normalized', 'fuzzy', "
            "'unverified', or 'legacy'."
        ),
    )
    match_score: Optional[float] = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Confidence of the located match, or null when unverified.",
    )
    speaker: Optional[str] = Field(
        default=None,
        description=(
            "Speaker label detected on the transcript line containing the "
            "excerpt, or null when none was present."
        ),
    )
    grounded: bool = Field(
        default=False,
        description=(
            "True only when the excerpt was located and verified against the "
            "original transcript."
        ),
    )

    model_config = {
        "json_schema_extra": {
            "examples": [
                {"source_text": "Rahul reported that the payment provider API is still unstable."}
            ]
        }
    }


class GroundingSummarySchema(BaseModel):
    """Counts describing how one extraction's evidence was verified."""

    mode: str = Field(
        default="strict",
        description="Grounding policy applied ('strict' or 'flag').",
    )
    total_items: int = Field(default=0, ge=0, description="Items returned by extraction.")
    exact_matches: int = Field(default=0, ge=0, description="Items located verbatim.")
    normalized_matches: int = Field(
        default=0, ge=0, description="Items located after formatting normalisation."
    )
    fuzzy_matches: int = Field(default=0, ge=0, description="Items located by similarity.")
    rejected_items: int = Field(
        default=0, ge=0, description="Items rejected because no location was found."
    )
    flagged_items: int = Field(
        default=0, ge=0, description="Items retained for review with grounded=false."
    )
    legacy_items: int = Field(
        default=0, ge=0, description="Pre-existing items whose provenance was never verified."
    )


# ---------------------------------------------------------------------------
# Extracted item schemas
# ---------------------------------------------------------------------------

class IssueSchema(BaseModel):
    description: str
    evidence: EvidenceSchema


class TaskSchema(BaseModel):
    description: str
    evidence: EvidenceSchema
    owner: Optional[str] = None
    deadline: Optional[str] = None


class DecisionSchema(BaseModel):
    description: str
    evidence: EvidenceSchema


class RiskSchema(BaseModel):
    description: str
    evidence: EvidenceSchema
    severity: Optional[str] = None


# ---------------------------------------------------------------------------
# Top-level response
# ---------------------------------------------------------------------------

class ExtractionResponse(BaseModel):
    """Response body for POST /api/v1/meetings/{meeting_id}/extract."""

    meeting_id: str = Field(..., description="ID of the source meeting.")
    extracted_at: datetime = Field(..., description="UTC timestamp of extraction.")
    issues: list[IssueSchema] = Field(default_factory=list)
    tasks: list[TaskSchema] = Field(default_factory=list)
    decisions: list[DecisionSchema] = Field(default_factory=list)
    risks: list[RiskSchema] = Field(default_factory=list)
    grounding: Optional[GroundingSummarySchema] = Field(
        default=None,
        description=(
            "Counts describing how this extraction's evidence was verified, "
            "or null for records stored before grounding existed."
        ),
    )

    model_config = {
        "json_schema_extra": {
            "examples": [
                {
                    "meeting_id": "a1b2c3d4-...",
                    "extracted_at": "2026-08-23T22:05:00Z",
                    "issues": [
                        {
                            "description": "Payment provider API is unstable.",
                            "evidence": {
                                "source_text": "Rahul reported that the payment provider API is still unstable."
                            },
                        }
                    ],
                    "tasks": [
                        {
                            "description": "Investigate the payment provider issue.",
                            "owner": "Rahul",
                            "deadline": "Friday",
                            "evidence": {
                                "source_text": "Priya asked him to investigate the issue before Friday."
                            },
                        }
                    ],
                    "decisions": [
                        {
                            "description": "Delay the release if the issue is not resolved.",
                            "evidence": {
                                "source_text": "The team agreed to delay the release if the issue is not resolved."
                            },
                        }
                    ],
                    "risks": [],
                }
            ]
        }
    }
