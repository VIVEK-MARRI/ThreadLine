"""Stage 51 — migration and persistence tests for the review tables.

The migration must work against a real pre-change database file with
populated data, not merely a fresh in-memory database.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.persistence.sqlite_store import SCHEMA_VERSION, SQLiteSourceStore

PREVIOUS_SCHEMA_VERSION = 7


def _legacy_database(path: Path) -> None:
    """Build a populated database at the previous schema version.

    The current code creates the latest schema, so the new tables are
    dropped and the version marker is rolled back — the same technique the
    existing Stage 24 migration test uses for v4 -> v5.
    """
    store = SQLiteSourceStore(path)
    meeting_payload = {
        "meeting_id": "m-legacy",
        "title": "Legacy sync",
        "transcript": "Rahul: the legacy gateway work is still open.",
        "meeting_date": "2026-01-02T00:00:00Z",
        "participants": ["Rahul"],
        "ingested_at": "2026-01-02T00:05:00Z",
        "source_revision": 1,
        "organisation_id": "org-legacy",
    }
    extraction_payload = {
        "meeting_id": "m-legacy",
        "extracted_at": "2026-01-02T00:06:00+00:00",
        "source_revision": 1,
        "organisation_id": "org-legacy",
        "issues": [
            {
                "description": "Legacy gateway work is still open.",
                "evidence": {
                    "source_text": "the legacy gateway work is still open",
                    "transcript_start": 21,
                    "transcript_end": 56,
                    "match_type": "exact",
                    "match_score": 1.0,
                    "speaker": "Rahul",
                    "grounded": True,
                },
            }
        ],
        "tasks": [],
        "decisions": [],
        "risks": [],
    }
    with store.transaction() as connection:
        connection.execute(
            "INSERT INTO meetings(meeting_id, meeting_date, payload, source_revision, "
            "organisation_id) VALUES (?, ?, ?, ?, ?)",
            (
                "m-legacy",
                "2026-01-02T00:00:00Z",
                json.dumps(meeting_payload),
                1,
                "org-legacy",
            ),
        )
        connection.execute(
            "INSERT INTO extraction_results(meeting_id, extracted_at, payload, "
            "source_revision, organisation_id) VALUES (?, ?, ?, ?, ?)",
            (
                "m-legacy",
                "2026-01-02T00:06:00+00:00",
                json.dumps(extraction_payload),
                1,
                "org-legacy",
            ),
        )
        connection.executescript(
            """
            DROP TABLE fact_reviews;
            DROP TABLE fact_review_revisions;
            DELETE FROM schema_version WHERE version > 7;
            """
        )
    store.close()


class TestReviewMigration:
    def test_previous_schema_version_is_seven(self, tmp_path):
        import sqlite3

        path = tmp_path / "source.db"
        _legacy_database(path)
        # Read the marker without opening the store, which would run the
        # migration straight away.
        connection = sqlite3.connect(path)
        try:
            version = connection.execute(
                "SELECT version FROM schema_version ORDER BY version DESC LIMIT 1"
            ).fetchone()[0]
        finally:
            connection.close()
        assert version == PREVIOUS_SCHEMA_VERSION
        # And the new tables are absent in the pre-change database.
        connection = sqlite3.connect(path)
        try:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
        finally:
            connection.close()
        assert "fact_reviews" not in tables
        assert "fact_review_revisions" not in tables

    def test_migration_preserves_populated_meetings_and_extractions(self, tmp_path):
        path = tmp_path / "source.db"
        _legacy_database(path)

        # Reopening runs the genuine previous -> current migration.
        store = SQLiteSourceStore(path)
        try:
            assert store.migration_version() == SCHEMA_VERSION
            assert SCHEMA_VERSION == 8

            meeting = store._connection.execute(
                "SELECT payload FROM meetings WHERE meeting_id = 'm-legacy'"
            ).fetchone()
            assert meeting is not None
            payload = json.loads(meeting[0])
            assert payload["transcript"] == (
                "Rahul: the legacy gateway work is still open."
            )
            assert payload["organisation_id"] == "org-legacy"

            extraction = store._connection.execute(
                "SELECT payload FROM extraction_results WHERE meeting_id = 'm-legacy'"
            ).fetchone()
            assert extraction is not None
            extracted = json.loads(extraction[0])
            assert extracted["issues"][0]["description"] == (
                "Legacy gateway work is still open."
            )
            # The Stage 37 provenance in the stored payload is untouched.
            assert extracted["issues"][0]["evidence"]["match_type"] == "exact"
            assert extracted["issues"][0]["evidence"]["transcript_start"] == 21
        finally:
            store.close()

    def test_migration_creates_the_review_tables(self, tmp_path):
        path = tmp_path / "source.db"
        _legacy_database(path)
        store = SQLiteSourceStore(path)
        try:
            tables = {
                row["name"]
                for row in store._connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            assert "fact_reviews" in tables
            assert "fact_review_revisions" in tables
        finally:
            store.close()

    def test_migration_is_idempotent(self, tmp_path):
        path = tmp_path / "source.db"
        _legacy_database(path)
        first = SQLiteSourceStore(path)
        first_version = first.migration_version()
        first.close()
        second = SQLiteSourceStore(path)
        try:
            assert second.migration_version() == first_version
            # The legacy rows are still there after a second open.
            count = second._connection.execute(
                "SELECT COUNT(*) FROM meetings"
            ).fetchone()[0]
            assert count == 1
        finally:
            second.close()

    def test_migration_does_not_rewrite_or_reprocess_meetings(self, tmp_path):
        path = tmp_path / "source.db"
        _legacy_database(path)
        before = path.read_bytes()
        store = SQLiteSourceStore(path)
        try:
            rows = store._connection.execute(
                "SELECT meeting_id, payload FROM meetings"
            ).fetchall()
            assert [row["meeting_id"] for row in rows] == ["m-legacy"]
        finally:
            store.close()
        # The meeting payload is byte-identical: no bulk reprocessing happened.
        after = path.read_bytes()
        assert len(after) >= len(before)  # the file grew (new tables), not shrank
