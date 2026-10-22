"""The effective-fact policy boundary (Stage 51).

This is the **one** place that decides which reviewed facts count as
effective.  Consumers must call it rather than filtering review states
themselves, so the inclusion policy is applied consistently and can be
audited in a single place.

Policy
------
``INTELLIGENCE_INCLUDE=confirmed_and_proposed`` (default)
    Proposed, confirmed and edited facts are effective.  Rejected facts are
    never effective.

``INTELLIGENCE_INCLUDE=confirmed_only``
    Only confirmed and edited facts are effective.  Proposed facts (nobody
    has reviewed them yet) and rejected facts are excluded.

Both policies agree on two points:

1. **A rejected fact is never effective.**  Rejection is a human statement
   that the fact is not true.
2. **Grounding stays authoritative.**  A human review can change the
   structured fields of a fact, but it cannot make an ungrounded excerpt
   look verified: the Stage 37 grounding verdict is preserved and reported
   unchanged.  A fact whose evidence was never located stays
   ``grounded=False`` no matter how many people confirmed it.

Legacy records
--------------
A record that predates the review workflow carries no human decision.  It is
reported with ``legacy=True`` and is treated as ``proposed`` — it is
available under the default policy and excluded under ``confirmed_only``,
because nobody actually reviewed it.  It never gains a fabricated reviewer,
timestamp or provenance.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from app.core.config import settings
from app.models.review import ReviewState, ReviewStatus
from app.services.review_service import FactReviewService


@dataclass(frozen=True)
class InclusionPolicy:
    """A resolved inclusion policy."""

    name: str
    included_statuses: frozenset[ReviewStatus]


#: The statuses each policy includes.
POLICIES: dict[str, InclusionPolicy] = {
    "confirmed_and_proposed": InclusionPolicy(
        name="confirmed_and_proposed",
        included_statuses=frozenset(
            {ReviewStatus.PROPOSED, ReviewStatus.CONFIRMED, ReviewStatus.EDITED}
        ),
    ),
    "confirmed_only": InclusionPolicy(
        name="confirmed_only",
        included_statuses=frozenset(
            {ReviewStatus.CONFIRMED, ReviewStatus.EDITED}
        ),
    ),
}


def resolve_policy(name: Optional[str] = None) -> InclusionPolicy:
    """Resolve a policy by name, defaulting to the configured one."""
    key = (name or settings.intelligence_include).lower()
    return POLICIES.get(key, POLICIES["confirmed_and_proposed"])


class EffectiveFactsService:
    """Produce policy-filtered effective facts for a meeting."""

    def __init__(
        self,
        review_service: FactReviewService,
        *,
        policy_name: Optional[str] = None,
    ) -> None:
        self._reviews = review_service
        self._policy = resolve_policy(policy_name)

    @property
    def policy(self) -> InclusionPolicy:
        return self._policy

    def get_effective_facts(
        self,
        meeting_id: str,
        *,
        fact_type: Optional[str] = None,
    ) -> list[ReviewState]:
        """Return the effective facts of a meeting under the active policy.

        The review state is materialised first, so facts that were never
        reviewed are included as ``proposed`` under the default policy.
        This is the right read for callers that manage the review
        workflow; it writes review rows for facts that had none.
        """
        return self._effective(
            self._reviews.ensure_states(meeting_id), fact_type
        )

    def derive_effective_facts(
        self,
        meeting_id: str,
        *,
        fact_type: Optional[str] = None,
    ) -> list[ReviewState]:
        """Return the effective facts under the active policy, read-only.

        The **same policy** as :meth:`get_effective_facts`, applied to a
        **derived** review state instead of a materialised one: facts
        that were never reviewed are included as ``proposed`` under the
        default policy without creating any review row, proposal revision
        or version change.  Not a single write — not even on the first
        call.
        """
        return self._effective(
            self._reviews.derive_states(meeting_id), fact_type
        )

    def _effective(
        self,
        states: list[ReviewState],
        fact_type: Optional[str],
    ) -> list[ReviewState]:
        """Apply the inclusion policy, then the fact-type filter, once."""
        effective = [
            state
            for state in states
            if state.status in self._policy.included_statuses
        ]
        if fact_type is not None:
            effective = [
                state for state in effective if state.fact_type == fact_type
            ]
        return effective
