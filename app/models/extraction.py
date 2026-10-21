"""Internal domain models for extraction results.

These are the authoritative representations of extracted facts inside
Threadline.  They are *not* tied to any API schema or persistence format —
those layers translate to/from these models as needed.

Design notes
------------
- Evidence is a separate model so it can grow (speaker, timestamp, position)
  without changing the extracted-item models.
- All optional fields default to None; extraction code must never fabricate
  values for unknown fields.
- Future pipeline stages (entity resolution, cross-meeting correlation) will
  consume ExtractionResult without modifying this module.
"""

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field, model_validator

from app.auth.constants import DEFAULT_ORGANISATION_ID


# ---------------------------------------------------------------------------
# Evidence provenance vocabulary
# ---------------------------------------------------------------------------

#: The excerpt occurs verbatim in the transcript.
MATCH_TYPE_EXACT = "exact"
#: The excerpt occurs after conservative formatting normalisation.
MATCH_TYPE_NORMALIZED = "normalized"
#: The excerpt was located in a candidate window by similarity.
MATCH_TYPE_FUZZY = "fuzzy"
#: The excerpt is newly extracted but could not be located in the transcript.
MATCH_TYPE_UNVERIFIED = "unverified"
#: The record predates grounding: its provenance was never verified.
MATCH_TYPE_LEGACY = "legacy"

#: Match types that represent a verified location in the source transcript.
GROUNDED_MATCH_TYPES = frozenset(
    {MATCH_TYPE_EXACT, MATCH_TYPE_NORMALIZED, MATCH_TYPE_FUZZY}
)


# ---------------------------------------------------------------------------
# Evidence
# ---------------------------------------------------------------------------

