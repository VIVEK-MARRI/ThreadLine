"""Read-only adapter: reviewed facts → evidence items (Stage 53A).

This module prepares a *mapping* from human-reviewed extraction facts to the
existing :class:`~app.models.natural_language.EvidenceItem` contract.  It is
deliberately **not wired into any consumer**: no retrieval, indexing, answer,
insight, attention, timeline, dependency or portfolio path calls it, and it
must not start to.

What the adapter guarantees
---------------------------
1. **A reviewed fact is not an ``EntityMention``.**  ``mention_id`` is always
   ``None``; a fact is anchored to a stable ``fact_id`` instead.
2. **A review decision is not proof that an excerpt is grounded.**  The
   Stage 37 grounding verdict (``grounded``, ``match_type``, ``match_score``)
   is copied through verbatim on every emitted item; nothing here can make a
   human decision look like transcript verification.
3. **A corrected value is not the original transcript text.**  The effective
   (human) values and the original machine values are carried separately; the
   excerpt is copied verbatim and is never rewritten.
4. **A rejected fact is never emitted.**  Review-status inclusion is decided
   solely by :class:`~app.services.effective_facts_service.EffectiveFactsService`,
   so this adapter never implements a second, conflicting review-status policy.
5. **An ungrounded fact is never emitted (Stage 53B.2).**  On top of the
   status policy, the adapter additionally requires the Stage 37 grounding
   verdict to be True — ``state.grounded is True``, the bool's default
   ``False`` covering a missing or unknown verdict — before a fact becomes an
   evidence item.  A review decision cannot promote grounding: human review
   changes the status, never the verdict, so an ungrounded fact stays
   ineligible no matter what a reviewer decides.  Consumers that legitimately
   show unverified facts (the review workspace) are unaffected; they read the
   review services directly and do not pass through this adapter.
6. **A meeting-scoped fact is not given an invented entity id.**
   ``entity_id`` stays ``None`` until the data model carries a verified
   fact-to-entity link.
7. **Invoking the adapter writes nothing — not even on the first call.**
   It reads effective facts through
   :meth:`EffectiveFactsService.derive_effective_facts
   <app.services.effective_facts_service.EffectiveFactsService.derive_effective_facts>`,
   the derived, non-materialising read: a fact that was never reviewed
   is projected in memory as ``proposed`` and no review row, no proposal
   revision and no version change is ever created.

Scope boundaries (Stage 53A)
----------------------------
- No feature flag, no schema change, no index refresh, no reprocessing, no
  frontend change, no change to the review state machine, to Stage 37
  grounding, or to Stage 38 citation validation.
- No cross-source semantic deduplication.  The current facts have no canonical
  entity link and the adapter does not hold the complete observation set, so
  de-duplicating a fact against an observation is not possible here.  Source
  distinction is preserved instead: a distinct evidence type, a stable
  identifier, and ``mention_id=None``.
- Inclusion in an evidence item is **not** a claim of truth.  It means the
  fact is an assertion whose excerpt the Stage 37 grounding step located in
  the transcript, and that a human has (or has not) reviewed it — the
  metadata says which.  An excerpt that could not be located is never
  included in the first place.
"""

from __future__ import annotations

import logging
from typing import Optional

from app.models.natural_language import (
    EvidenceItem,
    EvidenceType,
    _make_evidence_id,
)
from app.models.review import ReviewState, ReviewStatus
from app.repositories.meeting_repository import AbstractMeetingRepository
from app.services.effective_facts_service import EffectiveFactsService

logger = logging.getLogger(__name__)

#: Provenance marker written into every produced evidence item.
PROVENANCE_REVIEWED_FACT = "reviewed_fact"

#: Provenance marker for a fact that has not been human-reviewed yet.
PROVENANCE_AI_PROPOSED = "ai_proposed_fact"

#: Prefix of the ``source_reference`` of every reviewed-fact evidence item.
#: The semantic index stores a record's source reference, so this marker lets
#: the index reconciliation recognise a reviewed-fact record without adding a
#: column to the index record (Stage 53B).  The retrieval path never relies
#: on it: eligibility is decided by the effective-fact policy and this
#: adapter's grounding gate together (Stage 53B/53B.2), not by the marker.
REVIEWED_FACT_SOURCE_PREFIX = "Reviewed fact"


def _is_grounding_gate_passing(state: ReviewState) -> bool:
    """The intelligence-eligibility grounding gate (Stage 53B.2).

    Returns ``True`` only for a fact whose Stage 37 grounding verdict is
    ``True``.  ``ReviewState.grounded`` is a non-optional bool defaulting to
    ``False``, so the ``is True`` check covers every non-verified shape:
    an ``unverified`` match, a ``legacy`` record, and any recorded value
    that is not exactly the boolean ``True``.
    """
    return state.grounded is True


