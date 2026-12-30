"""Regression tests for P0/P1 identity-boundary fixes found in the end-to-end audit.

Covers:
- cross-tenant user disable/enable refusals and last-owner protection;
- OWNER-only authority over OWNER roles;
- atomic bootstrap (no orphan user on a failed first boot, one winner under races).
"""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.api.auth import get_auth_repository
from app.auth.service import AuthService, BootstrapClosedError
from app.main import app
from app.repositories.auth_repositories import (
    DuplicateOrganisationError,
    InMemoryAuthRepository,
    SQLiteAuthRepository,
)
from app.persistence.sqlite_store import SQLiteSourceStore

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
    repo = get_auth_repository()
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


def _bootstrap(client, slug=None, email=None, password="strong-password-1"):
    slug = slug or _tag("org")
    email = email or f"{_tag('admin')}@x.io"
    response = client.post("/api/v1/auth/bootstrap", json={
        "organisation_name": f"Org {slug}",
        "slug": slug,
        "admin_email": email,
        "password": password,
    })
    assert response.status_code == 201, response.text
    data = response.json()
    _CREATED["users"].append(data["user"]["user_id"])
    _CREATED["orgs"].append(data["organisation"]["organisation_id"])
    return data


def _login(client, email, password="strong-password-1"):
    response = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def _headers(token, org_id=None):
    headers = {"Authorization": f"Bearer {token}"}
    if org_id is not None:
        headers["X-Organisation-ID"] = org_id
    return headers


def _create_org(client, token, slug=None):
    slug = slug or _tag("org")
    response = client.post("/api/v1/orgs", json={"name": f"Org {slug}", "slug": slug},
                           headers=_headers(token))
    assert response.status_code == 201, response.text
    data = response.json()
    _CREATED["orgs"].append(data["organisation_id"])
    return data


def _provision(client, token, org_id, role="ADMIN"):
    email = f"{_tag('member')}@x.io"
    response = client.post(f"/api/v1/orgs/{org_id}/members", json={
        "email": email, "role": role, "password": "strong-password-1",
    }, headers=_headers(token, org_id))
    assert response.status_code == 201, response.text
    data = response.json()
    _CREATED["users"].append(data["user_id"])
    return data, email


class TestScopedUserDisable:
    def test_owner_cannot_disable_a_user_in_another_tenant(self, client):
        boot = _bootstrap(client)
        org_a = boot["organisation"]["organisation_id"]
        org_b = _create_org(client, boot["token"]["access_token"])["organisation_id"]
        # Give org_a a second OWNER so the boot owner is not protected by the
        # last-owner rule; then the only reason to refuse is tenant scope.
        _provision(client, boot["token"]["access_token"], org_a, "OWNER")
        owner_b, email_b = _provision(client, boot["token"]["access_token"], org_b, "OWNER")
        # Detach the boot owner from org_b so the two OWNERs share no tenant.
        assert client.delete(
            f"/api/v1/orgs/{org_b}/members/{boot['user']['user_id']}",
            headers=_headers(boot["token"]["access_token"], org_b),
        ).status_code == 200
        token_b = _login(client, email_b)

        # A is OWNER of org_a, but has no membership in org_b.
        response = client.post(
            f"/api/v1/orgs/{org_a}/users/{owner_b['user_id']}/disable",
            headers=_headers(boot["token"]["access_token"], org_a),
        )
        assert response.status_code == 404, response.text
        # B's session is still valid: no cross-tenant lockout.
        assert client.get("/api/v1/auth/me", headers=_headers(token_b, org_b)).status_code == 200

        # The reverse direction is equally refused.
        response = client.post(
            f"/api/v1/orgs/{org_b}/users/{boot['user']['user_id']}/disable",
            headers=_headers(token_b, org_b),
        )
        assert response.status_code == 404, response.text

    def test_owner_cannot_enable_a_user_outside_their_org(self, client):
        boot = _bootstrap(client)
        org_a = boot["organisation"]["organisation_id"]
        org_b = _create_org(client, boot["token"]["access_token"])["organisation_id"]
        member_b, _ = _provision(client, boot["token"]["access_token"], org_b, "ADMIN")

        response = client.post(
            f"/api/v1/orgs/{org_a}/users/{member_b['user_id']}/enable",
            headers=_headers(boot["token"]["access_token"], org_a),
        )
        assert response.status_code == 404, response.text

    def test_disabling_the_last_owner_of_an_org_is_refused(self, client):
        boot = _bootstrap(client)
        org_id = boot["organisation"]["organisation_id"]
        headers = _headers(boot["token"]["access_token"], org_id)

        assert client.post(
            f"/api/v1/orgs/{org_id}/users/{boot['user']['user_id']}/disable",
            headers=headers,
        ).status_code == 409
        assert client.get("/api/v1/auth/me", headers=headers).status_code == 200

    def test_admin_cannot_demote_or_remove_an_owner(self, client):
        boot = _bootstrap(client)
        org_id = boot["organisation"]["organisation_id"]
        owner_token = boot["token"]["access_token"]
        admin, admin_email = _provision(client, owner_token, org_id, "ADMIN")
        admin_token = _login(client, admin_email)
        admin_headers = _headers(admin_token, org_id)

        assert client.patch(
            f"/api/v1/orgs/{org_id}/members/{boot['user']['user_id']}",
            json={"role": "ADMIN"}, headers=admin_headers,
        ).status_code == 403
        assert client.delete(
            f"/api/v1/orgs/{org_id}/members/{boot['user']['user_id']}",
            headers=admin_headers,
        ).status_code == 403
        assert client.post(
            f"/api/v1/orgs/{org_id}/users/{boot['user']['user_id']}/disable",
            headers=admin_headers,
        ).status_code == 403


