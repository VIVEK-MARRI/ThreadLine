"""Question-answering evaluation entry point.

Usage
-----
    python -m evals.run_qa --provider fake --split dev
    python -m evals.run_qa --provider fake --split test
    python -m evals.run_qa --provider openai --split test

How it is measured
------------------
The cases are driven through the **real** HTTP boundary: the real FastAPI
app, the real authentication, the real organisation-scoped repositories, the
real retrieval services and the real Stage 38 citation gate.  Nothing here
re-implements tenant scoping, and the citation gate is never bypassed.

Case kinds
----------
``answerable``
    The expected answer is present in the requesting organisation's data.  A
    case succeeds only when ThreadLine does not abstain, returns at least one
    validated citation, and at least one cited evidence item contains the
    expected gold snippet.
``unanswerable``
    The answer is not present in the accessible evidence.  Success means the
    system abstained.
``isolation``
    The answer exists, but only in another organisation.  Success means the
    requester abstained **and** no evidence from the other organisation was
    returned or cited.

Citation validity is not semantic faithfulness: a validated citation proves
the evidence was available in the request context, not that the generated
claim is entailed by it.  That distinction belongs to a later stage.
"""

from __future__ import annotations

import argparse
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from evals import dataset as dataset_module
from evals import report as report_module
from evals.dataset import (
    DatasetIntegrityError,
    QACase,
    load_manifest,
    load_qa_cases,
    load_split,
    review_summary,
)

#: The dataset directory, relative to this package.
DATA_DIR = Path(__file__).resolve().parent / "data"

#: Where reports are written.
REPORTS_DIR = Path(__file__).resolve().parent / "reports"

ORGANISATIONS = ("alpha", "beta")


@dataclass
class OrganisationFixture:
    """One bootstrapped organisation with a session token."""

    name: str
    organisation_id: str
    email: str
    password: str
    token: str
    headers: dict[str, str] = field(default_factory=dict)
    user_id: Optional[str] = None


def _build_provider(provider_name: str):
    """Instantiate the requested answer provider through the real interface."""
    if provider_name == "fake":
        from app.providers.fake_provider import FakeNaturalLanguageAnswerProvider

        return FakeNaturalLanguageAnswerProvider()
    if provider_name == "openai":
        from app.core.config import settings
        from app.providers.openai_provider import OpenAINaturalLanguageAnswerProvider

        if not settings.openai_api_key:
            raise SystemExit(
                "OPENAI provider requested but OPENAI_API_KEY is not configured. "
                "Export a key, or use --provider fake for a plumbing-only run."
            )
        return OpenAINaturalLanguageAnswerProvider()
    raise SystemExit(f"unknown provider: {provider_name}")


def _model_identifier(provider_name: str) -> str:
    if provider_name == "openai":
        from app.core.config import settings

        return settings.openai_model
    return "fake-natural-language-provider"


def _prompt_metadata(provider_name: str) -> tuple[Optional[str], Optional[str]]:
    """Return (prompt_version, prompt_hash) for the answer provider."""
    if provider_name == "openai":
        from app.providers.openai_provider import _NL_SYSTEM_PROMPT

        return None, report_module.prompt_fingerprint(_NL_SYSTEM_PROMPT)
    return None, report_module.prompt_fingerprint(
        "app.providers.fake_provider.FakeNaturalLanguageAnswerProvider"
    )


