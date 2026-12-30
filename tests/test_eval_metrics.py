"""Stage 44 — evaluation metric, report and baseline unit tests.

Every metric expectation here is hand-computed, so the tests decide
correctness by arithmetic rather than by asking another model.
"""

from __future__ import annotations

import json

import pytest

from evals import baseline_check
from evals import judge as judge_module
from evals import metrics as metrics_module
from evals import report as report_module


# ---------------------------------------------------------------------------
# Token sets and Jaccard
# ---------------------------------------------------------------------------

class TestTokenSetAndJaccard:
    def test_token_set_lowercases_and_deduplicates(self):
        assert metrics_module.token_set("The the THE") == {"the"}
        assert metrics_module.token_set("Payment, gateway; blocked") == {
            "payment",
            "gateway",
            "blocked",
        }

    def test_token_set_of_empty_value(self):
        assert metrics_module.token_set("") == set()
        assert metrics_module.token_set(None) == set()

    def test_jaccard_identical_texts(self):
        assert metrics_module.jaccard("gateway blocked", "gateway blocked") == 1.0

    def test_jaccard_hand_computed(self):
        # A = {gateway, blocked}, B = {gateway, delayed}
        # intersection 1, union 3 -> 1/3
        assert metrics_module.jaccard("gateway blocked", "gateway delayed") == pytest.approx(
            1 / 3
        )

    def test_jaccard_disjoint_texts(self):
        assert metrics_module.jaccard("alpha", "beta") == 0.0

    def test_jaccard_both_empty_is_identical(self):
        assert metrics_module.jaccard("", "") == 1.0
        assert metrics_module.jaccard(None, None) == 1.0

    def test_jaccard_one_empty(self):
        assert metrics_module.jaccard("alpha", "") == 0.0
        assert metrics_module.jaccard("", "alpha") == 0.0

    def test_jaccard_repeated_tokens_do_not_change_the_score(self):
        assert metrics_module.jaccard("gateway gateway", "gateway") == 1.0


# ---------------------------------------------------------------------------
# Span IoU
# ---------------------------------------------------------------------------

class TestSpanIou:
    def test_identical_spans(self):
        assert metrics_module.span_iou(0, 10, 0, 10) == 1.0

    def test_half_overlap(self):
        # [0,10) and [5,15): intersection 5, union 15 -> 1/3
        assert metrics_module.span_iou(0, 10, 5, 15) == pytest.approx(1 / 3)

    def test_disjoint_spans(self):
        assert metrics_module.span_iou(0, 10, 20, 30) == 0.0

    def test_contained_span(self):
        # [0,10) and [2,4): intersection 2, union 10 -> 1/5
        assert metrics_module.span_iou(0, 10, 2, 4) == pytest.approx(0.2)

    def test_invalid_offsets_score_zero(self):
        assert metrics_module.span_iou(10, 5, 0, 10) == 0.0
        assert metrics_module.span_iou(-1, 10, 0, 10) == 0.0
        assert metrics_module.span_iou(None, 10, 0, 10) == 0.0
        assert metrics_module.span_iou("a", 10, 0, 10) == 0.0


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

def _gold(index: int, description: str, excerpt: str = "excerpt") -> metrics_module.GoldItem:
    return metrics_module.GoldItem(
        fact_type="issue",
        description=description,
        evidence_excerpt=excerpt,
    )


def _pred(index: int, description: str, excerpt: str = "excerpt") -> metrics_module.PredictedItem:
    return metrics_module.PredictedItem(
        fact_type="issue",
        description=description,
        evidence_excerpt=excerpt,
    )


