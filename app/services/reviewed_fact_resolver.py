"""Fail-closed retrieval validation for reviewed-fact evidence (Stage 53B).

The semantic index is **derived data**.  A record in it is proof that a fact
*was* indexed, never proof that the fact is still eligible.  This module is
the boundary that makes that true: before a reviewed-fact record may reach
an answer, it is resolved against the *current* effective-fact boundary.

The rules it enforces
--------------------
1. **Flag off** — nothing is resolved.  A reviewed-fact record that exists
   in the index from an earlier enabled run stays invisible.
2. **Not currently eligible** — a rejected fact, or a fact excluded by the
   active inclusion policy, is not resolved and therefore not returned.
3. **Stale representation** — the caller compares the resolved item's
   representation hash with the record's stored hash, so a record whose
   indexed representation no longer matches the current fact is not passed
   on as though it were current.
4. **Cannot validate** — a failing or unavailable eligibility check yields
   no item: the record is excluded.  Observation-derived evidence is
   unaffected by any of this.

Bounded and tenant-scoped
-------------------------
The resolver reads through the organisation-scoped repositories, and it
derives at most **one meeting's** facts per candidate meeting, cached for
the lifetime of the resolver instance (one request).  It never rebuilds the
corpus and never writes anything.
"""

from __future__ import annotations

import logging
from typing import Optional

from app.core.config import settings
from app.models.natural_language import EvidenceItem
from app.services.reviewed_fact_adapter import ReviewedFactAdapter

logger = logging.getLogger(__name__)


class ReviewedFactResolver:
    """Resolve an indexed record to the currently eligible reviewed fact."""

    def __init__(self, adapter: ReviewedFactAdapter) -> None:
        self._adapter = adapter
        # One request's worth of derived facts, keyed by meeting.
        self._by_meeting: dict[str, dict[str, EvidenceItem]] = {}

    @property
    def enabled(self) -> bool:
        """Whether reviewed facts may be retrieved at all (single flag source)."""
        return settings.reviewed_facts_indexed

    def resolve(self, record) -> Optional[EvidenceItem]:
        """Return the current evidence item for an indexed record, or None.

        None means "do not use this record" — for every reason: the flag is
        off, the record carries no meeting, the fact is no longer eligible,
        or the eligibility check failed.
        """
        if not settings.reviewed_facts_indexed:
            return None
        meeting_id = getattr(record, "meeting_id", None)
        if not meeting_id:
            return None
        evidence_id = getattr(record, "evidence_id", None)
        if not evidence_id:
            return None
        try:
            items = self._items_for_meeting(meeting_id)
        except Exception as exc:  # fail closed: derived data must not break a query
            logger.warning(
                "reviewed-fact eligibility check failed for meeting %s: %s",
                meeting_id,
                type(exc).__name__,
            )
            return None
        return items.get(evidence_id)

    def __call__(self, record) -> Optional[EvidenceItem]:
        """The resolver is itself a ``(record) -> EvidenceItem | None`` callable.

        The retrieval path takes such a callable, so the instance can be
        handed over directly without the caller having to know which
        method to bind.
        """
        return self.resolve(record)

    def _items_for_meeting(self, meeting_id: str) -> dict[str, EvidenceItem]:
        """The meeting's currently eligible reviewed-fact items, by evidence id."""
        cached = self._by_meeting.get(meeting_id)
        if cached is None:
            cached = {
                item.evidence_id: item
                for item in self._adapter.build_evidence_items(meeting_id)
            }
            self._by_meeting[meeting_id] = cached
        return cached

    def clear_cache(self) -> None:
        """Drop the derived-fact cache (after a reconciliation, for example)."""
        self._by_meeting.clear()
