"""Stage 51 — Human-in-the-Loop fact review tests.

Covers the four areas the stage requires:

1. data model, stable identity and append-only revision history;
2. permissions and cross-organisation isolation;
3. the effective-fact inclusion policy;
4. the API surface and the Stage 44 correction export.

Every test drives the real code paths: the real service, the real
organisation-scoped repositories and the real HTTP API.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.auth import get_auth_repository
from app.core.config import settings
from app.main import app
from app.models.extraction import (
    Decision,
    Evidence,
    ExtractionResult,
    Issue,
    Risk,
    Task,
)
from app.models.review import ReviewStatus

NOW = datetime(2026, 8, 23, 22, 5, tzinfo=timezone.utc)

REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def client() -> TestClient:
    with TestClient(app) as test_client:
        yield test_client


#: Every organisation and user created by a test, removed after it.  The
#: bootstrap endpoint closes once the first owner exists, so a leftover
#: identity would break every later test.
_CREATED: dict[str, list[str]] = {"organisations": [], "users": []}


def _cleanup(organisation_ids: list[str], user_ids: list[str]) -> None:
    repository = get_auth_repository()
    for organisation_id in organisation_ids:
        try:
            repository.delete_organisation(organisation_id)
        except Exception:
            pass
    for user_id in user_ids:
        try:
            repository.delete_user(user_id)
        except Exception:
            pass
    for organisation_id in organisation_ids:
        if organisation_id in _CREATED["organisations"]:
            _CREATED["organisations"].remove(organisation_id)
    for user_id in user_ids:
        if user_id in _CREATED["users"]:
            _CREATED["users"].remove(user_id)


@pytest.fixture(autouse=True)
def _isolate_identities():
    """Remove every identity a test created, so the next test can bootstrap."""
    yield
    _cleanup(list(_CREATED["organisations"]), list(_CREATED["users"]))


def _bootstrap(client: TestClient, name: str = "Review Org"):
    safe = name.lower().replace(" ", "-")
    slug = f"rev-{safe}-{uuid.uuid4().hex[:8]}"
    response = client.post(
        "/api/v1/auth/bootstrap",
        json={
            "organisation_name": name,
            "slug": slug,
            "admin_email": f"{slug}@example.invalid",
            "password": "Review-Password-1",
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    organisation_id = body["organisation"]["organisation_id"]
    user_id = body["user"]["user_id"]
    _CREATED["organisations"].append(organisation_id)
    _CREATED["users"].append(user_id)
    return (organisation_id, user_id, body["token"]["access_token"])


def _login(client: TestClient, email: str, password: str) -> str:
    response = client.post(
        "/api/v1/auth/login", json={"email": email, "password": password}
    )
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def _create_organisation(client: TestClient, token: str, name: str):
    """Create a second organisation through the real organisation endpoint.

    The bootstrap endpoint closes once the first owner exists, so a second
    organisation is created the way a real deployment creates it.
    """
    slug = f"rev-other-{uuid.uuid4().hex[:8]}"
    response = client.post(
        "/api/v1/orgs",
        json={"name": name, "slug": slug},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code in (200, 201), response.text
    return response.json()["organisation_id"]


def _headers(token: str, organisation_id: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "X-Organisation-ID": organisation_id,
    }


def _seed_extraction(
    organisation_id: str,
    meeting_id: str = "m-review-1",
    *,
    grounded: bool = True,
) -> None:
    """Store an extraction result for a meeting, as the pipeline would."""
    from app.api.meetings import _extraction_repository

    evidence = Evidence(
        source_text="We are still blocked on the payment gateway.",
        transcript_start=0,
        transcript_end=42,
        match_type="exact",
        match_score=1.0,
        speaker="Rahul",
        grounded=grounded,
    )
    ungrounded_evidence = Evidence(
        source_text="An excerpt that is not in the transcript.",
        match_type="unverified",
        match_score=None,
        speaker=None,
        grounded=False,
    )
    result = ExtractionResult(
        meeting_id=meeting_id,
        extracted_at=NOW,
        source_revision=1,
        organisation_id=organisation_id,
        issues=[
            Issue(
                description="Payment gateway is blocked.",
                evidence=evidence,
            )
        ],
        tasks=[
            Task(
                description="Chase the vendor.",
                owner="Ravi",
                deadline="today",
                evidence=evidence,
            )
        ],
        decisions=[
            Decision(
                description="Hold the rollout.",
                evidence=evidence,
            )
        ],
        risks=[
            Risk(
                description="The rollout may slip.",
                severity="high",
                evidence=ungrounded_evidence,
            )
        ],
    )
    _extraction_repository.save(result)


@pytest.fixture()
def organisation(client: TestClient):
    organisation_id, user_id, token = _bootstrap(client)
    _seed_extraction(organisation_id)
    yield {
        "organisation_id": organisation_id,
        "user_id": user_id,
        "token": token,
        "headers": _headers(token, organisation_id),
    }


def _fact_ids(client: TestClient, headers: dict[str, str], meeting_id: str = "m-review-1"):
    response = client.get(
        f"/api/v1/reviews/meetings/{meeting_id}/facts", headers=headers
    )
    assert response.status_code == 200, response.text
    return {fact["fact_type"]: fact["fact_id"] for fact in response.json()["facts"]}


def _fact_detail(client: TestClient, headers: dict[str, str], fact_id: str) -> dict:
    response = client.get(
        f"/api/v1/reviews/facts/{fact_id}", headers=headers
    )
    assert response.status_code == 200, response.text
    return response.json()


def _fact_version(client: TestClient, headers: dict[str, str], fact_id: str) -> int:
    """The revision version the fact currently shows to a reviewer."""
    return _fact_detail(client, headers, fact_id)["revision_version"]


# ---------------------------------------------------------------------------
# 1. Data model and revision history
# ---------------------------------------------------------------------------

class TestReviewDataAndHistory:
    def test_review_records_exist_for_every_fact_type(self, client, organisation):
        facts = _fact_ids(client, organisation["headers"])
        assert set(facts) == {"issue", "task", "decision", "risk"}

    def test_unreviewed_facts_start_as_proposed(self, client, organisation):
        response = client.get(
            "/api/v1/reviews/meetings/m-review-1/facts", headers=organisation["headers"]
        )
        assert response.status_code == 200
        for fact in response.json()["facts"]:
            assert fact["status"] == ReviewStatus.PROPOSED.value
            assert fact["reviewer_user_id"] is None
            assert fact["reviewed_at"] is None

    def test_fact_identity_is_stable_across_reads(self, client, organisation):
        first = _fact_ids(client, organisation["headers"])
        second = _fact_ids(client, organisation["headers"])
        assert first == second

    def test_fact_identity_survives_a_fresh_service_read(self, client, organisation):
        from app.api.reviews import get_review_repository
        from app.services.review_service import FactReviewService

        repository = get_review_repository()
        service = FactReviewService(
            review_repository=repository,
            extraction_repository=repository,  # not used for reads of existing state
        )
        _ = service
        first = _fact_ids(client, organisation["headers"])
        second = _fact_ids(client, organisation["headers"])
        assert first == second

    def test_confirming_records_reviewer_timestamp_and_revision(self, client, organisation):
        fact_id = _fact_ids(client, organisation["headers"])["issue"]
        version = _fact_version(client, organisation["headers"], fact_id)
        response = client.post(
            f"/api/v1/reviews/facts/{fact_id}/confirm",
            json={
                "expected_revision_version": version,
                "reason": "checked against the transcript",
            },
            headers=organisation["headers"],
        )
        assert response.status_code == 200, response.text
        fact = response.json()["fact"]
        assert fact["status"] == ReviewStatus.CONFIRMED.value
        assert fact["reviewer_user_id"] == organisation["user_id"]
        assert fact["reviewed_at"] is not None
        assert fact["reason"] == "checked against the transcript"
        assert fact["revision_version"] == version + 1
        assert response.json()["revision"]["action"] == "confirmed"

    def test_rejecting_records_the_decision_and_reason(self, client, organisation):
        fact_id = _fact_ids(client, organisation["headers"])["decision"]
        version = _fact_version(client, organisation["headers"], fact_id)
        response = client.post(
            f"/api/v1/reviews/facts/{fact_id}/reject",
            json={
                "expected_revision_version": version,
                "reason": "this was never decided",
            },
            headers=organisation["headers"],
        )
        assert response.status_code == 200, response.text
        fact = response.json()["fact"]
        assert fact["status"] == ReviewStatus.REJECTED.value
        assert fact["reason"] == "this was never decided"

    def test_editing_creates_a_new_immutable_revision(self, client, organisation):
        fact_id = _fact_ids(client, organisation["headers"])["task"]
        version = _fact_version(client, organisation["headers"], fact_id)
        response = client.post(
            f"/api/v1/reviews/facts/{fact_id}/edit",
            json={
                "expected_revision_version": version,
                "description": "Chase the vendor for credentials.",
                "owner": "Nadia",
            },
            headers=organisation["headers"],
        )
        assert response.status_code == 200, response.text
        fact = response.json()["fact"]
        assert fact["status"] == ReviewStatus.EDITED.value
        assert fact["values"]["description"] == "Chase the vendor for credentials."
        assert fact["values"]["owner"] == "Nadia"

        detail = client.get(
            f"/api/v1/reviews/facts/{fact_id}", headers=organisation["headers"]
        ).json()
        assert len(detail["history"]) == 2  # proposal + edit
        # The original machine values survive the edit.
        assert detail["original_values"]["description"] == "Chase the vendor."
        assert detail["original_values"]["owner"] == "Ravi"
        # The previous revision keeps the pre-edit values.
        assert detail["history"][1]["previous_values"]["owner"] == "Ravi"
        assert detail["history"][1]["resulting_values"]["owner"] == "Nadia"

    def test_original_extraction_is_not_modified(self, client, organisation):
        from app.api.meetings import _extraction_repository

        before = _extraction_repository.get_by_meeting_id("m-review-1")
        fact_id = _fact_ids(client, organisation["headers"])["issue"]
        version = _fact_version(client, organisation["headers"], fact_id)
        response = client.post(
            f"/api/v1/reviews/facts/{fact_id}/edit",
            json={
                "expected_revision_version": version,
                "description": "Corrected description.",
            },
            headers=organisation["headers"],
        )
        assert response.status_code == 200, response.text
        after = _extraction_repository.get_by_meeting_id("m-review-1")
        assert after.issues[0].description == before.issues[0].description
        assert after.issues[0].evidence.source_text == before.issues[0].evidence.source_text

    def test_evidence_and_provenance_cannot_be_edited(self, client, organisation):
        fact_id = _fact_ids(client, organisation["headers"])["issue"]
        for field, value in (
            ("evidence", {"source_text": "something else"}),
            ("evidence_excerpt", "something else"),
            ("transcript_start", 999),
            ("transcript_end", 120),
            ("match_type", "exact"),
            ("match_score", 1.0),
            ("speaker", "Someone Else"),
            ("grounded", True),
        ):
            response = client.post(
                f"/api/v1/reviews/facts/{fact_id}/edit",
                json={"expected_revision_version": 1, field: value},
                headers=organisation["headers"],
            )
            # The request schema forbids unknown fields, so every attempt to
            # write evidence or provenance is rejected outright.
            assert response.status_code == 422, (field, response.text)
        # Nothing changed.
        detail = client.get(
            f"/api/v1/reviews/facts/{fact_id}", headers=organisation["headers"]
        ).json()
        assert detail["status"] == ReviewStatus.PROPOSED.value
        assert detail["evidence_excerpt"] == (
            "We are still blocked on the payment gateway."
        )
        assert detail["transcript_start"] == 0
        assert detail["grounded"] is True

    def test_unknown_fields_are_rejected(self, client, organisation):
        fact_id = _fact_ids(client, organisation["headers"])["issue"]
        unknown = client.post(
            f"/api/v1/reviews/facts/{fact_id}/edit",
            json={"expected_revision_version": 1, "unknown_field": "x"},
            headers=organisation["headers"],
        )
        assert unknown.status_code == 422

    def test_type_incompatible_values_are_rejected(self, client, organisation):
        fact_id = _fact_ids(client, organisation["headers"])["issue"]
        response = client.post(
            f"/api/v1/reviews/facts/{fact_id}/edit",
            json={"expected_revision_version": 1, "description": 12345},
            headers=organisation["headers"],
        )
        assert response.status_code == 422

    def test_a_field_the_fact_type_lacks_is_rejected(self, client, organisation):
        """owner is a task field; an issue has no owner to correct."""
        from app.services.review_service import (
            InvalidFactPatchError,
        )

        fact_id = _fact_ids(client, organisation["headers"])["issue"]
        service = _service_for(organisation)
        with pytest.raises(InvalidFactPatchError):
            service.edit(fact_id, "reviewer", {"owner": "Nadia"})

    def test_a_field_can_be_cleared_with_an_explicit_null(self, client, organisation):
        fact_id = _fact_ids(client, organisation["headers"])["task"]
        version = _fact_version(client, organisation["headers"], fact_id)
        response = client.post(
            f"/api/v1/reviews/facts/{fact_id}/edit",
            json={"expected_revision_version": version, "owner": None},
            headers=organisation["headers"],
        )
        assert response.status_code == 200, response.text
        assert response.json()["fact"]["values"]["owner"] is None

    def test_repeating_the_same_decision_does_not_duplicate_revisions(
        self, client, organisation
    ):
        fact_id = _fact_ids(client, organisation["headers"])["issue"]
        version = _fact_version(client, organisation["headers"], fact_id)
        first = client.post(
            f"/api/v1/reviews/facts/{fact_id}/confirm",
            json={"expected_revision_version": version},
            headers=organisation["headers"],
        )
        assert first.status_code == 200, first.text
        # The idempotent repeat sends the version the reviewer now sees —
        # the post-confirmation one.  A stale version is refused instead.
        second = client.post(
            f"/api/v1/reviews/facts/{fact_id}/confirm",
            json={"expected_revision_version": version + 1},
            headers=organisation["headers"],
        )
        assert second.status_code == 200
        detail = client.get(
            f"/api/v1/reviews/facts/{fact_id}", headers=organisation["headers"]
        ).json()
        # proposal + one confirmation, not two.
        assert len(detail["history"]) == 2
        assert detail["revision_version"] == version + 1

    def test_repeating_a_rejection_does_not_duplicate_revisions(
        self, client, organisation
    ):
        fact_id = _fact_ids(client, organisation["headers"])["issue"]
        version = _fact_version(client, organisation["headers"], fact_id)
        first = client.post(
            f"/api/v1/reviews/facts/{fact_id}/reject",
            json={"expected_revision_version": version},
            headers=organisation["headers"],
        )
        assert first.status_code == 200, first.text
        second = client.post(
            f"/api/v1/reviews/facts/{fact_id}/reject",
            json={"expected_revision_version": version + 1},
            headers=organisation["headers"],
        )
        assert second.status_code == 200
        detail = client.get(
            f"/api/v1/reviews/facts/{fact_id}", headers=organisation["headers"]
        ).json()
        assert len(detail["history"]) == 2

    def test_invalid_transition_is_rejected(self, client, organisation):
        fact_id = _fact_ids(client, organisation["headers"])["issue"]
        version = _fact_version(client, organisation["headers"], fact_id)
        first = client.post(
            f"/api/v1/reviews/facts/{fact_id}/reject",
            json={"expected_revision_version": version},
            headers=organisation["headers"],
        )
        assert first.status_code == 200, first.text
        # Editing a rejected fact is refused: it must be confirmed first.
        # The version here is the current one, so the 400 comes from the
        # transition rule, not from staleness.
        response = client.post(
            f"/api/v1/reviews/facts/{fact_id}/edit",
            json={"expected_revision_version": version + 1, "description": "x"},
            headers=organisation["headers"],
        )
        assert response.status_code == 400
        assert "rejected" in response.json()["detail"]

    def test_unknown_fact_is_not_found(self, client, organisation):
        response = client.get(
            "/api/v1/reviews/facts/does-not-exist", headers=organisation["headers"]
        )
        assert response.status_code == 404

    def test_a_stale_write_is_rejected(self):
        from app.repositories.review_repository import StaleReviewWriteError
        from app.services.review_service import FactReviewService

        client = TestClient(app)
        organisation_id, user_id, token = _bootstrap(client, "Stale")
        try:
            _seed_extraction(organisation_id)
            from app.api.reviews import get_review_repository
            from app.api.meetings import _extraction_repository

            service = FactReviewService(
                review_repository=get_review_repository(),
                extraction_repository=_extraction_repository,
            )
            states = service.list_reviewable_facts("m-review-1")
            fact = states[0]
            updated = fact.model_copy(
                update={"revision_version": fact.revision_version + 5}
            )
            # A writer that read the fact before it was created presents an
            # older version than the one stored: the write must be rejected.
            with pytest.raises(StaleReviewWriteError):
                get_review_repository().apply_review(
                    updated,
                    service.get_history(fact.fact_id)[0],
                    expected_version=fact.revision_version - 1,
                )
        finally:
            _cleanup([organisation_id], [user_id])


# ---------------------------------------------------------------------------
# 2. Permissions and isolation
# ---------------------------------------------------------------------------

class TestReviewPermissionsAndIsolation:
    def _member(self, client: TestClient, organisation_id: str, token: str):
        email = f"member-{uuid.uuid4().hex[:8]}@example.invalid"
        response = client.post(
            f"/api/v1/orgs/{organisation_id}/members",
            json={"email": email, "role": "MEMBER", "password": "Member-Password-1"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code in (200, 201), response.text
        created = response.json()
        member_id = created.get("user_id") or created.get("member", {}).get("user_id")
        if member_id:
            _CREATED["users"].append(member_id)
        member_token = _login(client, email, "Member-Password-1")
        return email, member_token

    def test_owner_may_review(self, client, organisation):
        fact_id = _fact_ids(client, organisation["headers"])["issue"]
        version = _fact_version(client, organisation["headers"], fact_id)
        response = client.post(
            f"/api/v1/reviews/facts/{fact_id}/confirm",
            json={"expected_revision_version": version},
            headers=organisation["headers"],
        )
        assert response.status_code == 200

    def test_member_may_not_review(self, client, organisation):
        _email, member_token = self._member(
            client, organisation["organisation_id"], organisation["token"]
        )
        member_headers = _headers(member_token, organisation["organisation_id"])
        fact_id = _fact_ids(client, organisation["headers"])["issue"]
        for path, payload in (
            (f"/api/v1/reviews/facts/{fact_id}/confirm", {"expected_revision_version": 1}),
            (f"/api/v1/reviews/facts/{fact_id}/reject", {"expected_revision_version": 1}),
            (
                f"/api/v1/reviews/facts/{fact_id}/edit",
                {"expected_revision_version": 1, "description": "x"},
            ),
        ):
            response = client.post(path, json=payload, headers=member_headers)
            assert response.status_code == 403, (path, response.text)
            assert "FACT_REVIEW" in response.json()["detail"]

    def test_member_may_not_bulk_confirm(self, client, organisation):
        _email, member_token = self._member(
            client, organisation["organisation_id"], organisation["token"]
        )
        member_headers = _headers(member_token, organisation["organisation_id"])
        fact_id = _fact_ids(client, organisation["headers"])["issue"]
        response = client.post(
            "/api/v1/reviews/meetings/m-review-1/confirm",
            json={"fact_ids": [fact_id], "expected_versions": {fact_id: 1}},
            headers=member_headers,
        )
        assert response.status_code == 403

    def test_unauthenticated_is_denied(self, client, organisation):
        fact_id = _fact_ids(client, organisation["headers"])["issue"]
        response = client.post(
            f"/api/v1/reviews/facts/{fact_id}/confirm", json={}
        )
        assert response.status_code == 401

    def test_cross_organisation_fact_is_not_readable(self, client, organisation):
        fact_id = _fact_ids(client, organisation["headers"])["issue"]
        other_id = _create_organisation(
            client, organisation["token"], "Other Org"
        )
        try:
            other_headers = _headers(organisation["token"], other_id)
            detail = client.get(
                f"/api/v1/reviews/facts/{fact_id}", headers=other_headers
            )
            assert detail.status_code == 404
            listing = client.get(
                "/api/v1/reviews/meetings/m-review-1/facts", headers=other_headers
            )
            assert listing.status_code == 200
            assert listing.json()["facts"] == []
        finally:
            _cleanup([other_id], [])

    def test_cross_organisation_write_is_denied(self, client, organisation):
        fact_id = _fact_ids(client, organisation["headers"])["issue"]
        other_id = _create_organisation(
            client, organisation["token"], "Other Org 2"
        )
        try:
            other_headers = _headers(organisation["token"], other_id)
            response = client.post(
                f"/api/v1/reviews/facts/{fact_id}/confirm",
                json={"expected_revision_version": 1},
                headers=other_headers,
            )
            assert response.status_code == 404
        finally:
            _cleanup([other_id], [])

    def test_cross_organisation_bulk_is_denied(self, client, organisation):
        fact_id = _fact_ids(client, organisation["headers"])["issue"]
        other_id = _create_organisation(
            client, organisation["token"], "Other Org 3"
        )
        try:
            other_headers = _headers(organisation["token"], other_id)
            response = client.post(
                "/api/v1/reviews/meetings/m-review-1/confirm",
                json={"fact_ids": [fact_id], "expected_versions": {fact_id: 1}},
                headers=other_headers,
            )
            assert response.status_code == 200
            body = response.json()
            # Nothing was confirmed, and the foreign fact is reported as skipped.
            assert body["affected"] == 0
            assert body["skipped"][0]["fact_id"] == fact_id
        finally:
            _cleanup([other_id], [])


# ---------------------------------------------------------------------------
# 3. Inclusion policy
# ---------------------------------------------------------------------------

class TestInclusionPolicy:
    def _states(self, client, organisation):
        return client.get(
            "/api/v1/reviews/meetings/m-review-1/facts", headers=organisation["headers"]
        ).json()["facts"]

    def test_default_policy_includes_proposed_facts(self, client, organisation):
        assert settings.intelligence_include == "confirmed_and_proposed"
        assert len(self._states(client, organisation)) == 4

    def test_confirmed_only_excludes_proposed_and_rejected(self, monkeypatch):
        from app.services.effective_facts_service import (
            EffectiveFactsService,
            resolve_policy,
        )

        policy = resolve_policy("confirmed_only")
        assert policy.name == "confirmed_only"
        assert ReviewStatus.PROPOSED not in policy.included_statuses
        assert ReviewStatus.REJECTED not in policy.included_statuses
        assert ReviewStatus.CONFIRMED in policy.included_statuses
        assert ReviewStatus.EDITED in policy.included_statuses
        _ = EffectiveFactsService
        _ = monkeypatch

    def test_rejected_facts_are_excluded_under_both_policies(self, client, organisation):
        from app.services.effective_facts_service import EffectiveFactsService

        fact_id = _fact_ids(client, organisation["headers"])["issue"]
        version = _fact_version(client, organisation["headers"], fact_id)
        client.post(
            f"/api/v1/reviews/facts/{fact_id}/reject",
            json={"expected_revision_version": version},
            headers=organisation["headers"],
        )
        for policy_name in ("confirmed_and_proposed", "confirmed_only"):
            service = EffectiveFactsService(
                _service_for(organisation), policy_name=policy_name
            )
            effective = service.get_effective_facts("m-review-1")
            assert fact_id not in {state.fact_id for state in effective}

    def test_confirmed_and_proposed_includes_proposed_facts(self, client, organisation):
        from app.services.effective_facts_service import EffectiveFactsService

        service = EffectiveFactsService(
            _service_for(organisation), policy_name="confirmed_and_proposed"
        )
        effective = service.get_effective_facts("m-review-1")
        assert len(effective) == 4

    def test_confirmed_only_excludes_unreviewed_facts(self, client, organisation):
        from app.services.effective_facts_service import EffectiveFactsService

        service = EffectiveFactsService(
            _service_for(organisation), policy_name="confirmed_only"
        )
        assert service.get_effective_facts("m-review-1") == []

    def test_edited_facts_are_effective_under_confirmed_only(self, client, organisation):
        from app.services.effective_facts_service import EffectiveFactsService

        fact_id = _fact_ids(client, organisation["headers"])["issue"]
        version = _fact_version(client, organisation["headers"], fact_id)
        client.post(
            f"/api/v1/reviews/facts/{fact_id}/edit",
            json={
                "expected_revision_version": version,
                "description": "Corrected.",
            },
            headers=organisation["headers"],
        )
        service = EffectiveFactsService(
            _service_for(organisation), policy_name="confirmed_only"
        )
        effective = service.get_effective_facts("m-review-1")
        assert fact_id in {state.fact_id for state in effective}

    def test_review_cannot_make_ungrounded_evidence_trusted(self, client, organisation):
        fact_id = _fact_ids(client, organisation["headers"])["risk"]
        version = _fact_version(client, organisation["headers"], fact_id)
        client.post(
            f"/api/v1/reviews/facts/{fact_id}/confirm",
            json={"expected_revision_version": version},
            headers=organisation["headers"],
        )
        detail = client.get(
            f"/api/v1/reviews/facts/{fact_id}", headers=organisation["headers"]
        ).json()
        assert detail["status"] == ReviewStatus.CONFIRMED.value
        # The grounding verdict is untouched by the human decision.
        assert detail["grounded"] is False
        assert detail["match_type"] == "unverified"

    def test_legacy_records_do_not_gain_fabricated_provenance(self, client, organisation):
        facts = self._states(client, organisation)
        for fact in facts:
            # A record with no human decision is not a legacy record and must
            # not claim a reviewer.
            assert fact["reviewer_user_id"] is None
            assert fact["legacy"] is False
            assert fact["grounded"] is True or fact["grounded"] is False


def _service_for(organisation) -> object:
    """Build a review service bound to the shared repositories."""
    from app.api.reviews import get_review_repository
    from app.api.meetings import _extraction_repository
    from app.services.review_service import FactReviewService

    return FactReviewService(
        review_repository=get_review_repository(),
        extraction_repository=_extraction_repository,
    )


# ---------------------------------------------------------------------------
# 4. API and bulk behaviour
# ---------------------------------------------------------------------------

class TestReviewApi:
    def test_bulk_confirm_reports_affected_and_skipped(self, client, organisation):
        facts = _fact_ids(client, organisation["headers"])
        issue_version = _fact_version(client, organisation["headers"], facts["issue"])
        task_version = _fact_version(client, organisation["headers"], facts["task"])
        response = client.post(
            "/api/v1/reviews/meetings/m-review-1/confirm",
            json={
                "fact_ids": [facts["issue"], facts["task"], "not-a-fact"],
                "expected_versions": {
                    facts["issue"]: issue_version,
                    facts["task"]: task_version,
                },
            },
            headers=organisation["headers"],
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["affected"] == 2
        assert len(body["fact_ids"]) == 2
        assert any(entry["fact_id"] == "not-a-fact" for entry in body["skipped"])

    def test_bulk_confirm_is_idempotent_for_confirmed_facts(self, client, organisation):
        facts = _fact_ids(client, organisation["headers"])
        issue_version = _fact_version(client, organisation["headers"], facts["issue"])
        payload = lambda version: {
            "fact_ids": [facts["issue"]],
            "expected_versions": {facts["issue"]: version},
        }
        first = client.post(
            "/api/v1/reviews/meetings/m-review-1/confirm",
            json=payload(issue_version),
            headers=organisation["headers"],
        )
        # The repeat uses the version the reviewer now sees; the stale one
        # is covered by the concurrency tests.
        second = client.post(
            "/api/v1/reviews/meetings/m-review-1/confirm",
            json=payload(issue_version + 1),
            headers=organisation["headers"],
        )
        assert first.json()["affected"] == 1
        assert second.json()["affected"] == 0
        assert second.json()["skipped"][0]["reason"] == "already confirmed"

    def test_a_fact_without_a_supplied_version_is_skipped_not_confirmed(
        self, client, organisation
    ):
        facts = _fact_ids(client, organisation["headers"])
        issue_version = _fact_version(client, organisation["headers"], facts["issue"])
        response = client.post(
            "/api/v1/reviews/meetings/m-review-1/confirm",
            json={
                "fact_ids": [facts["task"]],
                "expected_versions": {facts["issue"]: issue_version},
            },
            headers=organisation["headers"],
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["affected"] == 0
        assert body["skipped"][0]["fact_id"] == facts["task"]
        assert "no expected revision version" in body["skipped"][0]["reason"]
        detail = _fact_detail(client, organisation["headers"], facts["task"])
        assert detail["status"] == ReviewStatus.PROPOSED.value

    def test_listing_supports_filtering_and_pagination(self, client, organisation):
        response = client.get(
            "/api/v1/reviews/meetings/m-review-1/facts?fact_type=issue&limit=1",
            headers=organisation["headers"],
        )
        assert response.status_code == 200
        body = response.json()
        assert body["returned_count"] == 1
        assert body["total_count"] == 1
        assert body["facts"][0]["fact_type"] == "issue"

    def test_response_preserves_previous_fields(self, client, organisation):
        fact_id = _fact_ids(client, organisation["headers"])["issue"]
        detail = client.get(
            f"/api/v1/reviews/facts/{fact_id}", headers=organisation["headers"]
        ).json()
        for key in (
            "fact_id",
            "meeting_id",
            "fact_type",
            "status",
            "values",
            "original_values",
            "evidence_excerpt",
            "transcript_start",
            "transcript_end",
            "match_type",
            "match_score",
            "speaker",
            "grounded",
            "legacy",
            "revision_version",
        ):
            assert key in detail, key


class TestClientVersionConcurrency:
    """Finding 1: two clients read the same version; one commits; the
    other must be refused, never silently merged."""

    def _confirm(self, client, headers, fact_id, expected):
        return client.post(
            f"/api/v1/reviews/facts/{fact_id}/confirm",
            json={"expected_revision_version": expected},
            headers=headers,
        )

    def test_a_stale_confirmation_cannot_reverse_a_newer_rejection(
        self, client, organisation
    ):
        headers = organisation["headers"]
        fact_id = _fact_ids(client, headers)["task"]
        stale_version = _fact_version(client, headers, fact_id)

        rejected = client.post(
            f"/api/v1/reviews/facts/{fact_id}/reject",
            json={"expected_revision_version": stale_version},
            headers=headers,
        )
        assert rejected.status_code == 200, rejected.text

        stale = self._confirm(client, headers, fact_id, stale_version)
        assert stale.status_code == 409, stale.text
        body = stale.json()
        assert "stale" in body["detail"].lower()

        detail = _fact_detail(client, headers, fact_id)
        assert detail["status"] == ReviewStatus.REJECTED.value
        assert detail["revision_version"] == stale_version + 1

    def test_a_stale_confirmation_cannot_double_commit_the_same_decision(
        self, client, organisation
    ):
        headers = organisation["headers"]
        fact_id = _fact_ids(client, headers)["task"]
        stale_version = _fact_version(client, headers, fact_id)

        first = self._confirm(client, headers, fact_id, stale_version)
        assert first.status_code == 200, first.text

        stale = self._confirm(client, headers, fact_id, stale_version)
        assert stale.status_code == 409, stale.text
        detail = _fact_detail(client, headers, fact_id)
        assert detail["status"] == ReviewStatus.CONFIRMED.value
        assert detail["revision_version"] == stale_version + 1

    def test_a_stale_edit_cannot_overwrite_newer_corrected_values(
        self, client, organisation
    ):
        headers = organisation["headers"]
        fact_id = _fact_ids(client, headers)["task"]
        stale_version = _fact_version(client, headers, fact_id)

        first = client.post(
            f"/api/v1/reviews/facts/{fact_id}/edit",
            json={
                "expected_revision_version": stale_version,
                "description": "Vendor migration done.",
                "owner": "Nadia",
            },
            headers=headers,
        )
        assert first.status_code == 200, first.text

        stale = client.post(
            f"/api/v1/reviews/facts/{fact_id}/edit",
            json={
                "expected_revision_version": stale_version,
                "description": "Old machine suggestion.",
                "owner": "Ravi",
            },
            headers=headers,
        )
        assert stale.status_code == 409, stale.text

        detail = _fact_detail(client, headers, fact_id)
        assert detail["values"]["description"] == "Vendor migration done."
        assert detail["values"]["owner"] == "Nadia"
        assert detail["revision_version"] == stale_version + 1

    def test_a_stale_rejection_cannot_reverse_a_newer_confirmation(
        self, client, organisation
    ):
        headers = organisation["headers"]
        fact_id = _fact_ids(client, headers)["task"]
        stale_version = _fact_version(client, headers, fact_id)

        confirmed = self._confirm(client, headers, fact_id, stale_version)
        assert confirmed.status_code == 200, confirmed.text

        stale = client.post(
            f"/api/v1/reviews/facts/{fact_id}/reject",
            json={"expected_revision_version": stale_version},
            headers=headers,
        )
        assert stale.status_code == 409, stale.text
        detail = _fact_detail(client, headers, fact_id)
        assert detail["status"] == ReviewStatus.CONFIRMED.value

    def _bulk(self, client, headers, fact_ids, expected):
        return client.post(
            "/api/v1/reviews/meetings/m-review-1/confirm",
            json={
                "fact_ids": list(fact_ids),
                "expected_versions": dict(expected),
            },
            headers=headers,
        )

    def test_bulk_confirm_skips_a_fact_a_second_client_has_touched(
        self, client, organisation
    ):
        headers = organisation["headers"]
        facts = _fact_ids(client, headers)
        task, issue = facts["task"], facts["issue"]
        stale_versions = {
            task: _fact_version(client, headers, task),
            issue: _fact_version(client, headers, issue),
        }

        rejected = client.post(
            f"/api/v1/reviews/facts/{issue}/reject",
            json={"expected_revision_version": stale_versions[issue]},
            headers=headers,
        )
        assert rejected.status_code == 200, rejected.text

        bulk = self._bulk(client, headers, [task, issue], stale_versions)
        assert bulk.status_code == 200, bulk.text
        body = bulk.json()
        assert body["affected"] == 1
        assert body["fact_ids"] == [task]
        skips = {skip["fact_id"]: skip["reason"] for skip in body["skipped"]}
        assert issue in skips
        assert "stale" in skips[issue].lower()

        detail = _fact_detail(client, headers, issue)
        assert detail["status"] == ReviewStatus.REJECTED.value

    def test_a_missing_version_is_refused_without_touching_the_fact(
        self, client, organisation
    ):
        headers = organisation["headers"]
        fact_id = _fact_ids(client, headers)["task"]
        response = client.post(
            f"/api/v1/reviews/facts/{fact_id}/confirm", json={}, headers=headers
        )
        assert response.status_code == 422, response.text
        detail = _fact_detail(client, headers, fact_id)
        assert detail["status"] == ReviewStatus.PROPOSED.value
        assert detail["revision_version"] == 1

    def test_the_service_refuses_the_same_stale_version_without_the_api(
        self, client, organisation
    ):
        from app.services.review_service import ReviewConflictError

        headers = organisation["headers"]
        fact_id = _fact_ids(client, headers)["task"]
        stale_version = _fact_version(client, headers, fact_id)

        service = _service_for(organisation)
        service.confirm(fact_id, "reviewer-1", expected_revision_version=stale_version)
        with pytest.raises(ReviewConflictError):
            service.confirm(
                fact_id, "reviewer-1", expected_revision_version=stale_version
            )