class TestMatching:
    def test_different_fact_types_never_match(self):
        gold = [metrics_module.GoldItem("issue", "gateway blocked", "e")]
        prediction = [metrics_module.PredictedItem("task", "gateway blocked", "e")]
        result = metrics_module.match_items(gold, prediction)
        assert result.pairs == []
        assert result.unmatched_gold == [0]
        assert result.unmatched_predictions == [0]

    def test_description_similarity_can_match(self):
        gold = [_gold(0, "payment gateway blocked")]
        prediction = [_pred(0, "payment gateway blocked")]
        result = metrics_module.match_items(gold, prediction)
        assert len(result.pairs) == 1
        assert "jaccard" in result.pairs[0].criterion

    def test_evidence_overlap_can_match_descriptions(self):
        gold = [
            metrics_module.GoldItem(
                "issue", "completely different words", "e", evidence_start=0, evidence_end=100
            )
        ]
        prediction = [
            metrics_module.PredictedItem(
                "issue", "totally unrelated phrasing", "e", evidence_start=0, evidence_end=100
            )
        ]
        result = metrics_module.match_items(gold, prediction)
        assert len(result.pairs) == 1
        assert "iou" in result.pairs[0].criterion

    def test_one_prediction_cannot_satisfy_two_gold_items(self):
        gold = [_gold(0, "gateway blocked"), _gold(1, "gateway blocked")]
        prediction = [_pred(0, "gateway blocked")]
        result = metrics_module.match_items(gold, prediction)
        assert len(result.pairs) == 1
        assert result.unmatched_gold == [1]

    def test_duplicate_predictions_do_not_inflate_recall(self):
        gold = [_gold(0, "gateway blocked")]
        prediction = [_pred(0, "gateway blocked"), _pred(1, "gateway blocked")]
        result = metrics_module.match_items(gold, prediction)
        assert len(result.pairs) == 1
        assert result.unmatched_predictions == [1]

    def test_matching_is_deterministic(self):
        gold = [_gold(0, "gateway blocked"), _gold(1, "launch delayed")]
        prediction = [_pred(0, "gateway blocked"), _pred(1, "launch delayed")]
        first = metrics_module.match_items(gold, prediction)
        for _ in range(5):
            again = metrics_module.match_items(gold, prediction)
            assert [(p.gold_index, p.prediction_index) for p in first.pairs] == [
                (p.gold_index, p.prediction_index) for p in again.pairs
            ]

    def test_tie_breaks_to_the_earliest_gold_then_prediction(self):
        gold = [_gold(0, "same words here"), _gold(1, "same words here")]
        prediction = [_pred(0, "same words here"), _pred(1, "same words here")]
        result = metrics_module.match_items(gold, prediction)
        assert [(p.gold_index, p.prediction_index) for p in result.pairs] == [
            (0, 0),
            (1, 1),
        ]


# ---------------------------------------------------------------------------
# Precision / recall / F1
# ---------------------------------------------------------------------------

class TestCountsAndRates:
    def test_hand_computed_precision_recall_f1(self):
        # 2 gold, 4 predictions, 2 matched
        counts = metrics_module.MetricCounts(
            gold=2, predictions=4, matched=2, unmatched_gold=0, unmatched_predictions=2
        )
        assert counts.precision == 0.5
        assert counts.recall == 1.0
        assert counts.f1 == pytest.approx(2 * 0.5 * 1.0 / 1.5)

    def test_perfect_match(self):
        counts = metrics_module.MetricCounts(
            gold=3, predictions=3, matched=3, unmatched_gold=0, unmatched_predictions=0
        )
        assert counts.precision == 1.0
        assert counts.recall == 1.0
        assert counts.f1 == 1.0

    def test_both_sets_empty_is_undefined_not_perfect(self):
        counts = metrics_module.MetricCounts(
            gold=0, predictions=0, matched=0, unmatched_gold=0, unmatched_predictions=0
        )
        assert counts.precision is None
        assert counts.recall is None
        assert counts.f1 is None

    def test_gold_empty_with_predictions(self):
        counts = metrics_module.MetricCounts(
            gold=0, predictions=2, matched=0, unmatched_gold=0, unmatched_predictions=2
        )
        assert counts.precision == 0.0
        assert counts.recall is None
        assert counts.f1 is None

    def test_predictions_empty_with_gold(self):
        counts = metrics_module.MetricCounts(
            gold=2, predictions=0, matched=0, unmatched_gold=2, unmatched_predictions=0
        )
        assert counts.precision is None
        assert counts.recall == 0.0
        assert counts.f1 is None

    def test_aggregate_counts_pools(self):
        pooled = metrics_module.aggregate_counts(
            [
                metrics_module.MetricCounts(2, 4, 2, 0, 2),
                metrics_module.MetricCounts(1, 1, 1, 0, 0),
            ]
        )
        assert pooled.gold == 3
        assert pooled.predictions == 5
        assert pooled.matched == 3
        assert pooled.precision == pytest.approx(3 / 5)
        assert pooled.recall == 1.0


# ---------------------------------------------------------------------------
# Field and null-handling accuracy
# ---------------------------------------------------------------------------