class TestAtomicBootstrap:
    @pytest.mark.parametrize("backend", ["memory", "sqlite"])
    def test_failed_slug_creation_does_not_close_bootstrap(self, backend, tmp_path):
        if backend == "memory":
            repo = InMemoryAuthRepository()
        else:
            repo = SQLiteAuthRepository(SQLiteSourceStore(tmp_path / "boot.db"))
        svc = AuthService(repo)

        # Create the very first org directly so slug 'taken' already exists
        # while user_count is still 0 (mirrors a pre-auth legacy org row).
        from app.auth.models import Organisation, OrganisationStatus
        repo.create_organisation(Organisation(
            organisation_id=str(uuid.uuid4()), name="Legacy", slug="taken",
            status=OrganisationStatus.ACTIVE,
            created_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc),
        ))
        with pytest.raises(DuplicateOrganisationError):
            svc.bootstrap_first_organisation(
                organisation_name="Acme", slug="taken",
                admin_email="owner@acme.example", password="strong-password-1",
            )
        assert repo.user_count() == 0
        user, organisation, token = svc.bootstrap_first_organisation(
            organisation_name="Acme", slug="acme",
            admin_email="owner@acme.example", password="strong-password-1",
        )
        assert token
        assert repo.get_membership(organisation.organisation_id, user.user_id).role.value == "OWNER"
        with pytest.raises(BootstrapClosedError):
            svc.bootstrap_first_organisation(
                organisation_name="Second", slug="second",
                admin_email="other@acme.example", password="strong-password-1",
            )

    @pytest.mark.parametrize("backend", ["memory", "sqlite"])
    def test_concurrent_bootstrap_has_exactly_one_winner(self, backend, tmp_path):
        if backend == "memory":
            repo = InMemoryAuthRepository()
        else:
            repo = SQLiteAuthRepository(SQLiteSourceStore(tmp_path / "race.db"))
        svc = AuthService(repo)

        def attempt(index: int):
            try:
                svc.bootstrap_first_organisation(
                    organisation_name=f"Org {index}", slug=f"org-{index}",
                    admin_email=f"owner{index}@x.io", password="strong-password-1",
                )
                return "won"
            except BootstrapClosedError:
                return "closed"

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(attempt, range(4)))
        assert results.count("won") == 1
        assert results.count("closed") == 3
        assert repo.user_count() == 1
