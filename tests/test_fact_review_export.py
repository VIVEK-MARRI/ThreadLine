"""Stage 51 — correction export tests.

The export must produce usable evaluation material from human review
decisions without ever becoming verified ground truth, and without touching
the Stage 44 gold dataset.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
GOLD_DIR = REPO / "evals" / "data" / "gold"
MANIFEST = REPO / "evals" / "data" / "manifest.json"


def _load_export_module():
    path = REPO / "scripts" / "export_corrections.py"
    spec = importlib.util.spec_from_file_location("export_corrections", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


EXPORT = _load_export_module()

EXCERPT = "we are still blocked on the payment gateway."
TRANSCRIPT = "Rahul: we are still blocked on the payment gateway."


def _seed_meeting(store) -> None:
    """Insert the meeting the review records refer to."""
    meeting_payload = {
        "meeting_id": "m-export-1",
        "title": "Export sync",
        "transcript": TRANSCRIPT,
        "meeting_date": "2026-08-23T10:00:00Z",
        "participants": ["Rahul"],
        "ingested_at": "2026-08-23T10:05:00Z",
        "source_revision": 1,
        "organisation_id": "org-export",
    }
    with store.transaction() as connection:
        connection.execute(
            "INSERT INTO meetings(meeting_id, meeting_date, payload, source_revision, "
            "organisation_id) VALUES (?, ?, ?, ?, ?)",
            (
                "m-export-1",
                "2026-08-23T10:00:00Z",
                json.dumps(meeting_payload),
                1,
                "org-export",
            ),
        )


def _durable_store(tmp_path):
    """A durable store holding a meeting, an extraction and review records."""
    from app.models.extraction import Evidence, ExtractionResult, Issue
    from app.models.review import (
        ReviewAction,
        ReviewRevision,
        ReviewState,
        ReviewStatus,
    )
    from app.persistence.sqlite_store import SQLiteSourceStore
    from app.repositories.sqlite_review_repository import SQLiteFactReviewRepository

    store = SQLiteSourceStore(tmp_path / "source.db")
    _seed_meeting(store)

    result = ExtractionResult(
        meeting_id="m-export-1",
        extracted_at="2026-08-23T10:00:00Z",
        source_revision=1,
        organisation_id="org-export",
        issues=[
            Issue(
                description="Payment gateway is blocked.",
                evidence=Evidence(
                    source_text=EXCERPT,
                    transcript_start=7,
                    transcript_end=51,
                    match_type="exact",
                    match_score=1.0,
                    speaker="Rahul",
                    grounded=True,
                ),
            )
        ],
    )
    _ = result  # the extraction is only used for its identity; the review
    # records below are what the export reads.

    repository = SQLiteFactReviewRepository(store)
    now = "2026-08-24T09:00:00+00:00"
    for index, (fact_id, status, action) in enumerate(
        (
            ("fact-confirmed", ReviewStatus.CONFIRMED, ReviewAction.CONFIRMED),
            ("fact-edited", ReviewStatus.EDITED, ReviewAction.EDITED),
            ("fact-rejected", ReviewStatus.REJECTED, ReviewAction.REJECTED),
        )
    ):
        state = ReviewState(
            fact_id=fact_id,
            meeting_id="m-export-1",
            organisation_id="org-export",
            fact_type="issue",
            status=status,
            effective_values={"description": "Payment gateway is blocked."},
            original_values={"description": "Payment gateway is blocked."},
            evidence_excerpt=EXCERPT,
            evidence_start=7,
            evidence_end=51,
            match_type="exact",
            match_score=1.0,
            speaker="Rahul",
            grounded=True,
            source_revision=1,
            reviewer_user_id="user-1",
            reviewed_at=now,
            revision_version=2,
            created_at=now,
            updated_at=now,
        )
        revision = ReviewRevision(
            revision_id=f"rev-{index}",
            fact_id=fact_id,
            meeting_id="m-export-1",
            organisation_id="org-export",
            fact_type="issue",
            sequence=2,
            action=action,
            resulting_status=status,
            reviewer_user_id="user-1",
            reviewed_at=now,
            reason=None,
            previous_values={},
            resulting_values=state.effective_values,
            evidence_start=7,
            evidence_end=51,
            source_revision=1,
            created_at=now,
        )
        repository.apply_review(state, revision, expected_version=0)
    return store


class TestCorrectionExport:
    def test_export_lists_every_reviewed_record(self, tmp_path):
        store = _durable_store(tmp_path)
        try:
            export = EXPORT.build_export(store)
        finally:
            store.close()
        assert export["summary"]["records"] == 3
        assert export["summary"]["confirmed"] == 1
        assert export["summary"]["edited"] == 1
        assert export["summary"]["rejected"] == 1

    def test_every_record_carries_human_attribution(self, tmp_path):
        store = _durable_store(tmp_path)
        try:
            export = EXPORT.build_export(store)
        finally:
            store.close()
        assert export["label_source"] == "human"
        for record in export["records"]:
            assert record["label_source"] == "human"
            assert record["reviewer_user_id"] == "user-1"
            assert record["reviewed_at"]
            assert record["evidence_excerpt"] == EXCERPT
            assert record["evidence_start"] == 7
            assert record["evidence_end"] == 51

    def test_rejected_facts_are_corrections_not_positive_labels(self, tmp_path):
        store = _durable_store(tmp_path)
        try:
            export = EXPORT.build_export(store)
        finally:
            store.close()
        rejected = [c for c in export["corrections"] if c["action"] == "rejected"]
        assert len(rejected) == 1
        assert rejected[0]["label_source"] == "human"
        # A rejection never appears as a positive gold candidate.
        candidates = json.dumps(export["gold_candidates"])
        assert "fact-rejected" not in candidates
        # It is still visible as a record.
        assert any(r["fact_id"] == "fact-rejected" for r in export["records"])

    def test_confirmed_and_edited_facts_become_gold_candidates(self, tmp_path):
        store = _durable_store(tmp_path)
        try:
            export = EXPORT.build_export(store)
        finally:
            store.close()
        assert len(export["gold_candidates"]) == 2
        for candidate in export["gold_candidates"]:
            assert candidate["label_source"] == "human"
            assert candidate["fact_type"] == "issue"
            assert candidate["evidence_excerpt"] == EXCERPT
            assert candidate["evidence_start"] == 7
            assert candidate["evidence_end"] == 51

    def test_gold_candidates_satisfy_the_stage_44_loader(self, tmp_path):
        """The candidates must satisfy the real Stage 44 gold requirements."""
        from evals.dataset import check_gold_grounding
        from evals.metrics import GoldItem

        store = _durable_store(tmp_path)
        try:
            export = EXPORT.build_export(store)
        finally:
            store.close()
        for candidate in export["gold_candidates"]:
            item = GoldItem(
                fact_type=candidate["fact_type"],
                description=candidate["description"],
                evidence_excerpt=candidate["evidence_excerpt"],
                owner=candidate["owner"],
                deadline=candidate["deadline"],
                severity=candidate["severity"],
                evidence_start=candidate["evidence_start"],
                evidence_end=candidate["evidence_end"],
            )
            # The Stage 44 integrity check accepts the candidate as-is.
            check_gold_grounding("m-export-1", TRANSCRIPT, [item])

    def test_export_never_modifies_the_gold_dataset(self, tmp_path):
        before = {
            path: path.read_bytes() for path in sorted(GOLD_DIR.glob("*.json"))
        }
        manifest_before = MANIFEST.read_bytes()

        store = _durable_store(tmp_path)
        try:
            export = EXPORT.build_export(store)
        finally:
            store.close()
        output = tmp_path / "corrections.json"
        output.write_text(json.dumps(export), encoding="utf-8")

        for path, content in before.items():
            assert path.read_bytes() == content
        assert MANIFEST.read_bytes() == manifest_before

    def test_export_refuses_to_write_into_the_gold_dataset(self, tmp_path):
        with pytest.raises(SystemExit) as excinfo:
            EXPORT._guard_output(GOLD_DIR / "human-review.gold.json")
        assert "refusing to write into the Stage 44 gold dataset" in str(excinfo.value)

    def test_export_refuses_to_overwrite_an_existing_file(self, tmp_path):
        target = tmp_path / "corrections.json"
        target.write_text("{}", encoding="utf-8")
        with pytest.raises(SystemExit) as excinfo:
            EXPORT._guard_output(target)
        assert "refusing to overwrite" in str(excinfo.value)

    def test_export_never_marks_a_label_verified(self, tmp_path):
        """No exported record may carry the Stage 44 promotion field."""
        store = _durable_store(tmp_path)
        try:
            export = EXPORT.build_export(store)
        finally:
            store.close()
        for record in export["records"]:
            assert "review_status" not in record
            assert record.get("review_status") != "verified"
        for candidate in export["gold_candidates"]:
            # A candidate is a candidate: it is not a promoted gold file.
            assert "review_status" not in candidate
            assert candidate.get("review_status") != "verified"

    def test_a_fact_without_valid_offsets_is_not_a_gold_candidate(self, tmp_path):
        """Evidence that cannot be verified never becomes a positive label."""
        from app.models.review import (
            ReviewAction,
            ReviewRevision,
            ReviewState,
            ReviewStatus,
        )
        from app.persistence.sqlite_store import SQLiteSourceStore
        from app.repositories.sqlite_review_repository import SQLiteFactReviewRepository

        store = SQLiteSourceStore(tmp_path / "source.db")
        try:
            _seed_meeting(store)
            repository = SQLiteFactReviewRepository(store)
            now = "2026-08-24T09:00:00+00:00"
            state = ReviewState(
                fact_id="fact-no-offsets",
                meeting_id="m-export-1",
                organisation_id="org-export",
                fact_type="issue",
                status=ReviewStatus.CONFIRMED,
                effective_values={"description": "Something."},
                original_values={"description": "Something."},
                evidence_excerpt="A quote that is not in the transcript.",
                evidence_start=None,
                evidence_end=None,
                match_type="unverified",
                match_score=None,
                speaker=None,
                grounded=False,
                source_revision=1,
                reviewer_user_id="user-1",
                reviewed_at=now,
                revision_version=2,
                created_at=now,
                updated_at=now,
            )
            revision = ReviewRevision(
                revision_id="rev-no-offsets",
                fact_id="fact-no-offsets",
                meeting_id="m-export-1",
                organisation_id="org-export",
                fact_type="issue",
                sequence=2,
                action=ReviewAction.CONFIRMED,
                resulting_status=ReviewStatus.CONFIRMED,
                reviewer_user_id="user-1",
                reviewed_at=now,
                reason=None,
                previous_values={},
                resulting_values=state.effective_values,
                evidence_start=None,
                evidence_end=None,
                source_revision=1,
                created_at=now,
            )
            repository.apply_review(state, revision, expected_version=0)
            export = EXPORT.build_export(store)
        finally:
            store.close()
        assert export["summary"]["gold_candidates"] == 0
        assert any(
            entry["fact_id"] == "fact-no-offsets" for entry in export["skipped"]
        )