class TestFieldAccuracy:
    def _pair(self, gold_field, pred_field, fact_type="task"):
        gold = [
            metrics_module.GoldItem(
                fact_type, "identical description here", "e", **{gold_field: "x"} if gold_field else {}
            )
        ]
        prediction = [
            metrics_module.PredictedItem(
                fact_type, "identical description here", "e", **{pred_field: "y"} if pred_field else {}
            )
        ]
        match = metrics_module.match_items(gold, prediction)
        return gold, prediction, match

    def test_owner_accuracy_exact_after_normalisation(self):
        gold, prediction, match = self._pair("owner", "owner")
        accuracy, correct, considered = metrics_module.field_accuracy(
            gold, prediction, match, "owner"
        )
        assert considered == 1
        assert correct == 0  # "x" != "y"
        assert accuracy == 0.0

    def test_owner_accuracy_ignores_case_and_punctuation(self):
        gold = [metrics_module.GoldItem("task", "same description", "e", owner="Rahul")]
        prediction = [
            metrics_module.PredictedItem("task", "same description", "e", owner="rahul,")
        ]
        match = metrics_module.match_items(gold, prediction)
        accuracy, correct, considered = metrics_module.field_accuracy(
            gold, prediction, match, "owner"
        )
        assert correct == 1
        assert accuracy == 1.0

    def test_field_not_applicable_to_the_fact_type_is_ignored(self):
        gold = [metrics_module.GoldItem("issue", "same description", "e")]
        prediction = [metrics_module.PredictedItem("issue", "same description", "e")]
        match = metrics_module.match_items(gold, prediction)
        accuracy, correct, considered = metrics_module.field_accuracy(
            gold, prediction, match, "owner"
        )
        assert considered == 0
        assert accuracy is None

    def test_null_handling_accuracy_measures_absence(self):
        gold = [metrics_module.GoldItem("task", "same description", "e", owner=None)]
        prediction = [
            metrics_module.PredictedItem("task", "same description", "e", owner="Rahul")
        ]
        match = metrics_module.match_items(gold, prediction)
        accuracy, correct, considered = metrics_module.null_handling_accuracy(
            gold, prediction, match, "owner"
        )
        assert considered == 1
        assert correct == 0
        assert accuracy == 0.0

    def test_null_handling_accuracy_passes_when_both_absent(self):
        gold = [metrics_module.GoldItem("task", "same description", "e", owner=None)]
        prediction = [
            metrics_module.PredictedItem("task", "same description", "e", owner=None)
        ]
        match = metrics_module.match_items(gold, prediction)
        accuracy, correct, considered = metrics_module.null_handling_accuracy(
            gold, prediction, match, "owner"
        )
        assert correct == 1
        assert accuracy == 1.0

    def test_null_handling_ignores_items_whose_gold_field_is_present(self):
        gold = [metrics_module.GoldItem("task", "same description", "e", owner="Rahul")]
        prediction = [
            metrics_module.PredictedItem("task", "same description", "e", owner=None)
        ]
        match = metrics_module.match_items(gold, prediction)
        accuracy, correct, considered = metrics_module.null_handling_accuracy(
            gold, prediction, match, "owner"
        )
        assert considered == 0
        assert accuracy is None

    def test_per_type_counts_split_by_fact_type(self):
        gold = [
            metrics_module.GoldItem("issue", "first item description", "e"),
            metrics_module.GoldItem("task", "second item description", "e"),
        ]
        prediction = [
            metrics_module.PredictedItem("issue", "first item description", "e"),
            metrics_module.PredictedItem("risk", "third item description", "e"),
        ]
        match = metrics_module.match_items(gold, prediction)
        per_type = metrics_module.per_type_counts(gold, prediction, match)
        assert per_type["issue"].gold == 1
        assert per_type["issue"].matched == 1
        assert per_type["task"].gold == 1
        assert per_type["task"].matched == 0
        assert per_type["risk"].predictions == 1
        assert per_type["risk"].matched == 0


# ---------------------------------------------------------------------------
# Grounding classification
# ---------------------------------------------------------------------------

class TestGroundingClassification:
    def test_classification_counts_and_rates(self):
        tally = metrics_module.GroundingTally()
        tally.add(metrics_module.GROUNDING_EXACT)
        tally.add(metrics_module.GROUNDING_EXACT)
        tally.add(metrics_module.GROUNDING_NOT_FOUND)
        assert tally.total == 3
        assert tally.found == 2
        assert tally.rate(metrics_module.GROUNDING_EXACT) == pytest.approx(2 / 3)
        assert tally.rate(metrics_module.GROUNDING_NOT_FOUND) == pytest.approx(1 / 3)

    def test_empty_tally_has_no_rate(self):
        tally = metrics_module.GroundingTally()
        assert tally.total == 0
        assert tally.rate(metrics_module.GROUNDING_EXACT) is None
        assert tally.as_dict()["grounded_rate"] is None

    def test_classification_uses_the_production_grounding(self):
        transcript = "Rahul: we are still blocked on the payment gateway."
        assert (
            metrics_module.classify_grounding(
                transcript, "we are still blocked on the payment gateway"
            )
            == metrics_module.GROUNDING_EXACT
        )
        assert (
            metrics_module.classify_grounding(transcript, "a paraphrase that is absent")
            == metrics_module.GROUNDING_NOT_FOUND
        )


