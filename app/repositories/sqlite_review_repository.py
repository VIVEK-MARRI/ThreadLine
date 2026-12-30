"""SQLite fact review repository (Stage 51).

Stores the current review state of each extracted fact and the append-only
history of human decisions.  Both are written in one transaction, and the
state write is guarded by an optimistic ``revision_version`` check so a
concurrent or stale review can never silently overwrite a newer decision.
"""

from __future__ import annotations

import json
from typing import Optional

from app.models.review import ReviewRevision, ReviewState
from app.repositories.review_repository import (
    AbstractFactReviewRepository,
    StaleReviewWriteError,
)
from app.persistence.sqlite_store import SQLiteSourceStore


def _row_to_state(row) -> ReviewState:
    return ReviewState(
        fact_id=row["fact_id"],
        meeting_id=row["meeting_id"],
        organisation_id=row["organisation_id"],
        fact_type=row["fact_type"],
        status=row["status"],
        effective_values=json.loads(row["effective_values"]),
        original_values=json.loads(row["original_values"]),
        evidence_excerpt=row["evidence_excerpt"] or "",
        evidence_start=row["evidence_start"],
        evidence_end=row["evidence_end"],
        match_type=row["match_type"],
        match_score=row["match_score"],
        speaker=row["speaker"],
        grounded=bool(row["grounded"]),
        legacy=bool(row["legacy"]),
        source_revision=int(row["source_revision"] or 1),
        reviewer_user_id=row["reviewer_user_id"],
        reviewed_at=row["reviewed_at"],
        reason=row["reason"],
        revision_version=int(row["revision_version"] or 1),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _row_to_revision(row) -> ReviewRevision:
    return ReviewRevision(
        revision_id=row["revision_id"],
        fact_id=row["fact_id"],
        meeting_id=row["meeting_id"],
        organisation_id=row["organisation_id"],
        fact_type=row["fact_type"],
        sequence=int(row["sequence"]),
        action=row["action"],
        resulting_status=row["resulting_status"],
        reviewer_user_id=row["reviewer_user_id"],
        reviewed_at=row["reviewed_at"],
        reason=row["reason"],
        previous_values=json.loads(row["previous_values"]),
        resulting_values=json.loads(row["resulting_values"]),
        evidence_start=row["evidence_start"],
        evidence_end=row["evidence_end"],
        source_revision=int(row["source_revision"] or 1),
        created_at=row["created_at"],
    )


class SQLiteFactReviewRepository(AbstractFactReviewRepository):
    """Durable review state and revision history in the shared store."""

    def __init__(self, store: SQLiteSourceStore) -> None:
        self._store = store

    # -- state ------------------------------------------------------------

    def get_state(self, fact_id: str) -> Optional[ReviewState]:
        row = self._store.fetch_one(
            "SELECT * FROM fact_reviews WHERE fact_id = ? ORDER BY organisation_id LIMIT 1",
            (fact_id,),
        )
        return _row_to_state(row) if row else None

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
        clauses: list[str] = []
        args: list = []
        if meeting_id is not None:
            clauses.append("meeting_id = ?")
            args.append(meeting_id)
        if organisation_id is not None:
            clauses.append("organisation_id = ?")
            args.append(organisation_id)
        if status is not None:
            clauses.append("status = ?")
            args.append(status)
        if fact_type is not None:
            clauses.append("fact_type = ?")
            args.append(fact_type)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        args.extend([limit, offset])
        rows = self._store.fetch_all(
            "SELECT * FROM fact_reviews"
            + where
            + " ORDER BY meeting_id, fact_type, fact_id LIMIT ? OFFSET ?",
            args,
        )
        return [_row_to_state(row) for row in rows]

    def count_states(
        self,
        *,
        meeting_id: Optional[str] = None,
        organisation_id: Optional[str] = None,
        status: Optional[str] = None,
        fact_type: Optional[str] = None,
    ) -> int:
        clauses: list[str] = []
        args: list = []
        if meeting_id is not None:
            clauses.append("meeting_id = ?")
            args.append(meeting_id)
        if organisation_id is not None:
            clauses.append("organisation_id = ?")
            args.append(organisation_id)
        if status is not None:
            clauses.append("status = ?")
            args.append(status)
        if fact_type is not None:
            clauses.append("fact_type = ?")
            args.append(fact_type)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        row = self._store.fetch_one(
            "SELECT COUNT(*) FROM fact_reviews" + where,
            tuple(args),
        )
        return int(row[0]) if row else 0

    # -- revisions --------------------------------------------------------

    def append_revision(self, revision: ReviewRevision) -> None:
        with self._store.transaction() as connection:
            self._insert_revision(connection, revision)

    def list_revisions(self, fact_id: str) -> list[ReviewRevision]:
        rows = self._store.fetch_all(
            "SELECT * FROM fact_review_revisions WHERE fact_id = ? "
            "ORDER BY organisation_id, sequence",
            (fact_id,),
        )
        return [_row_to_revision(row) for row in rows]

    def get_revision(self, revision_id: str) -> Optional[ReviewRevision]:
        row = self._store.fetch_one(
            "SELECT * FROM fact_review_revisions WHERE revision_id = ?",
            (revision_id,),
        )
        return _row_to_revision(row) if row else None

    # -- atomic write -----------------------------------------------------

    def apply_review(
        self,
        state: ReviewState,
        revision: ReviewRevision,
        *,
        expected_version: int,
    ) -> None:
        """Write the state and append the revision in one transaction."""
        with self._store.transaction() as connection:
            row = connection.execute(
                "SELECT revision_version FROM fact_reviews "
                "WHERE organisation_id = ? AND fact_id = ?",
                (state.organisation_id, state.fact_id),
            ).fetchone()
            current_version = int(row["revision_version"]) if row else 0
            if current_version != expected_version:
                raise StaleReviewWriteError(
                    f"fact '{state.fact_id}' was modified concurrently: "
                    f"expected revision version {expected_version}, "
                    f"stored version {current_version}"
                )
            connection.execute(
                "INSERT INTO fact_reviews("
                "fact_id, organisation_id, meeting_id, fact_type, status, "
                "effective_values, original_values, evidence_excerpt, "
                "evidence_start, evidence_end, match_type, match_score, speaker, "
                "grounded, legacy, source_revision, reviewer_user_id, reviewed_at, "
                "reason, revision_version, created_at, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(organisation_id, fact_id) DO UPDATE SET "
                "status=excluded.status, effective_values=excluded.effective_values, "
                "original_values=excluded.original_values, "
                "evidence_excerpt=excluded.evidence_excerpt, "
                "evidence_start=excluded.evidence_start, "
                "evidence_end=excluded.evidence_end, match_type=excluded.match_type, "
                "match_score=excluded.match_score, speaker=excluded.speaker, "
                "grounded=excluded.grounded, legacy=excluded.legacy, "
                "source_revision=excluded.source_revision, "
                "reviewer_user_id=excluded.reviewer_user_id, "
                "reviewed_at=excluded.reviewed_at, reason=excluded.reason, "
                "revision_version=excluded.revision_version, "
                "updated_at=excluded.updated_at",
                (
                    state.fact_id,
                    state.organisation_id,
                    state.meeting_id,
                    state.fact_type,
                    state.status.value,
                    json.dumps(state.effective_values, sort_keys=True),
                    json.dumps(state.original_values, sort_keys=True),
                    state.evidence_excerpt,
                    state.evidence_start,
                    state.evidence_end,
                    state.match_type,
                    state.match_score,
                    state.speaker,
                    1 if state.grounded else 0,
                    1 if state.legacy else 0,
                    state.source_revision,
                    state.reviewer_user_id,
                    state.reviewed_at.isoformat() if state.reviewed_at else None,
                    state.reason,
                    state.revision_version,
                    state.created_at.isoformat(),
                    state.updated_at.isoformat(),
                ),
            )
            self._insert_revision(connection, revision)

    @staticmethod
    def _insert_revision(connection, revision: ReviewRevision) -> None:
        connection.execute(
            "INSERT INTO fact_review_revisions("
            "revision_id, fact_id, organisation_id, meeting_id, fact_type, sequence, "
            "action, resulting_status, reviewer_user_id, reviewed_at, reason, "
            "previous_values, resulting_values, evidence_start, evidence_end, "
            "source_revision, created_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                revision.revision_id,
                revision.fact_id,
                revision.organisation_id,
                revision.meeting_id,
                revision.fact_type,
                revision.sequence,
                revision.action.value,
                revision.resulting_status.value,
                revision.reviewer_user_id,
                revision.reviewed_at.isoformat(),
                revision.reason,
                json.dumps(revision.previous_values, sort_keys=True),
                json.dumps(revision.resulting_values, sort_keys=True),
                revision.evidence_start,
                revision.evidence_end,
                revision.source_revision,
                revision.created_at.isoformat(),
            ),
        )
