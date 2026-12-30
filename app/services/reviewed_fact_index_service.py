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

import base64
import binascii
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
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
    """The outcome of reconciling one meeting's reviewed facts.

    The counts are honest about *what was written*.  ``indexed`` is the
    number of index writes (inserts plus updates); a record whose
    representation is already current is reported in ``unchanged`` and
    claims no write, so a no-op second sync reports ``indexed == 0``.
    """

    meeting_id: str
    enabled: bool = False
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    removed: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def indexed(self) -> int:
        """Index writes: records inserted or updated."""
        return self.inserted + self.updated

    @property
    def changed(self) -> bool:
        return bool(self.indexed or self.removed or self.failed)


@dataclass
class ReviewedFactOrganisationSync:
    """One bounded page of an organisation-wide reconciliation.

    ``next_cursor`` is absent when the pass has reached the oldest
    meeting; otherwise it resumes the pass strictly past the last page's
    ``(meeting_date, meeting_id)`` key, so successive pages cover every
    meeting exactly once.
    """

    results: list[ReviewedFactSyncResult] = field(default_factory=list)
    next_cursor: Optional[str] = None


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


def _encode_cursor(meeting) -> str:
    """Encode the keyset continuation token: the last page's last meeting.

    The token carries the meeting's ``(meeting_date, meeting_id)`` — the
    exact pair the ordering — so the next page resumes strictly past it,
    regardless of insertions or deletions in between.
    """
    key = {
        "d": meeting.meeting_date.isoformat(),
        "i": meeting.meeting_id,
    }
    raw = json.dumps(key, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_cursor(cursor: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """Decode a continuation token into its repository keyset arguments.

    Returns ``(before_date_iso, before_id)`` for
    ``AbstractMeetingRepository.list_meetings``.  Any malformed token —
    bad base64, unknown shape, wrong types, an unparseable date — is
    refused with :class:`ValueError` rather than silently restarting the
    pass from the newest meeting.
    """
    if cursor is None:
        return None, None
    if not isinstance(cursor, str) or not cursor.strip():
        raise ValueError("cursor is not a valid continuation token")
    if cursor != cursor.strip():
        raise ValueError("cursor is not a valid continuation token")
    try:
        encoded = cursor.encode("ascii")
        raw = base64.b64decode(encoded, altchars=b"-_", validate=True)
        canonical = base64.urlsafe_b64encode(raw).decode("ascii")
        if canonical != cursor:
            raise ValueError("cursor is not canonical base64")
        key = json.loads(raw.decode("utf-8"))
    except (UnicodeEncodeError, ValueError, json.JSONDecodeError, binascii.Error) as exc:
        raise ValueError("cursor is not a valid continuation token") from exc
    if not isinstance(key, dict) or set(key) != {"d", "i"}:
        raise ValueError("cursor is not a valid continuation token")
    date, meeting_id = key["d"], key["i"]
    if not isinstance(date, str) or not isinstance(meeting_id, str):
        raise ValueError("cursor is not a valid continuation token")
    if not meeting_id:
        raise ValueError("cursor is not a valid continuation token")
    try:
        parsed = datetime.fromisoformat(date)
    except ValueError as exc:
        raise ValueError("cursor is not a valid continuation token") from exc
    if parsed.isoformat() != date:
        raise ValueError("cursor is not a valid continuation token")
    canonical_key = json.dumps(
        {"d": date, "i": meeting_id}, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    if raw != canonical_key:
        raise ValueError("cursor is not a valid continuation token")
    return date, meeting_id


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
        second embedding and creates no duplicate record — the second
        pass reuses every record and reports it in ``unchanged``.

        Cleanup is consistent with the model/version policy: records are
        discovered under **every** embedding model and representation
        version (tenant-scoped by the repository), so a record left under
        an inactive model/version key does not accumulate forever.  A
        record is removed when its fact is no longer permitted, or when it
        sits under a key other than the active model/version of a fact
        that *is* still permitted.  Observation-derived evidence and other
        organisations' records are never touched: recognition is by the
        reviewed-fact source-reference marker, and the repository the
        service is constructed with is tenant-scoped.
        """
        result = ReviewedFactSyncResult(meeting_id=meeting_id, enabled=self.enabled)
        if not self.enabled:
            return result
        if not meeting_id:
            return result

        desired = self._adapter.build_evidence_items(meeting_id)
        desired_ids = {item.evidence_id for item in desired}

        # 1. Remove records that are no longer permitted, plus obsolete
        #    duplicates under inactive model/version keys.
        for record in self._reviewed_fact_records(meeting_id, desired_ids):
            not_desired = record.evidence_id not in desired_ids
            inactive_key = (
                getattr(record, "embedding_model", None)
                != self._embedding_model_name
                or getattr(record, "representation_version", None)
                != self._representation_version
            )
            if not not_desired and not inactive_key:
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

        # 2. Insert or refresh the permitted facts, counted honestly.
        revision = self._revision_for(meeting_id, desired)
        for item in desired:
            try:
                before = self._semantic.get_by_composite_key(
                    item.evidence_id,
                    self._embedding_model_name,
                    self._representation_version,
                )
                after = self._indexing.index_evidence(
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
            if before is None:
                result.inserted += 1
            elif (
                before.representation_hash == after.representation_hash
                and before.source_revision == after.source_revision
                and before.indexed_at == after.indexed_at
            ):
                # The underlying service reused the record untouched: a
                # no-op pass must not claim a write it did not make.
                result.unchanged += 1
            else:
                result.updated += 1
        return result

    def sync_organisation(
        self,
        *,
        meeting_id: Optional[str] = None,
        limit: int = DEFAULT_BACKFILL_LIMIT,
        cursor: Optional[str] = None,
    ) -> ReviewedFactOrganisationSync:
        """Reconcile existing meetings' reviewed facts, without re-extracting.

        This is the backfill for meetings that were extracted before the
        feature existed: their facts are already persisted, so they become
        searchable without running the extraction provider again.  The work
        is bounded by ``limit`` and never runs per request.

        The pass is progressive: meetings are paged in the repository's
        deterministic newest-first ``(meeting_date, meeting_id)`` order,
        and ``cursor`` (a previous page's ``next_cursor``) resumes
        strictly past the meetings already reconciled, so successive
        bounded calls cover every meeting without duplicates or omissions.
        A single-meeting request is exact and uncursored.  A malformed
        cursor is refused with :class:`ValueError`, which the API maps to
        HTTP 400.
        """
        if not self.enabled:
            return ReviewedFactOrganisationSync()
        if meeting_id:
            return ReviewedFactOrganisationSync(
                results=[self.sync_meeting(meeting_id)]
            )
        if self._meetings is None:
            return ReviewedFactOrganisationSync()
        bounded = max(1, min(int(limit), MAX_BACKFILL_LIMIT))
        before_date, before_id = _decode_cursor(cursor)
        meetings = self._meetings.list_meetings(
            limit=bounded + 1,
            before_date=before_date,
            before_id=before_id,
        )
        has_more = len(meetings) > bounded
        page = meetings[:bounded]
        results = [self.sync_meeting(meeting.meeting_id) for meeting in page]
        return ReviewedFactOrganisationSync(
            results=results,
            next_cursor=_encode_cursor(page[-1]) if has_more and page else None,
        )

    # -- internals ---------------------------------------------------------

    def _reviewed_fact_records(
        self,
        meeting_id: str,
        desired_ids: Optional[set[str]] = None,
    ) -> list:
        """The meeting's indexed reviewed-fact records, under every key.

        Discovery spans all embedding models and representation versions
        so cleanup cannot strand records beneath an inactive key.  The
        repository is tenant-scoped, so only this organisation's rows are
        ever visible here, and the reviewed-fact source-reference marker
        keeps observation-derived evidence out of the result.
        """
        records = self._semantic.list_all()
        return [
            record
            for record in records
            if (
                getattr(record, "meeting_id", None) == meeting_id
                or (
                    getattr(record, "meeting_id", None) is None
                    and desired_ids is not None
                    and getattr(record, "evidence_id", None) in desired_ids
                )
            )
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