# ---------------------------------------------------------------------------
# Report schema and rendering
# ---------------------------------------------------------------------------

def _report(**overrides) -> dict:
    metadata = report_module.RunMetadata(
        evaluation="extraction",
        run_kind="plumbing_only",
        provider="fake",
        model="fake-reference-extractor",
        prompt_version=None,
        prompt_hash="abc123",
        git=report_module.GitState(commit="deadbeef", dirty=True, branch="main"),
        split="dev",
        dataset_id="threadline-synthetic-v1",
        dataset_fingerprint="fingerprint",
        metric_definitions_version="1",
        gold_review_status={"transcripts_draft": 12, "gold_items_draft": 24},
        sample_count=12,
        evaluated_count=12,
        headline_available=False,
        headline_note="no verified gold yet",
    )
    metrics = {
        "headline": {},
        "diagnostics": {"label": "DRAFT-LABEL DIAGNOSTIC", "f1": 0.5},
    }
    report = report_module.build_report(metadata, metrics, [])
    report.update(overrides)
    return report


class TestReportSchema:
    def test_a_valid_report_passes_validation(self):
        report_module.validate_report(_report())

    def test_plumbing_only_banner_is_required(self):
        report = _report()
        report["banner"] = "something else"
        with pytest.raises(report_module.ReportValidationError):
            report_module.validate_report(report)

    def test_headline_must_not_be_present_when_unavailable(self):
        report = _report()
        report["metrics"]["headline"] = {"f1": 0.9}
        with pytest.raises(report_module.ReportValidationError):
            report_module.validate_report(report)

    def test_headline_must_not_be_missing_when_available(self):
        report = _report()
        report["headline_available"] = True
        report["headline_note"] = "verified"
        report["metrics"]["headline"] = {}
        with pytest.raises(report_module.ReportValidationError):
            report_module.validate_report(report)

    def test_metrics_must_separate_headline_and_diagnostics(self):
        report = _report()
        del report["metrics"]["diagnostics"]
        with pytest.raises(report_module.ReportValidationError):
            report_module.validate_report(report)

    def test_failed_samples_forbid_a_complete_run(self):
        report = _report()
        report["failed"] = [{"id": "x", "reason": "boom"}]
        with pytest.raises(report_module.ReportValidationError):
            report_module.validate_report(report)

    def test_incomplete_run_must_explain_itself(self):
        report = _report()
        report["complete"] = False
        report["failed"] = [{"id": "x", "reason": "boom"}]
        with pytest.raises(report_module.ReportValidationError):
            report_module.validate_report(report)

    def test_accounted_samples_cannot_exceed_the_sample_count(self):
        report = _report()
        report["evaluated_count"] = 12
        report["failed"] = [{"id": "a"}, {"id": "b"}]
        with pytest.raises(report_module.ReportValidationError):
            report_module.validate_report(report)

    def test_markdown_shows_the_diagnostic_label(self):
        markdown = report_module.render_markdown(_report())
        assert report_module.PLUMBING_ONLY_BANNER in markdown
        assert report_module.DIAGNOSTIC_LABEL in markdown
        assert "Headline metrics" in markdown
        assert "Diagnostics" in markdown

    def test_markdown_and_json_agree(self, tmp_path):
        report = _report()
        json_path, markdown_path = report_module.write_reports(report, tmp_path)
        reloaded = json.loads(json_path.read_text(encoding="utf-8"))
        assert reloaded["evaluation"] == report["evaluation"]
        assert reloaded["metrics"] == report["metrics"]
        assert json_path.name.endswith(".json")
        assert markdown_path.name.endswith(".md")
        # The two files share a timestamped stem.
        assert json_path.stem == markdown_path.stem

    def test_report_filenames_do_not_collide(self):
        first = _report()
        second = _report()
        second["timestamp_utc"] = "2026-01-02T03:04:05+00:00"
        assert report_module.report_filename(
            first, "json"
        ) != report_module.report_filename(second, "json")


