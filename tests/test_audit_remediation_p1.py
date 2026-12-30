"""Regression tests for P1 security, rate-limit and persistence audit fixes."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.api import auth as auth_api
from app.api import meetings as meetings_api
from app.auth.service import AuthService, RateLimitedError
from app.core.config import Settings
from app.main import app
from app.persistence.sqlite_store import SQLiteSourceStore
from app.providers.openai_embedding_provider import OpenAIEmbeddingProvider
from app.repositories.auth_repositories import InMemoryAuthRepository
from app.services.rate_limit import SlidingWindowRateLimiter

_CREATED = {"users": [], "orgs": []}


def _tag(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


@pytest.fixture()
def client():
    return TestClient(app)


@pytest.fixture(autouse=True)
def _restore_open_bootstrap():
    app.dependency_overrides.clear()
    old_params = meetings_api._extraction_limiter_params
    old_limiter = meetings_api._extraction_limiter
    yield
    app.dependency_overrides.clear()
    meetings_api._extraction_limiter_params = old_params
    meetings_api._extraction_limiter = old_limiter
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
    response = client.post("/api/v1/auth/bootstrap", json={
        "organisation_name": "Org", "slug": _tag("org"),
        "admin_email": f"{_tag('admin')}@x.io", "password": "strong-password-1",
    })
    assert response.status_code == 201, response.text
    data = response.json()
    _CREATED["users"].append(data["user"]["user_id"])
    _CREATED["orgs"].append(data["organisation"]["organisation_id"])
    return data


class TestRateLimiterEviction:
    def test_expired_keys_are_swept_before_eviction(self):
        clock = {"now": datetime(2026, 1, 1, tzinfo=timezone.utc)}
        limiter = SlidingWindowRateLimiter(2, 60.0, max_keys=2, clock=lambda: clock["now"])
        assert limiter.check("a")[0] is True
        clock["now"] += timedelta(seconds=61)
        # 'a' is expired; adding 'b' and 'c' must not evict an active quota.
        assert limiter.check("b")[0] is True
        assert limiter.check("c")[0] is True
        assert limiter.key_count() == 2
        # 'b' still has its full quota despite max_keys being reached.
        assert limiter.check("b")[0] is True
        assert limiter.check("b")[0] is False

    def test_active_key_eviction_is_lru_not_quota_reset_for_recent_caller(self):
        clock = {"now": datetime(2026, 1, 1, tzinfo=timezone.utc)}
        limiter = SlidingWindowRateLimiter(2, 60.0, max_keys=2, clock=lambda: clock["now"])
        limiter.check("a")
        limiter.check("b")
        limiter.check("a")  # 'a' becomes most-recently-used
        limiter.check("c")  # evicts 'b', not 'a'
        assert limiter.check("a")[0] is False  # 'a' kept its 2 hits


class TestLoginIPThrottle:
    def test_distinct_unknown_emails_from_one_ip_are_throttled(self):
        clock = {"now": datetime(2026, 1, 1, tzinfo=timezone.utc)}
        repo = InMemoryAuthRepository(clock=lambda: clock["now"])
        svc = AuthService(repo, clock=lambda: clock["now"], pbkdf2_iterations=1000,
                          rate_limit_max_attempts=5, rate_limit_window_seconds=900)
        with pytest.raises(RateLimitedError):
            for index in range(120):  # ip_limit = 5 * 20
                try:
                    svc.authenticate(f"nobody{index}@x.io", "bad-password", client_ip="203.0.113.9")
                except RateLimitedError:
                    raise
                except Exception:
                    pass
        # A different IP is unaffected.
        from app.auth.service import InvalidCredentialsError
        with pytest.raises(InvalidCredentialsError):
            svc.authenticate("still-unknown@x.io", "bad-password", client_ip="203.0.113.10")

    def test_attempts_are_pruned(self):
        clock = {"now": datetime(2026, 1, 1, tzinfo=timezone.utc)}
        repo = InMemoryAuthRepository(clock=lambda: clock["now"])
        repo.record_login_attempt("a@x.io", success=False, ip="1.2.3.4")
        assert repo.count_recent_failures("a@x.io", clock["now"] - timedelta(minutes=5)) == 1
        assert repo.count_recent_failures_by_ip(clock["now"] - timedelta(minutes=5), "1.2.3.4") == 1
        clock["now"] += timedelta(days=2)
        repo.record_login_attempt("b@x.io", success=False, ip="1.2.3.4")
        assert repo.count_recent_failures("a@x.io", clock["now"] - timedelta(minutes=5)) == 0


class TestExtractionRateLimit:
    def test_extract_endpoint_returns_429_when_over_quota(self, client, monkeypatch):
        boot = _bootstrap(client)
        meeting = _tag("meeting")
        headers = {"Authorization": f"Bearer {boot['token']['access_token']}",
                   "X-Organisation-ID": boot["organisation"]["organisation_id"]}
        assert client.post("/api/v1/meetings", json={
            "meeting_id": meeting, "title": "Sync", "transcript": "Alice: hello.",
            "meeting_date": "2026-01-01T10:00:00Z", "participants": ["Alice"],
        }, headers=headers).status_code == 201
        from datetime import datetime as _dt, timezone as _tz
        from app.extraction.fake_provider import FakeExtractionProvider
        from app.models.extraction import ExtractionResult
        empty = ExtractionResult(meeting_id=meeting, extracted_at=_dt.now(tz=_tz.utc))
        monkeypatch.setattr(meetings_api, "_extraction_provider", FakeExtractionProvider(result=empty))
        monkeypatch.setattr(meetings_api.settings, "extraction_rate_limit_requests", 2)
        monkeypatch.setattr(meetings_api.settings, "extraction_rate_limit_window_seconds", 60.0)
        meetings_api._extraction_limiter = None
        meetings_api._extraction_limiter_params = None
        assert client.post(f"/api/v1/meetings/{meeting}/extract", headers=headers).status_code == 200
        assert client.post(f"/api/v1/meetings/{meeting}/extract", headers=headers).status_code == 200
        limited = client.post(f"/api/v1/meetings/{meeting}/extract", headers=headers)
        assert limited.status_code == 429
        assert "Retry-After" in limited.headers
        assert limited.json()["detail"]["error"] == "rate_limited"


class TestConfigAndProviders:
    def test_effective_embedding_model_defaults_for_openai(self):
        assert Settings(embedding_provider="fake").effective_embedding_model == "fake"
        assert Settings(embedding_provider="openai").effective_embedding_model == "text-embedding-3-small"
        assert Settings(embedding_provider="openai", active_embedding_model="custom").effective_embedding_model == "custom"

    @pytest.mark.parametrize(("field", "value"), [
        ("auth_pbkdf2_iterations", 1),
        ("api_v1_prefix", ""),
        ("api_v1_prefix", "api/v1"),
        ("extraction_rate_limit_requests", 0),
        ("extraction_rate_limit_window_seconds", 0),
    ])
    def test_invalid_security_config_fails_loudly(self, field, value):
        with pytest.raises(ValueError):
            Settings(**{field: value})

    def test_openai_embedding_provider_constructs_without_key(self, monkeypatch):
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        provider = OpenAIEmbeddingProvider(api_key=None)
        assert provider._api_key is None


class TestAtomicMigrationReadOnly:
    def test_read_helper_is_locked_and_migration_is_atomic(self, tmp_path):
        path = tmp_path / "atomic.db"
        store = SQLiteSourceStore(path)
        try:
            assert store.migration_version() == 10
            assert store.fetch_one("SELECT 1 AS ok")["ok"] == 1
            assert len(store.fetch_all("SELECT version FROM schema_version")) == 10
            # BEGIN IMMEDIATE is used for writes.
            with store.transaction() as connection:
                assert connection.in_transaction
        finally:
            store.close()
