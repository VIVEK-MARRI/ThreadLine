"""Stage 44 — dataset integrity and evaluation harness tests.

These tests cover the dataset loader, the split rules, the separation of
verified headline metrics from draft-label diagnostics, and the two offline
harness runners.  The organisation-isolation test drives the real scoped
service boundary rather than a simulated one.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evals import dataset as dataset_module
from evals import run_extraction
from evals import run_qa
from evals.dataset import DatasetIntegrityError

#: The dataset that ships with the repository.
DATA_DIR = Path(__file__).resolve().parent.parent / "evals" / "data"


# ---------------------------------------------------------------------------
# Manifest and split integrity
# ---------------------------------------------------------------------------

class TestManifestIntegrity:
    def test_manifest_loads(self):
        manifest = dataset_module.load_manifest(DATA_DIR)
        assert manifest.dataset_id
        assert set(manifest.splits) == {"dev", "test"}

    def test_splits_have_twelve_transcripts_each(self):
        manifest = dataset_module.load_manifest(DATA_DIR)
        assert len(manifest.splits["dev"]) == 12
        assert len(manifest.splits["test"]) == 12

    def test_dev_and_test_do_not_overlap(self):
        manifest = dataset_module.load_manifest(DATA_DIR)
        assert not set(manifest.splits["dev"]) & set(manifest.splits["test"])

    def test_every_transcript_belongs_to_exactly_one_split(self):
        manifest = dataset_module.load_manifest(DATA_DIR)
        listed = [
            transcript_id
            for ids in manifest.splits.values()
            for transcript_id in ids
        ]
        assert len(listed) == len(set(listed))
        assert set(listed) == set(manifest.transcripts)

    def test_a_manifest_with_overlapping_splits_is_rejected(self, tmp_path):
        payload = json.loads(
            (DATA_DIR / "manifest.json").read_text(encoding="utf-8")
        )
        payload["splits"]["test"].append(payload["splits"]["dev"][0])
        (tmp_path / "manifest.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )
        with pytest.raises(DatasetIntegrityError):
            dataset_module.load_manifest(tmp_path)


# ---------------------------------------------------------------------------
# Gold integrity
# ---------------------------------------------------------------------------

class TestGoldIntegrity:
    def test_both_splits_load_with_valid_gold(self):
        for split in ("dev", "test"):
            cases = dataset_module.load_split(DATA_DIR, split)
            assert len(cases) == 12
            for case in cases:
                for item in case.gold_items:
                    assert item.evidence_excerpt in case.text
                    assert case.text[
                        item.evidence_start : item.evidence_end
                    ] == item.evidence_excerpt

    def test_every_excerpt_is_verbatim_and_offsets_select_it(self):
        for split in ("dev", "test"):
            for case in dataset_module.load_split(DATA_DIR, split):
                for item in case.gold_items:
                    assert case.text[
                        item.evidence_start : item.evidence_end
                    ] == item.evidence_excerpt

    def test_an_invented_quote_is_rejected(self, tmp_path):
        source = dataset_module.load_split(DATA_DIR, "dev")[0]
        bad = source.gold_items[0].__class__(
            fact_type=source.gold_items[0].fact_type,
            description="invented",
            evidence_excerpt="this sentence is not in the transcript",
            evidence_start=0,
            evidence_end=10,
        )
        with pytest.raises(DatasetIntegrityError):
            dataset_module.check_gold_grounding(
                source.transcript_id, source.text, [bad]
            )

    def test_offsets_that_do_not_select_the_excerpt_are_rejected(self):
        source = dataset_module.load_split(DATA_DIR, "dev")[0]
        item = source.gold_items[0]
        shifted = item.__class__(
            fact_type=item.fact_type,
            description=item.description,
            evidence_excerpt=item.evidence_excerpt,
            evidence_start=(item.evidence_start or 0) + 1,
            evidence_end=(item.evidence_end or 0) + 1,
        )
        with pytest.raises(DatasetIntegrityError):
            dataset_module.check_gold_grounding(
                source.transcript_id, source.text, [shifted]
            )

    def test_out_of_range_offsets_are_rejected(self):
        source = dataset_module.load_split(DATA_DIR, "dev")[0]
        item = source.gold_items[0]
        broken = item.__class__(
            fact_type=item.fact_type,
            description=item.description,
            evidence_excerpt=item.evidence_excerpt,
            evidence_start=0,
            evidence_end=10_000_000,
        )
        with pytest.raises(DatasetIntegrityError):
            dataset_module.check_gold_grounding(
                source.transcript_id, source.text, [broken]
            )

    def test_an_unsupported_fact_type_is_rejected(self, tmp_path):
        payload = json.loads(
            (DATA_DIR / "gold" / "dev-01.gold.json").read_text(encoding="utf-8")
        )
        payload["items"][0]["fact_type"] = "observation"
        (tmp_path / "dev-01.gold.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )
        with pytest.raises(DatasetIntegrityError):
            dataset_module._load_gold(
                tmp_path,
                "dev-01",
                {"gold_file": "dev-01.gold.json"},
            )


# ---------------------------------------------------------------------------
# Verified versus draft separation
# ---------------------------------------------------------------------------

class TestReviewStatusSeparation:
    def test_no_gold_is_verified_yet(self):
        for split in ("dev", "test"):
            cases = dataset_module.load_split(DATA_DIR, split)
            assert dataset_module.verified_cases(cases) == []

    def test_review_summary_counts_transcripts_and_items(self):
        cases = dataset_module.load_split(DATA_DIR, "dev")
        summary = dataset_module.review_summary(cases)
        assert summary["transcripts_draft"] == 12
        assert summary["gold_items_draft"] == sum(
            len(case.gold_items) for case in cases
        )

    def test_draft_gold_is_excluded_from_the_headline_metrics(self, tmp_path):
        report = run_extraction.run(
            split="dev",
            provider_name="fake",
            data_dir=DATA_DIR,
            reports_dir=tmp_path,
        )
        assert report["headline_available"] is False
        # The headline block is empty: no verified-gold number is published.
        assert report["metrics"]["headline"] == {}
        # The diagnostics block still carries the useful numbers, labelled.
        diagnostics = report["metrics"]["diagnostics"]
        assert diagnostics["gold_items"] > 0
        assert "DIAGNOSTIC" in diagnostics["label"]

    def test_a_verified_gold_file_produces_headline_metrics(self, tmp_path):
        # Promote one transcript's gold to verified, in a copy of the dataset.
        data_dir = tmp_path / "data"
        _copy_dataset(data_dir)
        gold_path = data_dir / "gold" / "dev-01.gold.json"
        payload = json.loads(gold_path.read_text(encoding="utf-8"))
        payload["review_status"] = "verified"
        gold_path.write_text(json.dumps(payload), encoding="utf-8")
        manifest_path = data_dir / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["transcripts"]["dev-01"]["review_status"] = "verified"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        report = run_extraction.run(
            split="dev",
            provider_name="fake",
            data_dir=data_dir,
            reports_dir=tmp_path / "reports",
        )
        assert report["headline_available"] is True
        headline = report["metrics"]["headline"]
        assert headline["gold_items"] > 0
        assert headline["precision"] is not None
        # The diagnostics block still exists and is still labelled.
        assert "DIAGNOSTIC" in report["metrics"]["diagnostics"]["label"]


def _copy_dataset(target: Path) -> None:
    """Copy the shipped dataset into a temporary directory."""
    import shutil

    shutil.copytree(DATA_DIR, target)


# ---------------------------------------------------------------------------
# QA case references
# ---------------------------------------------------------------------------

class TestQACaseReferences:
    def test_every_case_references_its_own_split(self):
        manifest = dataset_module.load_manifest(DATA_DIR)
        for split in ("dev", "test"):
            for case in dataset_module.load_qa_cases(DATA_DIR, split):
                declared = manifest.transcripts[case.transcript_id]["split"]
                if declared != split:
                    assert case.cross_split_reference is True

    def test_a_missing_transcript_reference_is_rejected(self, tmp_path):
        data_dir = tmp_path / "data"
        _copy_dataset(data_dir)
        path = data_dir / "qa" / "test.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["cases"][0]["transcript_id"] = "does-not-exist"
        path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(DatasetIntegrityError) as excinfo:
            dataset_module.load_qa_cases(data_dir, "test")
        assert "unknown transcript" in str(excinfo.value)

    def test_a_cross_split_reference_is_rejected_unless_declared(self, tmp_path):
        data_dir = tmp_path / "data"
        _copy_dataset(data_dir)
        path = data_dir / "qa" / "test.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["cases"][0]["transcript_id"] = "dev-01"
        path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(DatasetIntegrityError) as excinfo:
            dataset_module.load_qa_cases(data_dir, "test")
        assert "cross_split_reference" in str(excinfo.value)

    def test_a_declared_cross_split_reference_is_permitted(self, tmp_path):
        data_dir = tmp_path / "data"
        _copy_dataset(data_dir)
        path = data_dir / "qa" / "test.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["cases"][0]["transcript_id"] = "dev-01"
        payload["cases"][0]["cross_split_reference"] = True
        path.write_text(json.dumps(payload), encoding="utf-8")
        cases = dataset_module.load_qa_cases(data_dir, "test")
        assert cases[0].cross_split_reference is True

    def test_an_unknown_case_kind_is_rejected(self, tmp_path):
        data_dir = tmp_path / "data"
        _copy_dataset(data_dir)
        path = data_dir / "qa" / "dev.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["cases"][0]["kind"] = "tricky"
        path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(DatasetIntegrityError):
            dataset_module.load_qa_cases(data_dir, "dev")


# ---------------------------------------------------------------------------
# The offline runners
# ---------------------------------------------------------------------------

class TestExtractionRunner:
    def test_fake_extraction_run_executes(self, tmp_path):
        report = run_extraction.run(
            split="dev",
            provider_name="fake",
            data_dir=DATA_DIR,
            reports_dir=tmp_path,
        )
        assert report["evaluation"] == "extraction"
        assert report["run_kind"] == "plumbing_only"
        assert report["sample_count"] == 12
        assert report["evaluated_count"] == 12
        assert report["failed"] == []
        assert report["complete"] is True
        # The report is written as JSON and Markdown with a shared stem.
        json_path = Path(report["report_paths"]["json"])
        markdown_path = Path(report["report_paths"]["markdown"])
        assert json_path.is_file()
        assert markdown_path.is_file()
        assert json_path.stem == markdown_path.stem

    def test_fake_run_is_labelled_plumbing_only(self, tmp_path):
        report = run_extraction.run(
            split="dev",
            provider_name="fake",
            data_dir=DATA_DIR,
            reports_dir=tmp_path,
        )
        assert report["banner"] == "PLUMBING ONLY — NOT A MODEL-QUALITY RESULT"
        markdown = Path(report["report_paths"]["markdown"]).read_text(
            encoding="utf-8"
        )
        assert "PLUMBING ONLY" in markdown

    def test_grounding_is_measured_over_every_raw_excerpt(self, tmp_path):
        report = run_extraction.run(
            split="dev",
            provider_name="fake",
            data_dir=DATA_DIR,
            reports_dir=tmp_path,
        )
        grounding = report["metrics"]["diagnostics"]["grounding"]
        assert grounding["total"] > 0
        # The denominator is the number of raw excerpts.
        assert (
            grounding["exact"]
            + grounding["normalized"]
            + grounding["fuzzy"]
            + grounding["not_found"]
            == grounding["total"]
        )
        for rate in grounding["rates"].values():
            assert rate is None or 0.0 <= rate <= 1.0

    def test_a_run_does_not_create_a_baseline(self, tmp_path):
        run_extraction.run(
            split="dev",
            provider_name="fake",
            data_dir=DATA_DIR,
            reports_dir=tmp_path,
        )
        assert not (tmp_path / "baseline.json").exists()
        assert not (DATA_DIR.parent / "baseline.json").exists()


class TestQaRunner:
    def test_fake_qa_run_executes(self, tmp_path):
        report = run_qa.run(
            split="dev",
            provider_name="fake",
            data_dir=DATA_DIR,
            reports_dir=tmp_path,
        )
        assert report["evaluation"] == "qa"
        assert report["run_kind"] == "plumbing_only"
        assert report["sample_count"] == 4
        assert report["evaluated_count"] == 4
        assert report["failed"] == []
        assert report["complete"] is True

    def test_qa_metrics_carry_their_denominators(self, tmp_path):
        report = run_qa.run(
            split="dev",
            provider_name="fake",
            data_dir=DATA_DIR,
            reports_dir=tmp_path,
        )
        headline = report["metrics"]["headline"]
        assert headline["unanswerable_cases_evaluated"] == 1
        assert headline["isolation_cases_evaluated"] == 1
        assert headline["citations_returned"] > 0
        assert headline["citations_valid"] <= headline["citations_returned"]
        assert headline["citation_validity_rate"] is not None

    def test_label_dependent_metrics_are_diagnostics(self, tmp_path):
        report = run_qa.run(
            split="dev",
            provider_name="fake",
            data_dir=DATA_DIR,
            reports_dir=tmp_path,
        )
        diagnostics = report["metrics"]["diagnostics"]
        assert "DIAGNOSTIC" in diagnostics["label"]
        assert "answerable_success_rate" in diagnostics
        assert "answerable_success_rate" not in report["metrics"]["headline"]

    def test_isolation_probe_uses_the_real_scoped_boundary(self, tmp_path):
        """The other organisation's evidence must never reach the requester."""
        report = run_qa.run(
            split="dev",
            provider_name="fake",
            data_dir=DATA_DIR,
            reports_dir=tmp_path,
        )
        isolation = [
            row for row in report["per_sample"] if row["kind"] == "isolation"
        ]
        assert isolation, "the dev split must contain an isolation probe"
        for row in isolation:
            assert row["success"] is True
            assert row["abstained"] is True
            assert row["citations"] == 0

    def test_a_failing_case_marks_the_run_incomplete(self, tmp_path):
        data_dir = tmp_path / "data"
        _copy_dataset(data_dir)
        path = data_dir / "qa" / "dev.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["cases"][0]["entity_name"] = ""
        path.write_text(json.dumps(payload), encoding="utf-8")

        report = run_qa.run(
            split="dev",
            provider_name="fake",
            data_dir=data_dir,
            reports_dir=tmp_path,
        )
        assert report["failed"], "the broken case must be recorded as failed"
        assert report["complete"] is False
        assert report["incomplete_reason"]
        # No headline metrics are published for an incomplete run.
        assert report["metrics"]["headline"] == {}
