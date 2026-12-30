"""Final audit remediation regressions (Batch A).

Covers: SPA fallback classification, auth singleton locking,
WWW-Authenticate on 401s, service-layer organisation helpers (no ``_repo``
reach-through from route modules), review error logging without content
leakage, exact review counts, suspended-org oracle closing, schema v10
composite FK integrity, strict sync cursors, meeting-less reviewed-fact
cleanup, and bounded session/security-event retention.
"""

from __future__ import annotations

import base64
import json
import logging
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import auth as auth_api
from app.api.reviews import _translate
from app.auth.models import (
    AuthSession,
    OrganisationStatus,
    SecurityEvent,
    SecurityEventType,
    User,
    UserStatus,
)
from app.auth.service import AuthService
from app.core.config import Settings
from app.main import _FRONTEND_DIST, _frontend_path_kind, app
from app.models.review import ReviewAction, ReviewRevision, ReviewState, ReviewStatus
from app.persistence.sqlite_store import SCHEMA_VERSION, SQLiteSourceStore
from app.repositories.auth_repositories import (
    InMemoryAuthRepository,
    SQLiteAuthRepository,
)
from app.repositories.review_repository import InMemoryFactReviewRepository
from app.repositories.scoped_repositories import ScopedFactReviewRepository
from app.repositories.sqlite_review_repository import SQLiteFactReviewRepository
from app.services.review_service import FactReviewService
from app.services.reviewed_fact_index_service import (
    ReviewedFactIndexService,
    _decode_cursor,
    _encode_cursor,
)
from app.services.reviewed_fact_adapter import REVIEWED_FACT_SOURCE_PREFIX

NOW = datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc)

_CREATED = {"users": [], "orgs": []}