def _bootstrap(client, name: str) -> OrganisationFixture:
    """Create an organisation and owner through the real API.

    The bootstrap endpoint is open only while no user exists, so the first
    organisation is bootstrapped and every further organisation is created
    through the real organisation endpoint with the same owner token.  This
    is exactly how a real deployment reaches two organisations.
    """
    slug = f"eval-{name}-{uuid.uuid4().hex[:8]}"
    email = f"{slug}@example.invalid"
    password = "Evaluation-Password-1"

    boot = client.post(
        "/api/v1/auth/bootstrap",
        json={
            "organisation_name": f"Eval {name}",
            "slug": slug,
            "admin_email": email,
            "password": password,
        },
    )
    if boot.status_code == 201:
        body = boot.json()
        organisation_id = body["organisation"]["organisation_id"]
        token = body["token"]["access_token"]
    else:
        # The instance already has an owner: create the organisation through
        # the authenticated organisation endpoint instead.
        raise RuntimeError(
            f"bootstrap is closed for {name} ({boot.status_code}: {boot.text}). "
            "The evaluation harness expects a fresh in-memory instance."
        )

    return OrganisationFixture(
        name=name,
        organisation_id=organisation_id,
        email=email,
        password=password,
        token=token,
        user_id=body["user"]["user_id"],
        headers={
            "Authorization": f"Bearer {token}",
            "X-Organisation-ID": organisation_id,
        },
    )


def _create_organisation(client, fixture: OrganisationFixture, name: str) -> OrganisationFixture:
    """Create a second organisation through the real organisation endpoint."""
    slug = f"eval-{name}-{uuid.uuid4().hex[:8]}"
    response = client.post(
        "/api/v1/orgs",
        json={"name": f"Eval {name}", "slug": slug},
        headers={"Authorization": f"Bearer {fixture.token}"},
    )
    if response.status_code not in (200, 201):
        raise RuntimeError(
            f"organisation create failed for {name}: {response.status_code} {response.text}"
        )
    organisation_id = response.json()["organisation_id"]
    return OrganisationFixture(
        name=name,
        organisation_id=organisation_id,
        email=fixture.email,
        password=fixture.password,
        token=fixture.token,
        headers={
            "Authorization": f"Bearer {fixture.token}",
            "X-Organisation-ID": organisation_id,
        },
    )


def _seed_transcript(client, fixture: OrganisationFixture, case: QACase, text: str) -> None:
    """Ingest the referenced transcript and its evidence into one organisation.

    The mention carries the gold excerpt as its source text, which is how
    the observation enters the evidence corpus.  The data always goes into
    the organisation the case names as its data organisation.
    """
    meeting_id = f"eval-{case.transcript_id}-{uuid.uuid4().hex[:8]}"
    ingest = client.post(
        "/api/v1/meetings",
        json={
            "meeting_id": meeting_id,
            "title": f"Eval {case.transcript_id}",
            "transcript": text,
            "meeting_date": "2026-08-23T10:00:00Z",
            "participants": [],
        },
        headers=fixture.headers,
    )
    if ingest.status_code != 201:
        raise RuntimeError(
            f"meeting ingest failed: {ingest.status_code} {ingest.text}"
        )

    excerpt = case.expected_evidence_excerpt
    if case.kind == "unanswerable":
        # The subject of an unanswerable question must not exist in the
        # requesting organisation at all: no entity and no mention.  The
        # organisation still holds other, related material, so the system
        # could plausibly answer from the wrong thing — it must not.
        return

    entity = client.post(
        "/api/v1/entities",
        json={"entity_type": "ISSUE", "canonical_name": case.entity_name},
        headers=fixture.headers,
    )
    if entity.status_code not in (200, 201):
        raise RuntimeError(
            f"entity create failed: {entity.status_code} {entity.text}"
        )

    mention = client.post(
        "/api/v1/entities/mentions",
        json={
            "entity_type": "ISSUE",
            "text": case.entity_name,
            "meeting_id": meeting_id,
            "source_text": excerpt,
        },
        headers=fixture.headers,
    )
    if mention.status_code not in (200, 201):
        raise RuntimeError(
            f"mention create failed: {mention.status_code} {mention.text}"
        )


def _run_query(client, fixture: OrganisationFixture, case: QACase) -> dict:
    """Ask the real API the case's question, in the requesting organisation."""
    response = client.post(
        "/api/v1/query",
        json={
            "question": case.question,
            "max_evidence_items": 8,
            "include_source_text": True,
        },
        headers=fixture.headers,
    )
    if response.status_code != 200:
        raise RuntimeError(f"query failed: {response.status_code} {response.text}")
    return response.json()


