"""Reconcile the semantic index with the currently eligible reviewed facts.

The semantic index is derived data.  It must represent the *current*
eligible reviewed-fact set — not an accumulation of every fact that was ever
indexed.  This service owns that reconciliation.

What it does
------------
For one meeting (or one bounded set of meetings):

* **Insert** every fact the current inclusion policy permits.
* **Update** a fact whose indexed representation changed — a human edit
  changes the effective description, a decision changes the review status;
  both change the representation fingerprint, so the existing
  change-detection mechanism re-embeds exactly the affected record.
* **Remove** a record whose fact is no longer permitted: a rejected fact, a
  fact excluded by a policy change, a fact whose identity no longer exists
  because the meeting was re-extracted, or a fact that can no longer be
  represented.
* **Never touch** observation-derived evidence, another organisation's
  records, the review store, the extraction payload, the meeting, or any
  processing state.

Scope boundaries
----------------
* It is **derived-data work only**: no review decision is written, no
  source revision is bumped, and no extraction or processing job is
  scheduled.  A review decision that has already been committed is never
  rolled back because indexing failed — the failure is reported, not hidden.
* It never runs the extraction provider and never needs model credentials:
  it maps already-persisted facts through the Stage 53A adapter.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

from app.core.config import settings
from app.repositories.semantic_index_repository import (
    AbstractSemanticIndexRepository,
)
from app.services.reviewed_fact_adapter import (
    REVIEWED_FACT_SOURCE_PREFIX,
    ReviewedFactAdapter,
)
from app.services.semantic_indexing_service import SemanticIndexingService

logger = logging.getLogger(__name__)

#: Default bound for an organisation-level backfill.
DEFAULT_BACKFILL_LIMIT = 100

#: Hard bound for an organisation-level backfill.
MAX_BACKFILL_LIMIT = 1000


@dataclass
class ReviewedFactSyncResult:
    """The outcome of reconciling one meeting's reviewed facts."""

    meeting_id: str
    enabled: bool = False
    indexed: int = 0
    removed: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.indexed or self.removed or self.failed)


def is_reviewed_fact_record(record) -> bool:
    """Whether an index record belongs to a reviewed fact.

    The index record has no evidence-type column, so the adapter's own
    source-reference marker is used.  This is a *recognition* aid for
    cleanup only: retrieval never relies on it — a reviewed fact reaches an
    answer only through the effective-fact policy (see
    ``app/services/reviewed_fact_resolver.py``).
    """
    reference = getattr(record, "source_reference", None)
    return bool(reference) and str(reference).startswith(
        REVIEWED_FACT_SOURCE_PREFIX
    )


class ReviewedFactIndexService:
    """Keep the semantic index in step with the eligible reviewed facts."""

    def __init__(
        self,
        adapter: ReviewedFactAdapter,
        indexing_service: SemanticIndexingService,
        semantic_repository: AbstractSemanticIndexRepository,
        meeting_repository=None,
        current_revision_lookup=None,
        embedding_model_name: str = "fake",
        representation_version: str = "1.0",
    ) -> None:
        self._adapter = adapter
        self._indexing = indexing_service
        self._semantic = semantic_repository
        self._meetings = meeting_repository
        self._current_revision_lookup = current_revision_lookup
        self._embedding_model_name = embedding_model_name
        self._representation_version = representation_version

    @property
    def enabled(self) -> bool:
        """Whether reviewed facts may enter the index (single flag source)."""
        return settings.reviewed_facts_indexed

    def set_ownership_checker(self, checker) -> None:
        """Forward the worker ownership guard to the underlying indexer.

        A worker that lost its lease must not commit semantic state, so the
        guard is checked before every durable write, exactly as it is for
        the observation-derived records.
        """
        setter = getattr(self._indexing, "set_ownership_checker", None)
        if callable(setter):
            setter(checker)

    # -- reconciliation ----------------------------------------------------

    def sync_meeting(self, meeting_id: str) -> ReviewedFactSyncResult:
        """Reconcile one meeting's reviewed-fact records with the index.

        Idempotent: running it twice without a source change performs no
        second embedding and creates no duplicate record.
        """
        result = ReviewedFactSyncResult(meeting_id=meeting_id, enabled=self.enabled)
        if not self.enabled:
            return result
        if not meeting_id:
            return result

        desired = self._adapter.build_evidence_items(meeting_id)
        desired_ids = {item.evidence_id for item in desired}

        # 1. Remove records that are no longer permitted.
        for record in self._reviewed_fact_records(meeting_id):
            if record.evidence_id in desired_ids:
                continue
            try:
                removed = self._semantic.delete_by_evidence_id(record.evidence_id)
            except Exception as exc:  # derived-data cleanup must not abort the sync
                result.failed += 1
                result.errors.append(
                    f"remove {record.evidence_id}: {type(exc).__name__}"
                )
                logger.warning(
                    "reviewed-fact index removal failed for %s: %s",
                    record.evidence_id,
                    type(exc).__name__,
                )
                continue
            result.removed += int(removed or 0)

        # 2. Insert or refresh the permitted facts.
        revision = self._revision_for(meeting_id, desired)
        for item in desired:
            try:
                self._indexing.index_evidence(
                    item,
                    source_revision=revision,
                    meeting_id=meeting_id,
                )
            except Exception as exc:  # one bad fact must not abort the meeting
                result.failed += 1
                result.errors.append(
                    f"index {item.evidence_id}: {type(exc).__name__}"
                )
                logger.warning(
                    "reviewed-fact indexing failed for %s: %s",
                    item.evidence_id,
                    type(exc).__name__,
                )
                continue
            result.indexed += 1
        return result

    def sync_organisation(
        self,
        *,
        meeting_id: Optional[str] = None,
        limit: int = DEFAULT_BACKFILL_LIMIT,
    ) -> list[ReviewedFactSyncResult]:
        """Reconcile existing meetings' reviewed facts, without re-extracting.

        This is the backfill for meetings that were extracted before the
        feature existed: their facts are already persisted, so they become
        searchable without running the extraction provider again.  The work
        is bounded by ``limit`` and never runs per request.
        """
        if not self.enabled:
            return []
        if meeting_id:
            return [self.sync_meeting(meeting_id)]
        if self._meetings is None:
            return []
        bounded = max(1, min(int(limit), MAX_BACKFILL_LIMIT))
        meetings = self._meetings.list_meetings(limit=bounded)
        return [self.sync_meeting(meeting.meeting_id) for meeting in meetings]

    # -- internals ---------------------------------------------------------

    def _reviewed_fact_records(self, meeting_id: str) -> list:
        """The meeting's indexed reviewed-fact records."""
        records = self._semantic.list_by_model(self._embedding_model_name)
        return [
            record
            for record in records
            if getattr(record, "meeting_id", None) == meeting_id
            and is_reviewed_fact_record(record)
        ]

    def _revision_for(self, meeting_id: str, items) -> Optional[int]:
        """The meeting's authoritative current source revision.

        The reviewed fact does **not** bump the meeting's revision; it is
        indexed against the revision the meeting currently has, exactly like
        the observation-derived records, so the existing revision guard
        treats both the same way.
        """
        if self._current_revision_lookup is not None:
            try:
                revision = self._current_revision_lookup(meeting_id)
            except Exception:  # a failed lookup must not invent a revision
                revision = None
            if revision is not None:
                try:
                    return int(revision)
                except (TypeError, ValueError):
                    pass
        for item in items:
            revision = (item.metadata or {}).get("source_revision")
            if revision is not None:
                try:
                    return int(revision)
                except (TypeError, ValueError):
                    continue
        return None