def _tag(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


@pytest.fixture()
def client():
    return TestClient(app)


@pytest.fixture(autouse=True)
def _restore_open_bootstrap():
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()
    repo = auth_api.get_auth_repository()
    for org_id in _CREATED["orgs"]:
        try:
            repo.delete_organisation(org_id)
        except Exception:
            pass
    for user_id in _CREATED["users"]:
        try:
            repo.delete_user(user_id)
        except Exception:
            pass
    _CREATED["users"].clear()
    _CREATED["orgs"].clear()
    assert repo.user_count() == 0


def _bootstrap(client):
    response = client.post(
        "/api/v1/auth/bootstrap",
        json={
            "organisation_name": "Org",
            "slug": _tag("org"),
            "admin_email": f"{_tag('admin')}@x.io",
            "password": "strong-password-1",
        },
    )
    assert response.status_code == 201, response.text
    data = response.json()
    _CREATED["users"].append(data["user"]["user_id"])
    _CREATED["orgs"].append(data["organisation"]["organisation_id"])
    return data


def _headers(token, org_id=None):
    headers = {"Authorization": f"Bearer {token}"}
    if org_id is not None:
        headers["X-Organisation-ID"] = org_id
    return headers


def _state(fact_id, org="org-a", meeting="m-1", fact_type="issue", status=ReviewStatus.PROPOSED):
    return ReviewState(
        fact_id=fact_id,
        meeting_id=meeting,
        organisation_id=org,
        fact_type=fact_type,
        status=status,
        effective_values={"description": "d"},
        original_values={"description": "d"},
        evidence_excerpt="evidence text",
        created_at=NOW,
        updated_at=NOW,
    )


def _revision(fact_id, org="org-a", meeting="m-1"):
    return ReviewRevision(
        revision_id=str(uuid.uuid4()),
        fact_id=fact_id,
        meeting_id=meeting,
        organisation_id=org,
        fact_type="issue",
        sequence=1,
        action=ReviewAction.CONFIRMED,
        resulting_status=ReviewStatus.CONFIRMED,
        reviewed_at=NOW,
        created_at=NOW,
    )


# ---------------------------------------------------------------------------
# A1: SPA fallback
# ---------------------------------------------------------------------------


class TestSpaFallbackClassification:
    @pytest.mark.parametrize(
        ("path", "kind"),
        [
            ("", "spa"),
            ("app/dashboard", "spa"),
            ("healthcheck", "spa"),
            ("api", "system"),
            ("api/v1/unknown", "system"),
            ("health", "system"),
            ("health/", "system"),
            ("docs", "system"),
            ("docs/index.html", "system"),
            ("redoc", "system"),
            ("openapi.json", "system"),
            ("favicon.ico", "static"),
            ("robots.txt", "static"),
            ("assets/index-abc123.js", "static"),
            ("some/page.png", "static"),
        ],
    )
    def test_path_kind(self, path, kind):
        assert _frontend_path_kind(path) == kind

    def test_unknown_api_path_is_json_404(self, client):
        response = client.get("/api/v1/definitely-not-a-route")
        assert response.status_code == 404
        assert response.json() == {"detail": "Not Found"}

    def test_missing_root_static_file_is_404_not_spa(self, client):
        if _FRONTEND_DIST is None:
            pytest.skip("frontend bundle not built")
        response = client.get("/definitely-missing-favicon.ico")
        assert response.status_code == 404

    def test_missing_asset_is_404_not_spa(self, client):
        if _FRONTEND_DIST is None:
            pytest.skip("frontend bundle not built")
        response = client.get("/assets/definitely-missing.js")
        assert response.status_code == 404

    def test_spa_route_serves_shell(self, client):
        if _FRONTEND_DIST is None:
            pytest.skip("frontend bundle not built")
        response = client.get("/app/dashboard")
        assert response.status_code == 200


# ---------------------------------------------------------------------------
# A2: auth singleton locking
# ---------------------------------------------------------------------------


class TestAuthSingletonLocking:
    def test_concurrent_repository_build_happens_once(self, monkeypatch):
        builds = []
        original = auth_api._build_auth_repository

        def counting_build():
            builds.append(1)
            return original()

        monkeypatch.setattr(auth_api, "_build_auth_repository", counting_build)
        monkeypatch.setattr(auth_api, "_auth_repository", None)
        results = []

        def grab():
            results.append(auth_api.get_auth_repository())

        threads = [threading.Thread(target=grab) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert len(builds) == 1
        assert all(item is results[0] for item in results)

    def test_concurrent_service_build_happens_once(self, monkeypatch):
        monkeypatch.setattr(auth_api, "_auth_service", None)
        results = []

        def grab():
            results.append(auth_api.get_auth_service())

        threads = [threading.Thread(target=grab) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert all(item is results[0] for item in results)


# ---------------------------------------------------------------------------
# A3: WWW-Authenticate
# ---------------------------------------------------------------------------


class TestWwwAuthenticate:
    def test_helper_sets_challenge(self):
        exc = auth_api.unauthenticated_http_exception("authentication required")
        assert exc.status_code == 401
        assert exc.headers == {"WWW-Authenticate": "Bearer"}

    def test_protected_route_401_carries_challenge(self, client):
        _bootstrap(client)  # closes open bootstrap
        response = client.get("/api/v1/meetings")
        assert response.status_code == 401
        assert response.headers.get("www-authenticate") == "Bearer"

    def test_invalid_token_401_carries_challenge(self, client):
        _bootstrap(client)
        response = client.get(
            "/api/v1/meetings", headers={"Authorization": "Bearer not-a-token"}
        )
        assert response.status_code == 401
        assert response.headers.get("www-authenticate") == "Bearer"

    def test_login_failure_401_carries_challenge(self, client):
        _bootstrap(client)
        response = client.post(
            "/api/v1/auth/login",
            json={"email": "nobody@x.io", "password": "whatever-123"},
        )
        assert response.status_code == 401
        assert response.headers.get("www-authenticate") == "Bearer"


# ---------------------------------------------------------------------------
# A4: service-layer organisation helpers
# ---------------------------------------------------------------------------


class TestAuthServiceOrganisationHelpers:
    def _service(self):
        repo = InMemoryAuthRepository(clock=lambda: NOW)
        service = AuthService(
            repo, clock=lambda: NOW, pbkdf2_iterations=10_000
        )
        _user, organisation, _token = service.bootstrap_first_organisation(
            organisation_name="Acme",
            slug="acme",
            admin_email="owner@x.io",
            password="strong-password-1",
        )
        return service, organisation

    def test_rename_validates_and_persists(self):
        service, organisation = self._service()
        updated = service.rename_organisation(
            organisation.organisation_id, "Acme Renamed"
        )
        assert updated.name == "Acme Renamed"
        assert service.get_organisation(organisation.organisation_id).name == (
            "Acme Renamed"
        )

    def test_rename_rejects_blank_and_unknown(self):
        service, organisation = self._service()
        with pytest.raises(ValueError):
            service.rename_organisation(organisation.organisation_id, "   ")
        with pytest.raises(KeyError):
            service.rename_organisation("no-such-org", "New name")

    def test_lookup_helpers(self):
        service, organisation = self._service()
        owner = service.get_user_by_email("owner@x.io")
        assert owner is not None
        membership = service.get_membership(organisation.organisation_id, owner.user_id)
        assert membership is not None
        members = service.list_members(organisation.organisation_id)
        assert [m.user_id for m in members] == [owner.user_id]

    def test_route_modules_do_not_reach_into_repo(self):
        for relative in ("app/api/organisations.py", "app/api/auth.py"):
            text = (Path(__file__).resolve().parent.parent / relative).read_text(
                encoding="utf-8"
            )
            assert "service._repo" not in text, f"{relative} reaches into the service repo"
            assert "get_auth_service()._repo" not in text


# ---------------------------------------------------------------------------
# A7: suspended-org oracle
# ---------------------------------------------------------------------------


class TestSuspendedOrgOracle:
    def test_suspended_org_is_indistinguishable_from_missing(self, client):
        boot = _bootstrap(client)
        token = boot["token"]["access_token"]
        org_id = boot["organisation"]["organisation_id"]
        repo = auth_api.get_auth_repository()
        org = repo.get_organisation(org_id)
        repo.update_organisation(
            org.model_copy(update={"status": OrganisationStatus.SUSPENDED})
        )
        as_member = client.get(
            f"/api/v1/orgs/{org_id}", headers=_headers(token, org_id)
        )
        assert as_member.status_code == 404
        assert as_member.json() == {"detail": "organisation not found"}

        # A second, active org owner probing the suspended id gets the same.
        other = client.post(
            "/api/v1/orgs",
            json={"name": "Other", "slug": _tag("org")},
            headers=_headers(token),
        )
        assert other.status_code == 201, other.text
        _CREATED["orgs"].append(other.json()["organisation_id"])
        as_stranger = client.get(
            f"/api/v1/orgs/{org_id}",
            headers=_headers(token, other.json()["organisation_id"]),
        )
        # The stranger resolves against the path org, not the header org.
        assert as_stranger.status_code == 404
        missing = client.get(
            "/api/v1/orgs/no-such-organisation-id",
            headers=_headers(token, other.json()["organisation_id"]),
        )
        assert missing.status_code == 404
        assert missing.json() == as_stranger.json()


# ---------------------------------------------------------------------------
# A5: review error logging
# ---------------------------------------------------------------------------


class TestReviewErrorLogging:
    def test_unexpected_error_is_logged_without_content(self, caplog):
        with caplog.at_level(logging.ERROR, logger="app.api.reviews"):
            exc = _translate(RuntimeError("sensitive excerpt text"))
        assert exc.status_code == 500
        assert exc.detail == "review failed"
        assert "sensitive excerpt text" not in caplog.text
        assert any("RuntimeError" in r.getMessage() or r.exc_info for r in caplog.records)

    def test_known_errors_are_not_logged_as_unexpected(self, caplog):
        from app.services.review_service import FactNotFoundError

        with caplog.at_level(logging.ERROR, logger="app.api.reviews"):
            exc = _translate(FactNotFoundError("fact 'x' not found"))
        assert exc.status_code == 404
        assert "unexpected" not in caplog.text.lower()


# ---------------------------------------------------------------------------
# A6: exact counts
# ---------------------------------------------------------------------------


class TestExactReviewCounts:
    def test_in_memory_count_beyond_ten_thousand(self):
        repo = InMemoryFactReviewRepository()
        for index in range(10_001):
            state = _state(f"fact-{index}")
            repo.apply_review(state, _revision(state.fact_id), expected_version=0)
        assert repo.count_states(meeting_id="m-1") == 10_001
        assert repo.count_states(meeting_id="m-1", fact_type="task") == 0
        assert repo.count_states(meeting_id="other") == 0

    def test_sqlite_count(self, tmp_path):
        store = SQLiteSourceStore(tmp_path / "source.db")
        try:
            with store.transaction() as connection:
                connection.execute(
                    "INSERT INTO meetings(meeting_id, meeting_date, payload, "
                    "source_revision, organisation_id) VALUES (?, ?, ?, ?, ?)",
                    ("m-1", "2026-01-01", "{}", 1, "org-a"),
                )
            repo = SQLiteFactReviewRepository(store)
            for index in range(3):
                state = _state(
                    f"fact-{index}",
                    status=ReviewStatus.CONFIRMED,
                )
                repo.apply_review(state, _revision(state.fact_id), expected_version=0)
            assert repo.count_states(meeting_id="m-1") == 3
            assert repo.count_states(meeting_id="m-1", status="confirmed") == 3
            assert repo.count_states(organisation_id="org-b") == 0
        finally:
            store.close()

    def test_scoped_count_pins_organisation(self):
        inner = InMemoryFactReviewRepository()
        for index in range(2):
            state = _state(f"fact-{index}")
            inner.apply_review(state, _revision(state.fact_id), expected_version=0)
        other = _state("fact-x", org="org-b")
        inner.apply_review(other, _revision("fact-x", org="org-b"), expected_version=0)
        scoped = ScopedFactReviewRepository(inner, "org-a")
        assert scoped.count_states(meeting_id="m-1") == 2
        assert scoped.count_states(meeting_id="m-1", organisation_id="org-b") == 2

    def test_service_count(self):
        repo = InMemoryFactReviewRepository()
        for index in range(2):
            state = _state(f"fact-{index}")
            repo.apply_review(state, _revision(state.fact_id), expected_version=0)
        service = FactReviewService(
            review_repository=repo, extraction_repository=None
        )
        # count_reviewable_facts fast path must not materialise via extraction.
        assert service.count_reviewable_facts("m-1") == 2


# ---------------------------------------------------------------------------
# A8: schema v10 composite FK integrity
# ---------------------------------------------------------------------------


class TestCompositeFkMigration:
    def test_schema_version_is_ten(self):
        assert SCHEMA_VERSION == 10

    def test_cross_tenant_review_insert_is_rejected(self, tmp_path):
        store = SQLiteSourceStore(tmp_path / "source.db")
        try:
            assert store.migration_version() == 10
            with store.transaction() as connection:
                connection.execute(
                    "INSERT INTO meetings(meeting_id, meeting_date, payload, "
                    "source_revision, organisation_id) VALUES (?, ?, ?, ?, ?)",
                    ("m-1", "2026-01-01", "{}", 1, "org-a"),
                )
            repo = SQLiteFactReviewRepository(store)
            # A fact stamped with org-b for a meeting owned by org-a must fail.
            wrong = _state("fact-wrong", org="org-b")
            with pytest.raises(sqlite3.IntegrityError):
                repo.apply_review(wrong, _revision("fact-wrong", org="org-b"), expected_version=0)
            # The correctly-stamped twin still succeeds.
            right = _state("fact-right")
            repo.apply_review(right, _revision("fact-right"), expected_version=0)
            assert repo.count_states(meeting_id="m-1") == 1
        finally:
            store.close()

    def test_revision_org_must_match_state(self, tmp_path):
        store = SQLiteSourceStore(tmp_path / "source.db")
        try:
            with store.transaction() as connection:
                connection.execute(
                    "INSERT INTO meetings(meeting_id, meeting_date, payload, "
                    "source_revision, organisation_id) VALUES (?, ?, ?, ?, ?)",
                    ("m-1", "2026-01-01", "{}", 1, "org-a"),
                )
            repo = SQLiteFactReviewRepository(store)
            state = _state("fact-1")
            with pytest.raises(sqlite3.IntegrityError):
                repo.apply_review(state, _revision("fact-1", org="org-b"), expected_version=0)
        finally:
            store.close()

    def test_v9_database_migrates_and_normalises(self, tmp_path):
        path = tmp_path / "source.db"
        store = SQLiteSourceStore(path)
        with store.transaction() as connection:
            connection.execute(
                "INSERT INTO meetings(meeting_id, meeting_date, payload, "
                "source_revision, organisation_id) VALUES (?, ?, ?, ?, ?)",
                ("m-1", "2026-01-01", "{}", 1, "org-a"),
            )
        store.close()

        # Roll the file back to the v9 (pre-composite-FK) review schema and
        # seed a cross-tenant row plus an orphan row with FKs disabled.
        raw = sqlite3.connect(path)
        try:
            raw.execute("PRAGMA foreign_keys = OFF")
            raw.executescript(
                """
                DROP TABLE fact_review_revisions;
                DROP TABLE fact_reviews;
                CREATE TABLE fact_reviews (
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
                CREATE TABLE fact_review_revisions (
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
                DELETE FROM schema_version WHERE version > 9;
                """
            )
            stamp = NOW.isoformat()
            for fact_id, org, meeting in (
                ("fact-ok", "org-a", "m-1"),
                ("fact-wrong-org", "org-b", "m-1"),
                ("fact-orphan", "org-a", "m-gone"),
            ):
                raw.execute(
                    "INSERT INTO fact_reviews VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        fact_id, org, meeting, "issue", "proposed", "{}", "{}",
                        "excerpt", None, None, None, None, None, 0, 0, 1, None,
                        None, None, 1, stamp, stamp,
                    ),
                )
                raw.execute(
                    "INSERT INTO fact_review_revisions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        f"rev-{fact_id}", fact_id, org, meeting, "issue", 1,
                        "confirmed", "confirmed", None, stamp, None, "{}", "{}",
                        None, None, 1, stamp,
                    ),
                )
            raw.commit()
        finally:
            raw.close()

        migrated = SQLiteSourceStore(path)
        try:
            assert migrated.migration_version() == 10
            rows = migrated.fetch_all(
                "SELECT fact_id, organisation_id FROM fact_reviews ORDER BY fact_id"
            )
            # Cross-tenant row normalised to the meeting's organisation;
            # the orphan (meeting gone) is dropped, never kept dangling.
            assert [(r["fact_id"], r["organisation_id"]) for r in rows] == [
                ("fact-ok", "org-a"),
                ("fact-wrong-org", "org-a"),
            ]
            revisions = migrated.fetch_all(
                "SELECT fact_id, organisation_id FROM fact_review_revisions ORDER BY fact_id"
            )
            assert [(r["fact_id"], r["organisation_id"]) for r in revisions] == [
                ("fact-ok", "org-a"),
                ("fact-wrong-org", "org-a"),
            ]
        finally:
            migrated.close()


# ---------------------------------------------------------------------------
# A9: strict cursors
# ---------------------------------------------------------------------------


class TestStrictCursor:
    def _meeting(self):
        return type(
            "M",
            (),
            {
                "meeting_date": datetime(2026, 1, 2, tzinfo=timezone.utc),
                "meeting_id": "m-1",
            },
        )()

    def test_canonical_cursor_round_trips(self):
        cursor = _encode_cursor(self._meeting())
        date, meeting_id = _decode_cursor(cursor)
        assert meeting_id == "m-1"
        assert date.startswith("2026-01-02")

    @pytest.mark.parametrize(
        "cursor",
        [
            "",
            "   ",
            "bogus",
            "e30=",  # {} - missing keys
            base64.urlsafe_b64encode(
                json.dumps({"d": "2026-01-02", "i": "m-1", "x": 1}).encode()
            ).decode(),
            base64.urlsafe_b64encode(
                json.dumps({"d": "not-a-date", "i": "m-1"}).encode()
            ).decode(),
            base64.urlsafe_b64encode(
                json.dumps({"d": "2026-01-02", "i": ""}).encode()
            ).decode(),
            base64.urlsafe_b64encode(
                json.dumps({"d": "2026-01-02", "i": 7}).encode()
            ).decode(),
        ],
    )
    def test_non_canonical_cursors_rejected(self, cursor):
        with pytest.raises(ValueError):
            _decode_cursor(cursor)

    def test_padded_and_whitespace_variants_rejected(self):
        canonical = _encode_cursor(self._meeting())
        stripped = canonical.rstrip("=")
        with pytest.raises(ValueError):
            _decode_cursor(stripped)
        with pytest.raises(ValueError):
            _decode_cursor(f" {canonical} ")
        with pytest.raises(ValueError):
            _decode_cursor(canonical + "=")

    def test_non_canonical_date_spelling_rejected(self):
        forged = base64.urlsafe_b64encode(
            json.dumps(
                {"d": "2026-1-2", "i": "m-1"}, sort_keys=True, separators=(",", ":")
            ).encode()
        ).decode()
        with pytest.raises(ValueError):
            _decode_cursor(forged)


# ---------------------------------------------------------------------------
# A10: meeting-less reviewed-fact cleanup
# ---------------------------------------------------------------------------


class _FakeSemantic:
    def __init__(self, records):
        self.records = records
        self.deleted = []

    def list_all(self, organisation_id=None):
        return list(self.records)

    def delete_by_evidence_id(self, evidence_id, organisation_id=None):
        self.deleted.append(evidence_id)
        before = len(self.records)
        self.records = [r for r in self.records if r.evidence_id != evidence_id]
        return before - len(self.records)

    def get_by_composite_key(self, evidence_id, model, version, organisation_id=None):
        return None


class TestMeetinglessCleanup:
    def test_meetingless_record_for_desired_fact_is_removed(self, monkeypatch):
        desired = type("Item", (), {"evidence_id": "ev-1", "metadata": {}})()
        stale = type(
            "Rec",
            (),
            {
                "evidence_id": "ev-1",
                "meeting_id": None,
                "embedding_model": "old-model",
                "representation_version": "0",
                "source_reference": REVIEWED_FACT_SOURCE_PREFIX + "ev-1",
            },
        )()
        foreign = type(
            "Rec",
            (),
            {
                "evidence_id": "ev-other-meeting",
                "meeting_id": None,
                "embedding_model": "old-model",
                "representation_version": "0",
                "source_reference": REVIEWED_FACT_SOURCE_PREFIX + "ev-other",
            },
        )()
        semantic = _FakeSemantic([stale, foreign])
        adapter = type(
            "Adapter",
            (),
            {"build_evidence_items": lambda self, meeting_id: [desired]},
        )()
        indexed = type(
            "Indexed",
            (),
            {
                "representation_hash": "h",
                "source_revision": 1,
                "indexed_at": NOW,
            },
        )()
        indexing = type(
            "Indexing",
            (),
            {
                "index_evidence": lambda self, item, source_revision=None, meeting_id=None: indexed,
                "set_ownership_checker": lambda self, checker: None,
            },
        )()
        service = ReviewedFactIndexService(
            adapter=adapter,
            indexing_service=indexing,
            semantic_repository=semantic,
            embedding_model_name="fake",
            representation_version="1.0",
        )
        monkeypatch.setattr(
            ReviewedFactIndexService, "enabled", property(lambda self: True)
        )
        result = service.sync_meeting("m-1")
        assert "ev-1" in semantic.deleted
        assert "ev-other-meeting" not in semantic.deleted
        assert result.removed == 1


# ---------------------------------------------------------------------------
# A11: retention
# ---------------------------------------------------------------------------


class TestRetention:
    def _session(self, session_id, expires_at, revoked_at=None):
        return AuthSession(
            session_id=session_id,
            token_hash=f"hash-{session_id}",
            user_id="user-1",
            created_at=NOW - timedelta(days=90),
            expires_at=expires_at,
            revoked_at=revoked_at,
        )

    def test_in_memory_pruning(self):
        repo = InMemoryAuthRepository(clock=lambda: NOW)
        repo.create_session(self._session("old-expired", NOW - timedelta(days=31)))
        repo.create_session(self._session("fresh", NOW + timedelta(days=1)))
        repo.create_session(
            self._session(
                "old-revoked", NOW + timedelta(days=1), revoked_at=NOW - timedelta(days=31)
            )
        )
        deleted = repo.prune_sessions(NOW - timedelta(days=30))
        assert deleted == 2
        assert repo.get_session_by_token_hash("hash-fresh") is not None

        old_event = SecurityEvent(
            event_id="e-old",
            occurred_at=NOW - timedelta(days=400),
            event_type=SecurityEventType.LOGIN_FAILURE,
        )
        fresh_event = SecurityEvent(
            event_id="e-fresh",
            occurred_at=NOW,
            event_type=SecurityEventType.LOGIN_FAILURE,
        )
        repo.record_event(old_event)
        repo.record_event(fresh_event)
        assert repo.prune_security_events(NOW - timedelta(days=365)) == 1
        assert [e.event_id for e in repo.list_events()] == ["e-fresh"]

    def test_sqlite_pruning(self, tmp_path):
        store = SQLiteSourceStore(tmp_path / "source.db")
        try:
            repo = SQLiteAuthRepository(store, clock=lambda: NOW)
            repo.create_user(
                User(
                    user_id="user-1",
                    email="retention@x.io",
                    password_hash="unused",
                    status=UserStatus.ACTIVE,
                    created_at=NOW - timedelta(days=90),
                    updated_at=NOW,
                )
            )
            repo.create_session(self._session("old-expired", NOW - timedelta(days=31)))
            repo.create_session(self._session("fresh", NOW + timedelta(days=1)))
            assert repo.prune_sessions(NOW - timedelta(days=30)) == 1
            fresh_event = SecurityEvent(
                event_id="e-fresh",
                occurred_at=NOW,
                event_type=SecurityEventType.LOGIN_FAILURE,
            )
            old_event = SecurityEvent(
                event_id="e-old",
                occurred_at=NOW - timedelta(days=400),
                event_type=SecurityEventType.LOGIN_FAILURE,
            )
            repo.record_event(old_event)
            repo.record_event(fresh_event)
            assert repo.prune_security_events(NOW - timedelta(days=365)) == 1
            assert [e.event_id for e in repo.list_events(limit=10)] == ["e-fresh"]
        finally:
            store.close()

    def test_service_prunes_on_login_and_event(self):
        repo = InMemoryAuthRepository(clock=lambda: NOW)
        service = AuthService(
            repo,
            clock=lambda: NOW,
            pbkdf2_iterations=10_000,
            session_retention_days=30,
            security_event_retention_days=365,
        )
        _user, _org, _token = service.bootstrap_first_organisation(
            organisation_name="Acme",
            slug="acme",
            admin_email="owner@x.io",
            password="strong-password-1",
        )
        repo.create_session(self._session("ancient", NOW - timedelta(days=31)))
        repo.record_event(
            SecurityEvent(
                event_id="e-ancient",
                occurred_at=NOW - timedelta(days=400),
                event_type=SecurityEventType.LOGIN_FAILURE,
            )
        )
        service.authenticate("owner@x.io", "strong-password-1", client_ip="127.0.0.1")
        assert repo.get_session_by_token_hash("hash-ancient") is None
        assert all(e.event_id != "e-ancient" for e in repo.list_events(limit=100))

    def test_retention_settings_validated(self):
        with pytest.raises(ValueError):
            Settings(auth_session_retention_days=0)
        with pytest.raises(ValueError):
            Settings(auth_security_event_retention_days=-1)
        settings = Settings()
        assert settings.auth_session_retention_days > 0
        assert settings.auth_security_event_retention_days > 0
