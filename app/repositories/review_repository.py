"""Fact review repository abstraction and in-memory implementation.

Follows the same pattern as ``extraction_repository.py``:

- ``AbstractFactReviewRepository`` defines the storage contract;
- ``InMemoryFactReviewRepository`` provides a development/test implementation.

The repository owns the *current* review state (one row per fact) and the
*append-only* revision history.  Both are written together through
``apply_review`` so a state change and its history entry can never diverge.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from app.models.review import ReviewRevision, ReviewState


class StaleReviewWriteError(Exception):
    """Raised when a review write does not match the stored revision.

    The stored ``revision_version`` is compared with the version the caller
    read.  A mismatch means another reviewer (or another process) changed
    the fact in between, so the write is rejected rather than silently
    overwriting a newer decision.
    """


class AbstractFactReviewRepository(ABC):
    """Storage contract for fact review state and revision history."""

    @abstractmethod
    def get_state(self, fact_id: str) -> Optional[ReviewState]:
        """Return the current review state of a fact, or None."""
        ...

    @abstractmethod
    def list_states(
        self,
        *,
        meeting_id: Optional[str] = None,
        organisation_id: Optional[str] = None,
        status: Optional[str] = None,
        fact_type: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ReviewState]:
        """Return review states matching the filters, in a deterministic order."""
        ...

    @abstractmethod
    def count_states(
        self,
        *,
        meeting_id: Optional[str] = None,
        organisation_id: Optional[str] = None,
        status: Optional[str] = None,
        fact_type: Optional[str] = None,
    ) -> int:
        """Return the exact number of review states matching the filters."""
        ...

    @abstractmethod
    def append_revision(self, revision: ReviewRevision) -> None:
        """Append one revision to a fact's history. Never overwrites."""
        ...

    @abstractmethod
    def list_revisions(self, fact_id: str) -> list[ReviewRevision]:
        """Return a fact's revisions, oldest first."""
        ...

    @abstractmethod
    def get_revision(self, revision_id: str) -> Optional[ReviewRevision]:
        """Return one revision by id, or None."""
        ...

    @abstractmethod
    def apply_review(
        self,
        state: ReviewState,
        revision: ReviewRevision,
        *,
        expected_version: int,
    ) -> None:
        """Write the current state and append its revision atomically.

        ``expected_version`` is the ``revision_version`` the caller read.
        A mismatch raises :class:`StaleReviewWriteError` and changes
        nothing.
        """
        ...


class InMemoryFactReviewRepository(AbstractFactReviewRepository):
    """Thread-safe in-memory store for development and testing.

    States are keyed by ``(organisation_id, fact_id)``, matching the SQL
    primary key, so two organisations can never share a fact record even if
    they hold identical content.
    """

    def __init__(self) -> None:
        self._states: dict[tuple[str, str], ReviewState] = {}
        self._revisions: dict[str, list[ReviewRevision]] = {}
        self._by_revision_id: dict[str, ReviewRevision] = {}

    @staticmethod
    def _key(organisation_id: str, fact_id: str) -> tuple[str, str]:
        return (organisation_id, fact_id)

    def get_state(self, fact_id: str) -> Optional[ReviewState]:
        for (_, stored_fact_id), state in self._states.items():
            if stored_fact_id == fact_id:
                return state
        return None

    def list_states(
        self,
        *,
        meeting_id: Optional[str] = None,
        organisation_id: Optional[str] = None,
        status: Optional[str] = None,
        fact_type: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ReviewState]:
        rows = [
            state
            for state in self._states.values()
            if (meeting_id is None or state.meeting_id == meeting_id)
            and (organisation_id is None or state.organisation_id == organisation_id)
            and (status is None or state.status.value == status)
            and (fact_type is None or state.fact_type == fact_type)
        ]
        rows.sort(key=lambda state: (state.meeting_id, state.fact_type, state.fact_id))
        return rows[offset : offset + limit]

    def count_states(
        self,
        *,
        meeting_id: Optional[str] = None,
        organisation_id: Optional[str] = None,
        status: Optional[str] = None,
        fact_type: Optional[str] = None,
    ) -> int:
        return sum(
            1
            for state in self._states.values()
            if (meeting_id is None or state.meeting_id == meeting_id)
            and (organisation_id is None or state.organisation_id == organisation_id)
            and (status is None or state.status.value == status)
            and (fact_type is None or state.fact_type == fact_type)
        )

    def append_revision(self, revision: ReviewRevision) -> None:
        self._revisions.setdefault(revision.fact_id, []).append(revision)
        self._by_revision_id[revision.revision_id] = revision

    def list_revisions(self, fact_id: str) -> list[ReviewRevision]:
        return list(self._revisions.get(fact_id, ()))

    def get_revision(self, revision_id: str) -> Optional[ReviewRevision]:
        return self._by_revision_id.get(revision_id)

    def apply_review(
        self,
        state: ReviewState,
        revision: ReviewRevision,
        *,
        expected_version: int,
    ) -> None:
        key = self._key(state.organisation_id, state.fact_id)
        current = self._states.get(key)
        current_version = current.revision_version if current is not None else 0
        if current_version != expected_version:
            raise StaleReviewWriteError(
                f"fact '{state.fact_id}' was modified concurrently: "
                f"expected revision version {expected_version}, "
                f"stored version {current_version}"
            )
        self._states[key] = state
        self._revisions.setdefault(state.fact_id, []).append(revision)
        self._by_revision_id[revision.revision_id] = revision