class ReviewedFactAdapter:
    """Map policy-permitted reviewed facts to evidence items.

    The adapter is read-only.  It reads the effective facts of a meeting
    through the effective-fact service's derived, non-materialising read
    (the same inclusion policy as the materialising path, without its
    persistence) and the meeting record for its date and title.  It never
    writes to the review store, the extraction store, the meeting store,
    or any index — not on the first call, not ever.
    """

    def __init__(
        self,
        effective_facts: EffectiveFactsService,
        meeting_repository: AbstractMeetingRepository,
    ) -> None:
        self._effective_facts = effective_facts
        self._meetings = meeting_repository

    # -- public API -------------------------------------------------------

    def build_evidence_items(
        self,
        meeting_id: str,
        *,
        fact_type: Optional[str] = None,
    ) -> list[EvidenceItem]:
        """Return the effective facts of a meeting as evidence items.

        Read-only on every call, including the first: the effective facts
        are read through the non-materialising derivation, so an
        extraction whose facts have no review rows yet is *not* turned
        into durable ``proposed`` review rows.  Every returned fact has
        passed both eligibility rules: the status policy of the
        effective-fact service, and the adapter's grounding gate.  The
        meeting id is
        honoured as given; the effective-fact service and the meeting
        repository are expected to be organisation-scoped (see
        ``app/repositories/scoped_repositories.py``), so a fact that
        belongs to another organisation can never reach this result.
        """
        if not meeting_id:
            return []

        states = self._effective_facts.derive_effective_facts(
            meeting_id, fact_type=fact_type
        )
        if not states:
            return []

        meeting = self._meetings.get_by_id(meeting_id)
        meeting_date = getattr(meeting, "meeting_date", None) if meeting else None
        meeting_title = getattr(meeting, "title", None) if meeting else None

        items: list[EvidenceItem] = []
        for state in states:
            if not _is_grounding_gate_passing(state):
                continue
            item = self._to_evidence_item(
                state,
                meeting_date=meeting_date,
                meeting_title=meeting_title,
            )
            if item is not None:
                items.append(item)
        return items

    # -- mapping ----------------------------------------------------------

    def _to_evidence_item(
        self,
        state: ReviewState,
        *,
        meeting_date,
        meeting_title: Optional[str],
    ) -> Optional[EvidenceItem]:
        """Map one review state onto an evidence item.

        Returns ``None`` for a state that cannot be represented honestly
        (a fact with no description and no usable excerpt carries no
        information, and inventing one would be fabrication).
        """
        summary = self._summary_for(state)
        if summary is None:
            return None

        metadata = self._metadata_for(state)

        if meeting_title:
            source_reference = (
                f"{REVIEWED_FACT_SOURCE_PREFIX} · Meeting: {meeting_title}"
            )
        else:
            source_reference = REVIEWED_FACT_SOURCE_PREFIX

        return EvidenceItem(
            # The evidence id is derived from the fact id, so it is stable,
            # and it cannot collide with an observation-derived id: the
            # evidence type is part of the hash.
            evidence_id=_make_evidence_id(
                EvidenceType.REVIEWED_FACT, None, state.meeting_id, state.fact_id
            ),
            evidence_type=EvidenceType.REVIEWED_FACT,
            # No verified fact-to-entity link exists yet; inventing one would
            # attach a fact to an entity the transcript never tied it to.
            entity_id=None,
            meeting_id=state.meeting_id,
            # A reviewed fact is not an entity mention.
            mention_id=None,
            # The stored excerpt, copied verbatim.  It is never rewritten by a
            # human correction, and it remains untrusted transcript text.
            source_text=state.evidence_excerpt or None,
            timestamp=meeting_date,
            summary=summary,
            # No severity was established for a fact, and the retrieval path
            # does not rank this type yet.
            severity_weight=0,
            type_priority=99,
            metadata=metadata,
            source_reference=source_reference,
        )

    def _summary_for(self, state: ReviewState) -> Optional[str]:
        """The effective (human) description of a fact.

        The effective value is used, never the machine original: a summary
        must state what the fact currently says.  When no description is
        recorded at all, nothing is invented — the fact carries no readable
        statement and is not represented.
        """
        description = state.effective_values.get("description")
        if isinstance(description, str) and description.strip():
            return description.strip()
        return None

    def _metadata_for(self, state: ReviewState) -> dict:
        """Carry the provenance a later consumer needs to judge the item.

        Both value sets are carried separately so a consumer can always tell
        the human-corrected value from the machine-extracted one, and the
        grounding verdict is carried unchanged so nothing here can imply
        transcript verification.
        """
        reviewed = state.status in (ReviewStatus.CONFIRMED, ReviewStatus.EDITED)
        return {
            "provenance": PROVENANCE_REVIEWED_FACT if reviewed else PROVENANCE_AI_PROPOSED,
            "fact_id": state.fact_id,
            "fact_type": state.fact_type,
            "organisation_id": state.organisation_id,
            "review_status": state.status.value,
            "review_revision_version": state.revision_version,
            "reviewer_user_id": state.reviewer_user_id,
            "reviewed_at": state.reviewed_at.isoformat() if state.reviewed_at else None,
            # The Stage 37 grounding verdict, copied unchanged.  A review
            # decision is not proof that the excerpt was located.
            "grounded": state.grounded,
            "match_type": state.match_type,
            "match_score": state.match_score,
            "speaker": state.speaker,
            "evidence_start": state.evidence_start,
            "evidence_end": state.evidence_end,
            # A record that predates the review workflow carries no human
            # decision; it stays distinguishable.
            "legacy": state.legacy,
            "source_revision": state.source_revision,
            # Effective and original values, kept apart.
            "effective_values": dict(state.effective_values),
            "original_values": dict(state.original_values),
            # Whether this item may be described as transcript-verified.
            "transcript_verified": bool(state.grounded),
        }
