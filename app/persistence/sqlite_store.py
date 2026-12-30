"""Single-file SQLite source-of-truth store for ThreadLine.

SQLite is used because the project has no existing ORM or database stack.
All primary repositories share this one store and schema; derived intelligence
and the Stage 21 semantic JSON index remain separate derived data.
"""

from contextlib import contextmanager
import json
import sqlite3
from pathlib import Path
from threading import RLock
from typing import Iterator


SCHEMA_VERSION = 10


# Categories of extracted items that carry evidence.
_EVIDENCE_CATEGORIES = ("issues", "tasks", "decisions", "risks")


def _mark_legacy_evidence(payload: dict) -> bool:
    """Mark every provenance-free evidence object in a stored payload legacy.

    Returns True when the payload was modified.  Evidence that already
    carries provenance is left exactly as it is, so re-running the migration
    never rewrites verified records.
    """
    changed = False
    for category in _EVIDENCE_CATEGORIES:
        for item in payload.get(category) or []:
            if not isinstance(item, dict):
                continue
            evidence = item.get("evidence")
            if not isinstance(evidence, dict):
                continue
            if evidence.get("match_type") is not None:
                continue
            evidence["transcript_start"] = None
            evidence["transcript_end"] = None
            evidence["match_type"] = "legacy"
            evidence["match_score"] = None
            evidence["speaker"] = None
            evidence["grounded"] = False
            changed = True
    return changed