class Evidence(BaseModel):
    """A piece of transcript text that supports an extracted fact.

    Alongside the excerpt itself, evidence carries *provenance*: where in the
    original transcript the excerpt was found, how it was found, and whether
    it was verified at all.

    Provenance rules
    ---------------
    - ``transcript_start``/``transcript_end`` are character offsets into the
      original transcript, ``transcript_start`` inclusive and
      ``transcript_end`` exclusive.  They are ``None`` when the excerpt was
      never located.
    - ``match_type`` is one of ``exact``, ``normalized``, ``fuzzy``,
      ``unverified`` or ``legacy``.
    - ``grounded`` is ``True`` only for a verified location.  A record that
      predates grounding is never presented as verified.
    """

    source_text: str = Field(
        ...,
        description=(
            "The verbatim or near-verbatim excerpt from the transcript "
            "that supports this extraction."
        ),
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
            "'unverified' (newly extracted but not found), or 'legacy' "
            "(provenance never verified)."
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
            "excerpt, or null when no speaker label was present."
        ),
    )

    grounded: bool = Field(
        default=False,
        description=(
            "True only when the excerpt was located and verified against the "
            "original transcript.  Legacy records are never grounded."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _mark_unverified_records_as_legacy(cls, data):
        """Mark evidence that carries no provenance as legacy.

        A record that predates grounding has no offsets, no match type and
        no grounded flag.  Such a record is labelled ``legacy`` so it is
        never mistaken for verified evidence.  Records that already carry
        provenance are left untouched.
        """
        if not isinstance(data, dict):
            return data
        provenance_keys = {
            "transcript_start",
            "transcript_end",
            "match_type",
            "match_score",
            "speaker",
            "grounded",
        }
        if provenance_keys & set(data.keys()):
            return data
        updated = dict(data)
        updated["match_type"] = MATCH_TYPE_LEGACY
        updated["grounded"] = False
        return updated

    def is_grounded(self) -> bool:
        """True when this evidence was verified against the source transcript."""
        return bool(self.grounded) and self.match_type in GROUNDED_MATCH_TYPES


class GroundingSummary(BaseModel):
    """Per-meeting counts describing how extraction evidence was verified.

    The summary is additive information about the extraction run: it never
    replaces the extracted items themselves and never contains transcript or
    excerpt text.
    """

    mode: str = Field(
        default="strict",
        description="Grounding policy applied to this extraction ('strict' or 'flag').",
    )
    total_items: int = Field(
        default=0, ge=0, description="Items returned by the extraction provider."
    )
    exact_matches: int = Field(
        default=0, ge=0, description="Items located verbatim in the transcript."
    )
    normalized_matches: int = Field(
        default=0, ge=0, description="Items located after formatting normalisation."
    )
    fuzzy_matches: int = Field(
        default=0, ge=0, description="Items located by similarity within the threshold."
    )
    rejected_items: int = Field(
        default=0,
        ge=0,
        description="Items dropped because no transcript location was found.",
    )
    flagged_items: int = Field(
        default=0,
        ge=0,
        description="Items retained for review with grounded=false.",
    )
    legacy_items: int = Field(
        default=0,
        ge=0,
        description="Pre-existing items whose provenance was never verified.",
    )


# ---------------------------------------------------------------------------
# Extracted fact types
# ---------------------------------------------------------------------------

class Issue(BaseModel):
    """A problem, blocker, or concern explicitly mentioned in the meeting."""

    description: str = Field(
        ...,
        description="A concise description of the issue, faithful to the transcript.",
    )
    evidence: Evidence = Field(
        ...,
        description="Transcript text that supports this issue.",
    )


class Task(BaseModel):
    """An action item or commitment explicitly made in the meeting."""

    description: str = Field(
        ...,
        description="What needs to be done, as stated in the transcript.",
    )
    evidence: Evidence = Field(
        ...,
        description="Transcript text that supports this task.",
    )
    owner: Optional[str] = Field(
        default=None,
        description=(
            "Person responsible, if explicitly named.  "
            "None if not mentioned — never guessed."
        ),
    )
    deadline: Optional[str] = Field(
        default=None,
        description=(
            "Deadline as stated in the transcript (e.g. 'Friday', 'end of Q3').  "
            "None if not mentioned — never inferred."
        ),
    )


class Decision(BaseModel):
    """A conclusion or agreement explicitly reached during the meeting."""

    description: str = Field(
        ...,
        description=(
            "The decision as stated.  Conditional language must be preserved "
            "(e.g. 'if the issue is not resolved')."
        ),
    )
    evidence: Evidence = Field(
        ...,
        description="Transcript text that supports this decision.",
    )


class Risk(BaseModel):
    """A risk or concern explicitly raised in the meeting."""

    description: str = Field(
        ...,
        description="The risk as described in the transcript.",
    )
    evidence: Evidence = Field(
        ...,
        description="Transcript text that supports this risk.",
    )
    severity: Optional[str] = Field(
        default=None,
        description=(
            "Severity level if explicitly stated (e.g. 'high', 'critical').  "
            "None if not mentioned — never assessed by the extraction layer."
        ),
    )


# ---------------------------------------------------------------------------
# Top-level result
# ---------------------------------------------------------------------------

class ExtractionResult(BaseModel):
    """The complete set of facts extracted from a single meeting transcript."""

    meeting_id: str = Field(
        ..., description="ID of the meeting this result was extracted from."
    )
    extracted_at: datetime = Field(
        ..., description="UTC timestamp when this extraction was produced."
    )
    source_revision: int = Field(
        default=1,
        ge=1,
        description="Authoritative meeting source revision used for extraction.",
    )
    organisation_id: str = Field(
        default=DEFAULT_ORGANISATION_ID,
        description="Organisation that owns this extraction (inherited from its meeting).",
    )
    issues: list[Issue] = Field(
        default_factory=list,
        description="Problems or blockers explicitly mentioned.",
    )
    tasks: list[Task] = Field(
        default_factory=list,
        description="Action items or commitments explicitly made.",
    )
    decisions: list[Decision] = Field(
        default_factory=list,
        description="Conclusions or agreements explicitly reached.",
    )
    risks: list[Risk] = Field(
        default_factory=list,
        description="Risks or concerns explicitly raised.",
    )
    grounding: Optional[GroundingSummary] = Field(
        default=None,
        description=(
            "Counts describing how this extraction's evidence was verified "
            "against the transcript.  Absent for records that predate "
            "grounding."
        ),
    )