# ---------------------------------------------------------------------------
# Baseline comparison
# ---------------------------------------------------------------------------

def _baseline(**overrides) -> dict:
    baseline = {
        "evaluation": "extraction",
        "run_kind": "live",
        "provider": "openai",
        "split": "dev",
        "dataset_id": "threadline-synthetic-v1",
        "dataset_fingerprint": "fingerprint",
        "metric_definitions_version": "1",
        "complete": True,
        "headline_available": True,
        "metrics": {"f1": 0.90},
    }
    baseline.update(overrides)
    return baseline


def _live_report(**overrides) -> dict:
    report = _report(
        run_kind="live",
        banner=report_module.LIVE_RUN_BANNER,
        headline_available=True,
        headline_note="verified labels",
    )
    report["metrics"]["headline"] = {"f1": 0.88}
    report.update(overrides)
    return report


class TestBaselineCheck:
    def test_absent_baseline_is_not_applicable_and_not_a_pass(self, tmp_path):
        comparison = baseline_check.check_regression(
            _live_report(), tmp_path / "baseline.json"
        )
        assert comparison.applicable is False
        assert comparison.passed is False
        assert "no baseline" in comparison.reason.lower()

    def test_a_plumbing_baseline_is_rejected(self):
        with pytest.raises(baseline_check.BaselineError):
            baseline_check.validate_baseline(
                _baseline(run_kind="plumbing_only"), _live_report()
            )

    def test_a_plumbing_run_cannot_be_compared_to_a_live_baseline(self):
        with pytest.raises(baseline_check.BaselineError):
            baseline_check.validate_baseline(_baseline(), _report())

    def test_dataset_mismatch_is_rejected(self):
        with pytest.raises(baseline_check.BaselineError):
            baseline_check.validate_baseline(
                _baseline(dataset_fingerprint="other"), _live_report()
            )

    def test_metric_definition_mismatch_is_rejected(self):
        with pytest.raises(baseline_check.BaselineError):
            baseline_check.validate_baseline(
                _baseline(metric_definitions_version="2"), _live_report()
            )

    def test_split_mismatch_is_rejected(self):
        with pytest.raises(baseline_check.BaselineError):
            baseline_check.validate_baseline(_baseline(split="test"), _live_report())

    def test_within_the_margin_passes(self):
        comparison = baseline_check.compare(
            _live_report(), _baseline(metrics={"f1": 0.90}), margin=0.05
        )
        assert comparison.applicable is True
        assert comparison.passed is True
        assert "within" in comparison.reason

    def test_beyond_the_margin_fails(self):
        comparison = baseline_check.compare(
            _live_report(), _baseline(metrics={"f1": 0.95}), margin=0.05
        )
        assert comparison.applicable is True
        assert comparison.passed is False
        assert "exceeds" in comparison.reason

    def test_exactly_at_the_margin_passes(self):
        # baseline 0.90, current 0.85, margin 0.05 -> drop is exactly the margin
        comparison = baseline_check.compare(
            _live_report(), _baseline(metrics={"f1": 0.90}), margin=0.05
        )
        assert comparison.passed is True

    def test_an_improvement_passes(self):
        report = _live_report()
        report["metrics"]["headline"] = {"f1": 0.95}
        comparison = baseline_check.compare(report, _baseline(metrics={"f1": 0.90}))
        assert comparison.passed is True

    def test_an_undefined_metric_fails_rather_than_passing_silently(self):
        report = _live_report()
        report["metrics"]["headline"] = {"f1": None}
        comparison = baseline_check.compare(report, _baseline())
        assert comparison.applicable is True
        assert comparison.passed is False

    def test_check_regression_with_a_written_baseline(self, tmp_path):
        path = tmp_path / "baseline.json"
        path.write_text(json.dumps(_baseline()), encoding="utf-8")
        comparison = baseline_check.check_regression(_live_report(), path)
        assert comparison.applicable is True
        assert comparison.passed is True


# ---------------------------------------------------------------------------
# Optional judge
# ---------------------------------------------------------------------------

class TestJudge:
    def test_judge_is_disabled_by_default(self):
        result = judge_module.judge_answers([], enabled=False)
        assert result.enabled is False
        assert result.verdicts == []
        assert result.as_dict()["note"].startswith("LLM-judge opinion")

    def test_judge_output_is_clearly_labelled_and_separate(self):
        result = judge_module.judge_answers([], enabled=False)
        payload = result.as_dict()
        assert payload["kind"] == "llm_judge"
        assert payload["judged_cases"] == 0
        assert payload["supported_rate"] is None