class SQLiteSourceStore:
    """Own one SQLite connection and apply an idempotent schema migration."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._connection = sqlite3.connect(
            self.path,
            check_same_thread=False,
            isolation_level=None,
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA journal_mode = WAL")
        # Serialize concurrent writers across connections/processes instead of
        # failing immediately with "database is locked".
        self._connection.execute("PRAGMA busy_timeout = 5000")
        self._migrate()

    @staticmethod
    def _execute_statements(connection: sqlite3.Connection, script: str) -> None:
        """Run DDL statements individually inside the caller's transaction.

        ``executescript`` implicitly commits any pending transaction, which
        breaks migration atomicity; ``execute`` keeps every statement under
        the enclosing ``BEGIN IMMEDIATE``.
        """
        for statement in script.split(";"):
            text = statement.strip()
            if text:
                connection.execute(text)

    def _migrate(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS schema_version "
                "(version INTEGER PRIMARY KEY)"
            )
            row = connection.execute(
                "SELECT version FROM schema_version ORDER BY version DESC LIMIT 1"
            ).fetchone()
            current = row[0] if row else 0
            if current < 1:
                self._execute_statements(connection,
                    """
                    CREATE TABLE IF NOT EXISTS meetings (
                        meeting_id TEXT PRIMARY KEY,
                        meeting_date TEXT NOT NULL,
                        payload TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS extraction_results (
                        meeting_id TEXT PRIMARY KEY REFERENCES meetings(meeting_id) ON DELETE CASCADE,
                        extracted_at TEXT NOT NULL,
                        payload TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS entities (
                        entity_id TEXT PRIMARY KEY,
                        entity_type TEXT NOT NULL,
                        canonical_name TEXT NOT NULL,
                        payload TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_entities_name
                        ON entities(entity_type, canonical_name);
                    CREATE TABLE IF NOT EXISTS entity_mentions (
                        mention_id TEXT PRIMARY KEY,
                        meeting_id TEXT NOT NULL REFERENCES meetings(meeting_id) ON DELETE CASCADE,
                        entity_id TEXT REFERENCES entities(entity_id) ON DELETE RESTRICT,
                        entity_type TEXT NOT NULL,
                        payload TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_mentions_meeting
                        ON entity_mentions(meeting_id);
                    CREATE INDEX IF NOT EXISTS idx_mentions_entity
                        ON entity_mentions(entity_id);
                    CREATE TABLE IF NOT EXISTS dependencies (
                        dependency_id TEXT PRIMARY KEY,
                        source_entity_id TEXT NOT NULL REFERENCES entities(entity_id) ON DELETE RESTRICT,
                        target_entity_id TEXT NOT NULL REFERENCES entities(entity_id) ON DELETE RESTRICT,
                        meeting_id TEXT NOT NULL REFERENCES meetings(meeting_id) ON DELETE CASCADE,
                        relationship_type TEXT NOT NULL,
                        payload TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_dependencies_source
                        ON dependencies(source_entity_id);
                    CREATE INDEX IF NOT EXISTS idx_dependencies_target
                        ON dependencies(target_entity_id);
                    INSERT OR IGNORE INTO schema_version(version) VALUES (1);
                    """
                )
                current = 1
            if current < 2:
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS background_jobs (
                        job_id TEXT PRIMARY KEY,
                        job_type TEXT NOT NULL,
                        payload_id TEXT NOT NULL,
                        status TEXT NOT NULL,
                        attempts INTEGER NOT NULL DEFAULT 0,
                        max_attempts INTEGER NOT NULL,
                        created_at TEXT NOT NULL,
                        started_at TEXT,
                        completed_at TEXT,
                        last_error TEXT,
                        error_type TEXT,
                        next_retry_at TEXT,
                        lease_until TEXT,
                        worker_id TEXT,
                        stage TEXT
                    )
                    """
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS idx_jobs_claim "
                    "ON background_jobs(status, next_retry_at, created_at)"
                )
                connection.execute("INSERT OR IGNORE INTO schema_version(version) VALUES (2)")
                current = 2
            if current < 3:
                connection.execute(
                    "ALTER TABLE meetings ADD COLUMN source_revision INTEGER NOT NULL DEFAULT 1"
                )
                connection.execute(
                    "ALTER TABLE background_jobs ADD COLUMN processing_revision TEXT"
                )
                connection.execute("INSERT OR IGNORE INTO schema_version(version) VALUES (3)")
                current = 3
            if current < 4:
                for _table, _column in (
                    ("entity_mentions", "source_revision"),
                    ("dependencies", "source_revision"),
                    ("extraction_results", "source_revision"),
                ):
                    _cols = {
                        row[1]
                        for row in connection.execute(
                            f"PRAGMA table_info({_table})"
                        ).fetchall()
                    }
                    if _column not in _cols:
                        connection.execute(
                            f"ALTER TABLE {_table} ADD COLUMN {_column} INTEGER NOT NULL DEFAULT 1"
                        )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS idx_mentions_meeting_revision "
                    "ON entity_mentions(meeting_id, source_revision)"
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS idx_dependencies_meeting_revision "
                    "ON dependencies(meeting_id, source_revision)"
                )
                connection.execute("INSERT OR IGNORE INTO schema_version(version) VALUES (4)")
                current = 4
            if current < 5:
                # Stage 24 tenant isolation.  Every tenant-owned table gains
                # organisation_id.  ADD COLUMN ... NOT NULL DEFAULT 'default'
                # is non-destructive: pre-tenant rows land in the explicit
                # bootstrap organisation ("default"), never in a real user's
                # organisation.  No FK to organisations(): legacy rows must
                # survive without a organisations row; scoping is enforced at
                # the repository boundary.
                for _table in (
                    "meetings",
                    "extraction_results",
                    "entities",
                    "entity_mentions",
                    "dependencies",
                    "background_jobs",
                ):
                    _cols = {
                        row[1]
                        for row in connection.execute(
                            f"PRAGMA table_info({_table})"
                        ).fetchall()
                    }
                    if "organisation_id" not in _cols:
                        connection.execute(
                            f"ALTER TABLE {_table} ADD COLUMN organisation_id "
                            "TEXT NOT NULL DEFAULT 'default'"
                        )
                # Backfill job tenant scope from the meeting each job processes
                # (payload_id == meeting_id for MEETING_PROCESSING).  Jobs
                # whose meeting is gone keep the bootstrap organisation.
                connection.execute(
                    "UPDATE background_jobs SET organisation_id = "
                    "(SELECT organisation_id FROM meetings "
                    "WHERE meetings.meeting_id = background_jobs.payload_id) "
                    "WHERE EXISTS (SELECT 1 FROM meetings "
                    "WHERE meetings.meeting_id = background_jobs.payload_id)"
                )
                for _index_ddl in (
                    "CREATE INDEX IF NOT EXISTS idx_meetings_org "
                    "ON meetings(organisation_id)",
                    "CREATE INDEX IF NOT EXISTS idx_entities_org_name "
                    "ON entities(organisation_id, entity_type, canonical_name)",
                    "CREATE INDEX IF NOT EXISTS idx_mentions_org_meeting "
                    "ON entity_mentions(organisation_id, meeting_id)",
                    "CREATE INDEX IF NOT EXISTS idx_mentions_org_entity "
                    "ON entity_mentions(organisation_id, entity_id)",
                    "CREATE INDEX IF NOT EXISTS idx_dependencies_org_source "
                    "ON dependencies(organisation_id, source_entity_id)",
                    "CREATE INDEX IF NOT EXISTS idx_dependencies_org_target "
                    "ON dependencies(organisation_id, target_entity_id)",
                    "CREATE INDEX IF NOT EXISTS idx_dependencies_org_meeting "
                    "ON dependencies(organisation_id, meeting_id)",
                    "CREATE INDEX IF NOT EXISTS idx_jobs_org_status "
                    "ON background_jobs(organisation_id, status, next_retry_at)",
                ):
                    connection.execute(_index_ddl)
                self._execute_statements(connection,
                    """
                    CREATE TABLE IF NOT EXISTS users (
                        user_id TEXT PRIMARY KEY,
                        email TEXT NOT NULL,
                        password_hash TEXT NOT NULL,
                        status TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email
                        ON users(email);
                    CREATE TABLE IF NOT EXISTS organisations (
                        organisation_id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        slug TEXT NOT NULL,
                        status TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE UNIQUE INDEX IF NOT EXISTS idx_organisations_slug
                        ON organisations(slug);
                    CREATE TABLE IF NOT EXISTS organisation_members (
                        member_id TEXT PRIMARY KEY,
                        organisation_id TEXT NOT NULL REFERENCES organisations(organisation_id) ON DELETE CASCADE,
                        user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                        role TEXT NOT NULL,
                        status TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    CREATE UNIQUE INDEX IF NOT EXISTS idx_members_org_user
                        ON organisation_members(organisation_id, user_id);
                    CREATE INDEX IF NOT EXISTS idx_members_user
                        ON organisation_members(user_id);
                    CREATE TABLE IF NOT EXISTS auth_sessions (
                        session_id TEXT PRIMARY KEY,
                        token_hash TEXT NOT NULL,
                        user_id TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                        created_at TEXT NOT NULL,
                        expires_at TEXT NOT NULL,
                        revoked_at TEXT
                    );
                    CREATE UNIQUE INDEX IF NOT EXISTS idx_sessions_token
                        ON auth_sessions(token_hash);
                    CREATE INDEX IF NOT EXISTS idx_sessions_user
                        ON auth_sessions(user_id);
                    CREATE TABLE IF NOT EXISTS auth_login_attempts (
                        attempt_id TEXT PRIMARY KEY,
                        email TEXT NOT NULL,
                        attempted_at TEXT NOT NULL,
                        success INTEGER NOT NULL DEFAULT 0
                    );
                    CREATE INDEX IF NOT EXISTS idx_attempts_email_time
                        ON auth_login_attempts(email, attempted_at);
                    CREATE TABLE IF NOT EXISTS security_events (
                        event_id TEXT PRIMARY KEY,
                        occurred_at TEXT NOT NULL,
                        event_type TEXT NOT NULL,
                        user_id TEXT,
                        organisation_id TEXT,
                        detail TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_security_events_time
                        ON security_events(occurred_at);
                    """
                )
                connection.execute("INSERT OR IGNORE INTO schema_version(version) VALUES (5)")
            if current < 6:
                # Stage 34 proactive intelligence.  Durable per-scan result
                # payload on the job row itself (no new tables): the scan
                # handler writes a JSON summary (observed source watermark,
                # deterministic signal IDs, new-signal IDs) via
                # record_scan_result; later scans and the scan-status
                # endpoint read it back.  Nullable TEXT: pre-Stage-34 rows
                # and readers stay valid; absence of a summary simply means
                # "no scan result recorded".
                connection.execute(
                    "ALTER TABLE background_jobs ADD COLUMN result_summary TEXT"
                )
                connection.execute("INSERT OR IGNORE INTO schema_version(version) VALUES (6)")
                current = 6
            if current < 7:
                # Stage 37 evidence grounding.  Extraction evidence stored
                # before grounding existed carries no provenance: its excerpt
                # was never located in the transcript, so it was never
                # verified.  The migration records that honestly — every
                # pre-existing evidence object is marked 'legacy' with null
                # offsets and grounded=false.  No offsets are fabricated and
                # no legacy record is claimed to be verified.  The rows and
                # their extracted content are preserved unchanged otherwise.
                rows = connection.execute(
                    "SELECT meeting_id, payload FROM extraction_results"
                ).fetchall()
                for row in rows:
                    try:
                        payload = json.loads(row[1])
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(payload, dict):
                        continue
                    changed = _mark_legacy_evidence(payload)
                    if changed:
                        connection.execute(
                            "UPDATE extraction_results SET payload = ? WHERE meeting_id = ?",
                            (json.dumps(payload, sort_keys=True), row[0]),
                        )
                connection.execute("INSERT OR IGNORE INTO schema_version(version) VALUES (7)")
                current = 7
            if current < 8:
                # Stage 51 human-in-the-loop review.  Two tables:
                #   fact_reviews           - the CURRENT review state of one
                #                            extracted fact (one row per fact)
                #   fact_review_revisions  - the APPEND-ONLY history of
                #                            human decisions (one row per
                #                            decision, never overwritten)
                #
                # The original extraction record is untouched: a review
                # decision is stored beside it, never written over it.  The
                # evidence excerpt is held once, on the state row; revisions
                # reference the evidence span instead of duplicating
                # transcript text.
                self._execute_statements(connection,
                    """
                    CREATE TABLE IF NOT EXISTS fact_reviews (
                        fact_id TEXT NOT NULL,
                        organisation_id TEXT NOT NULL,
                        meeting_id TEXT NOT NULL REFERENCES meetings(meeting_id) ON DELETE CASCADE,
                        fact_type TEXT NOT NULL,
                        status TEXT NOT NULL,
                        effective_values TEXT NOT NULL,
                        original_values TEXT NOT NULL,
                        evidence_excerpt TEXT NOT NULL,
                        evidence_start INTEGER,
                        evidence_end INTEGER,
                        match_type TEXT,
                        match_score REAL,
                        speaker TEXT,
                        grounded INTEGER NOT NULL DEFAULT 0,
                        legacy INTEGER NOT NULL DEFAULT 0,
                        source_revision INTEGER NOT NULL DEFAULT 1,
                        reviewer_user_id TEXT,
                        reviewed_at TEXT,
                        reason TEXT,
                        revision_version INTEGER NOT NULL DEFAULT 1,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY (organisation_id, fact_id)
                    );
                    CREATE INDEX IF NOT EXISTS idx_fact_reviews_meeting
                        ON fact_reviews(organisation_id, meeting_id);
                    CREATE INDEX IF NOT EXISTS idx_fact_reviews_status
                        ON fact_reviews(organisation_id, status);
                    CREATE TABLE IF NOT EXISTS fact_review_revisions (
                        revision_id TEXT PRIMARY KEY,
                        fact_id TEXT NOT NULL,
                        organisation_id TEXT NOT NULL,
                        meeting_id TEXT NOT NULL,
                        fact_type TEXT NOT NULL,
                        sequence INTEGER NOT NULL,
                        action TEXT NOT NULL,
                        resulting_status TEXT NOT NULL,
                        reviewer_user_id TEXT,
                        reviewed_at TEXT NOT NULL,
                        reason TEXT,
                        previous_values TEXT NOT NULL,
                        resulting_values TEXT NOT NULL,
                        evidence_start INTEGER,
                        evidence_end INTEGER,
                        source_revision INTEGER NOT NULL DEFAULT 1,
                        created_at TEXT NOT NULL,
                        UNIQUE (organisation_id, fact_id, sequence)
                    );
                    CREATE INDEX IF NOT EXISTS idx_fact_review_revisions_fact
                        ON fact_review_revisions(organisation_id, fact_id, sequence);
                    """
                )
                connection.execute("INSERT OR IGNORE INTO schema_version(version) VALUES (8)")
                current = 8
            if current < 9:
                # Audit-hardening: record the client IP on login attempts so a
                # distributed spray of unknown emails cannot bypass the
                # per-email throttle and exhaust PBKDF2 CPU.
                columns = {
                    row[1] for row in connection.execute("PRAGMA table_info(auth_login_attempts)")
                }
                if "ip" not in columns:
                    connection.execute(
                        "ALTER TABLE auth_login_attempts ADD COLUMN ip TEXT"
                    )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS idx_attempts_ip_time "
                    "ON auth_login_attempts(ip, attempted_at)"
                )
                connection.execute("INSERT OR IGNORE INTO schema_version(version) VALUES (9)")
                current = 9
            if current < 10:
                # Enforce composite tenant/meeting integrity for fact review
                # state and history.  Existing invalid rows are normalised or
                # removed before the new constraints are installed.
                connection.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_meetings_org_id "
                    "ON meetings(organisation_id, meeting_id)"
                )
                self._execute_statements(connection,
                    """
                    DROP TABLE IF EXISTS fact_review_revisions_v10;
                    DROP TABLE IF EXISTS fact_reviews_v10;
                    CREATE TABLE fact_reviews_v10 (
                        fact_id TEXT NOT NULL,
                        organisation_id TEXT NOT NULL,
                        meeting_id TEXT NOT NULL,
                        fact_type TEXT NOT NULL,
                        status TEXT NOT NULL,
                        effective_values TEXT NOT NULL,
                        original_values TEXT NOT NULL,
                        evidence_excerpt TEXT NOT NULL,
                        evidence_start INTEGER,
                        evidence_end INTEGER,
                        match_type TEXT,
                        match_score REAL,
                        speaker TEXT,
                        grounded INTEGER NOT NULL DEFAULT 0,
                        legacy INTEGER NOT NULL DEFAULT 0,
                        source_revision INTEGER NOT NULL DEFAULT 1,
                        reviewer_user_id TEXT,
                        reviewed_at TEXT,
                        reason TEXT,
                        revision_version INTEGER NOT NULL DEFAULT 1,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY (organisation_id, fact_id),
                        FOREIGN KEY (organisation_id, meeting_id)
                            REFERENCES meetings(organisation_id, meeting_id)
                            ON DELETE CASCADE
                    );
                    CREATE TABLE fact_review_revisions_v10 (
                        revision_id TEXT PRIMARY KEY,
                        fact_id TEXT NOT NULL,
                        organisation_id TEXT NOT NULL,
                        meeting_id TEXT NOT NULL,
                        fact_type TEXT NOT NULL,
                        sequence INTEGER NOT NULL,
                        action TEXT NOT NULL,
                        resulting_status TEXT NOT NULL,
                        reviewer_user_id TEXT,
                        reviewed_at TEXT NOT NULL,
                        reason TEXT,
                        previous_values TEXT NOT NULL,
                        resulting_values TEXT NOT NULL,
                        evidence_start INTEGER,
                        evidence_end INTEGER,
                        source_revision INTEGER NOT NULL DEFAULT 1,
                        created_at TEXT NOT NULL,
                        UNIQUE (organisation_id, fact_id, sequence),
                        FOREIGN KEY (organisation_id, meeting_id)
                            REFERENCES meetings(organisation_id, meeting_id)
                            ON DELETE CASCADE,
                        FOREIGN KEY (organisation_id, fact_id)
                            REFERENCES fact_reviews_v10(organisation_id, fact_id)
                            ON DELETE CASCADE
                    );
                    """
                )
                connection.execute(
                    """
                    INSERT INTO fact_reviews_v10 (
                        fact_id, organisation_id, meeting_id, fact_type, status,
                        effective_values, original_values, evidence_excerpt,
                        evidence_start, evidence_end, match_type, match_score, speaker,
                        grounded, legacy, source_revision, reviewer_user_id, reviewed_at,
                        reason, revision_version, created_at, updated_at
                    )
                    SELECT
                        r.fact_id,
                        m.organisation_id,
                        r.meeting_id,
                        r.fact_type,
                        r.status,
                        r.effective_values,
                        r.original_values,
                        r.evidence_excerpt,
                        r.evidence_start,
                        r.evidence_end,
                        r.match_type,
                        r.match_score,
                        r.speaker,
                        r.grounded,
                        r.legacy,
                        r.source_revision,
                        r.reviewer_user_id,
                        r.reviewed_at,
                        r.reason,
                        r.revision_version,
                        r.created_at,
                        r.updated_at
                    FROM fact_reviews r
                    JOIN meetings m ON m.meeting_id = r.meeting_id
                    """
                )
                connection.execute(
                    """
                    INSERT INTO fact_review_revisions_v10 (
                        revision_id, fact_id, organisation_id, meeting_id, fact_type,
                        sequence, action, resulting_status, reviewer_user_id, reviewed_at,
                        reason, previous_values, resulting_values, evidence_start,
                        evidence_end, source_revision, created_at
                    )
                    SELECT
                        rv.revision_id,
                        rv.fact_id,
                        m.organisation_id,
                        rv.meeting_id,
                        rv.fact_type,
                        rv.sequence,
                        rv.action,
                        rv.resulting_status,
                        rv.reviewer_user_id,
                        rv.reviewed_at,
                        rv.reason,
                        rv.previous_values,
                        rv.resulting_values,
                        rv.evidence_start,
                        rv.evidence_end,
                        rv.source_revision,
                        rv.created_at
                    FROM fact_review_revisions rv
                    JOIN meetings m ON m.meeting_id = rv.meeting_id
                    JOIN fact_reviews_v10 r
                      ON r.organisation_id = m.organisation_id
                     AND r.fact_id = rv.fact_id
                    """
                )
                connection.execute("DROP TABLE fact_review_revisions")
                connection.execute("DROP TABLE fact_reviews")
                connection.execute("ALTER TABLE fact_reviews_v10 RENAME TO fact_reviews")
                connection.execute(
                    "ALTER TABLE fact_review_revisions_v10 RENAME TO fact_review_revisions"
                )
                self._execute_statements(connection,
                    """
                    CREATE INDEX IF NOT EXISTS idx_fact_reviews_meeting
                        ON fact_reviews(organisation_id, meeting_id);
                    CREATE INDEX IF NOT EXISTS idx_fact_reviews_status
                        ON fact_reviews(organisation_id, status);
                    CREATE INDEX IF NOT EXISTS idx_fact_review_revisions_fact
                        ON fact_review_revisions(organisation_id, fact_id, sequence);
                    """
                )
                connection.execute("INSERT OR IGNORE INTO schema_version(version) VALUES (10)")
                current = 10

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                yield self._connection
            except Exception:
                self._connection.rollback()
                raise
            else:
                self._connection.commit()

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """Serialize reads against the single shared connection's writer."""
        with self._lock:
            yield self._connection

    def fetch_one(self, sql: str, params: tuple = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._connection.execute(sql, params).fetchone()

    def fetch_all(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._connection.execute(sql, params).fetchall()

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def health(self) -> bool:
        try:
            with self._lock:
                self._connection.execute("SELECT 1").fetchone()
            return True
        except sqlite3.Error:
            return False

    def migration_version(self) -> int:
        with self._lock:
            row = self._connection.execute(
                "SELECT version FROM schema_version ORDER BY version DESC LIMIT 1"
            ).fetchone()
        return int(row[0]) if row else 0