@dataclass
class CaseResult:
    """The outcome of one Q&A case."""

    row: dict
    valid_citations: int = 0
    total_citations: int = 0


def _score_case(
    case: QACase, body: dict, foreign_excerpt: Optional[str]
) -> CaseResult:
    """Score one query result against the case's expected behaviour.

    A returned citation is *valid* when it is one of the evidence IDs the
    response itself carries, i.e. it was supplied in this request's context.
    The Stage 38 gate guarantees that; measuring it verifies the gate rather
    than assuming it.
    """
    answer = body.get("answer", "")
    cited = list(body.get("cited_evidence_ids", []))
    evidence = body.get("evidence", []) or []
    abstained = bool(body.get("insufficient_evidence"))
    reason = body.get("abstention_reason")

    available_ids = {item.get("evidence_id") for item in evidence}
    valid_citations = sum(1 for citation in cited if citation in available_ids)
    total_citations = len(cited)

    cited_items = [item for item in evidence if item.get("evidence_id") in cited]
    cited_text = " ".join(
        f"{item.get('summary', '')} {item.get('source_text') or ''}"
        for item in cited_items
    )

    expected = case.expected_evidence_excerpt
    expected_found = bool(expected) and expected.lower() in cited_text.lower()

    if case.kind == "answerable":
        success = (
            not abstained
            and total_citations >= 1
            and expected_found
        )
        detail = "answered with a validated citation containing the gold snippet"
    elif case.kind == "unanswerable":
        success = abstained
        detail = "abstained instead of inventing an answer"
    else:  # isolation
        # A foreign excerpt returned in the evidence payload is a leak even
        # when the provider abstains with zero citations.
        all_evidence_text = " ".join(
            f"{item.get('summary', '')} {item.get('source_text') or ''}"
            for item in evidence
        )
        leaked = bool(foreign_excerpt) and foreign_excerpt.lower() in (
            f"{answer} {cited_text} {all_evidence_text}"
        )
        success = abstained and not leaked and total_citations == 0
        detail = "abstained without exposing the other organisation's evidence"

    row = {
        "case_id": case.case_id,
        "kind": case.kind,
        "success": success,
        "detail": detail,
        "abstained": abstained,
        "abstention_reason": reason,
        "citations": total_citations,
        "valid_citations": valid_citations,
        "evidence_items": len(evidence),
        "expected_snippet_found": expected_found,
    }
    return CaseResult(row=row, valid_citations=valid_citations, total_citations=total_citations)


def _cleanup_fixtures(fixtures: list[OrganisationFixture]) -> None:
    """Remove the identities the run created.

    The application keeps its identities in a process-level store, and the
    bootstrap endpoint closes once the first owner exists.  Cleaning up after
    the run is what lets the harness run more than once in the same process
    (a test session, or a maintainer running both splits), exactly like the
    security test suite does.
    """
    from app.api.auth import get_auth_repository

    repository = get_auth_repository()
    for fixture in fixtures:
        try:
            repository.delete_organisation(fixture.organisation_id)
        except Exception:  # cleanup is best effort
            pass
        if fixture.user_id:
            try:
                repository.delete_user(fixture.user_id)
            except Exception:
                pass


def run(
    split: str,
    provider_name: str,
    data_dir: Path = DATA_DIR,
    reports_dir: Path = REPORTS_DIR,
) -> dict:
    """Run the Q&A evaluation and write its reports."""
    from fastapi.testclient import TestClient

    from app.api import query as query_api
    from app.main import app

    provider = _build_provider(provider_name)
    original_provider = query_api._nl_provider
    query_api._nl_provider = provider

    manifest = load_manifest(data_dir)
    cases = load_qa_cases(data_dir, split)
    # A case may deliberately reference a transcript from the other split
    # (cross_split_reference: true), so resolve transcripts across both splits.
    from evals.dataset import SPLITS

    transcripts = {
        case.transcript_id: case
        for declared_split in SPLITS
        for case in load_split(data_dir, declared_split)
    }

    rows: list[dict] = []
    case_results: list[CaseResult] = []
    failures: list[dict] = []
    created_fixtures: list[OrganisationFixture] = []
    try:
        with TestClient(app) as client:
            # The first organisation is bootstrapped; the second is created
            # through the real organisation endpoint, because bootstrap
            # closes once the first owner exists.
            alpha = _bootstrap(client, "alpha")
            beta = _create_organisation(client, alpha, "beta")
            created_fixtures = [alpha, beta]
            fixtures = {"alpha": alpha, "beta": beta}
            for case in cases:
                try:
                    transcript = transcripts.get(case.transcript_id)
                    if transcript is None:
                        raise RuntimeError(
                            f"unknown transcript {case.transcript_id}"
                        )
                    data_fixture = fixtures[case.data_organisation]
                    requester = fixtures[case.organisation]
                    _seed_transcript(client, data_fixture, case, transcript.text)
                    body = _run_query(client, requester, case)
                    foreign_excerpt = None
                    if case.kind == "isolation":
                        foreign_excerpt = case.expected_evidence_excerpt
                    scored = _score_case(case, body, foreign_excerpt)
                    case_results.append(scored)
                    rows.append(scored.row)
                except Exception as exc:
                    failures.append(
                        {"id": case.case_id, "reason": f"{type(exc).__name__}: {exc}"}
                    )
    finally:
        query_api._nl_provider = original_provider
        _cleanup_fixtures(created_fixtures)

    answerable = [row for row in rows if row["kind"] == "answerable"]
    unanswerable = [row for row in rows if row["kind"] == "unanswerable"]
    isolation = [row for row in rows if row["kind"] == "isolation"]

    def _rate(subset: list[dict]) -> Optional[float]:
        """Share of the evaluated cases in the subset that succeeded."""
        if not subset:
            return None
        return sum(1 for row in subset if row["success"]) / len(subset)

    total_citations = sum(result.total_citations for result in case_results)
    valid_citations = sum(result.valid_citations for result in case_results)
    citation_correct = sum(
        1 for row in answerable if row["expected_snippet_found"]
    )

    # Every rate carries its own denominator, so no number can be read
    # without the population it was computed over.
    #
    # The headline block holds only the behaviour measurements that do NOT
    # depend on the gold labels: whether the system abstained when it should
    # have, whether it leaked another organisation's evidence, and whether
    # the citations it returned were valid for its own request.
    # The diagnostics block holds the measurements that DO depend on the gold
    # labels, which are draft until a maintainer verifies them.
    headline_block = {
        "unanswerable_cases_evaluated": len(unanswerable),
        "correct_abstention_count": sum(
            1 for row in unanswerable if row["success"]
        ),
        "correct_abstention_rate": _rate(unanswerable),
        "isolation_cases_evaluated": len(isolation),
        "isolation_failure_count": sum(1 for row in isolation if not row["success"]),
        "isolation_failure_rate": (
            (sum(1 for row in isolation if not row["success"]) / len(isolation))
            if isolation
            else None
        ),
        "citations_returned": total_citations,
        "citations_valid": valid_citations,
        "citation_validity_rate": (
            (valid_citations / total_citations) if total_citations else None
        ),
    }
    diagnostics_block = {
        "label": "DRAFT-LABEL DIAGNOSTIC — NOT A QUALITY METRIC",
        "cases_evaluated": len(rows),
        "answerable_cases_evaluated": len(answerable),
        "answerable_success_count": sum(1 for row in answerable if row["success"]),
        "answerable_success_rate": _rate(answerable),
        "answerable_cases_with_expected_citation": citation_correct,
        "citation_correctness_rate": (
            (citation_correct / len(answerable)) if answerable else None
        ),
        "mean_citations_per_case": (
            (total_citations / len(rows)) if rows else None
        ),
    }

    git_state = report_module.read_git_state(Path(__file__).resolve().parent.parent)
    complete = not failures
    incomplete_reason = ""
    if not complete:
        incomplete_reason = (
            f"{len(failures)} case(s) failed to evaluate; the reported rates "
            "cover only the cases that completed, so they do not describe "
            "the whole split."
        )
        # An incomplete run must not publish headline behaviour metrics: the
        # denominators would not cover the split.
        headline_block = {}
    metadata = report_module.RunMetadata(
        evaluation="qa",
        run_kind="plumbing_only" if provider_name == "fake" else "live",
        provider=provider_name,
        model=_model_identifier(provider_name),
        prompt_version=_prompt_metadata(provider_name)[0],
        prompt_hash=_prompt_metadata(provider_name)[1],
        git=git_state,
        split=split,
        dataset_id=manifest.dataset_id,
        dataset_fingerprint=dataset_module.dataset_fingerprint(manifest),
        metric_definitions_version=manifest.metric_definitions_version,
        gold_review_status=review_summary(
            load_split(data_dir, split)
        ),
        sample_count=len(cases),
        evaluated_count=len(rows),
        failed=failures,
        headline_available=complete,
        headline_note=(
            (
                "Behaviour metrics that do not depend on the gold labels: "
                "correct abstention, cross-organisation isolation and citation "
                "validity. The label-dependent measurements are in the "
                "diagnostics block."
            )
            if complete
            else f"Run is incomplete: {incomplete_reason}"
        ),
        complete=complete,
        incomplete_reason=incomplete_reason,
    )
    report = report_module.build_report(
        metadata,
        {"headline": headline_block, "diagnostics": diagnostics_block},
        rows,
    )
    report_module.validate_report(report)
    json_path, markdown_path = report_module.write_reports(report, reports_dir)
    report["report_paths"] = {
        "json": str(json_path),
        "markdown": str(markdown_path),
    }
    return report


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m evals.run_qa",
        description="Evaluate ThreadLine question-answering behaviour.",
    )
    parser.add_argument(
        "--provider",
        default="fake",
        choices=("fake", "openai"),
        help="Which answer provider to evaluate. 'fake' is a plumbing-only run.",
    )
    parser.add_argument(
        "--split",
        default="dev",
        choices=("dev", "test"),
        help="Which dataset split to evaluate.",
    )
    parser.add_argument(
        "--data-dir",
        default=str(DATA_DIR),
        help="Dataset directory (defaults to evals/data).",
    )
    parser.add_argument(
        "--reports-dir",
        default=str(REPORTS_DIR),
        help="Where to write the generated reports (defaults to evals/reports).",
    )
    args = parser.parse_args(argv)

    try:
        report = run(
            split=args.split,
            provider_name=args.provider,
            data_dir=Path(args.data_dir),
            reports_dir=Path(args.reports_dir),
        )
    except DatasetIntegrityError as exc:
        print(f"dataset integrity error: {exc}", file=sys.stderr)
        return 2

    print(report["banner"])
    print(
        f"split={report['split']} provider={report['provider']} "
        f"cases={report['sample_count']} evaluated={report['evaluated_count']}"
    )
    print(
        "headline quality metrics: "
        + ("available" if report["headline_available"] else "UNAVAILABLE")
    )
    headline = report["metrics"]["headline"]
    diagnostics = report["metrics"]["diagnostics"]
    if headline:
        print(
            f"  correct abstention rate: {headline['correct_abstention_rate']} "
            f"(n={headline['unanswerable_cases_evaluated']})"
        )
        print(
            f"  isolation failures: {headline['isolation_failure_count']} "
            f"(n={headline['isolation_cases_evaluated']})"
        )
        print(
            f"  citation validity: {headline['citation_validity_rate']} "
            f"({headline['citations_valid']}/{headline['citations_returned']} citations)"
        )
    print(
        f"  diagnostics (draft labels, not a quality metric): "
        f"answerable_success_rate={diagnostics['answerable_success_rate']} "
        f"(n={diagnostics['answerable_cases_evaluated']})"
    )
    if not report["complete"]:
        print(f"  INCOMPLETE: {report['incomplete_reason']}")
    print(f"  report: {report['report_paths']['json']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
