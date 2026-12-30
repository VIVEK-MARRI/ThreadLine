"""Extraction evaluation entry point.

Usage
-----
    python -m evals.run_extraction --provider fake --split dev
    python -m evals.run_extraction --provider fake --split test
    python -m evals.run_extraction --provider openai --split test

What is measured
----------------
The **raw provider output**, before the Stage 37 rejection filter.  The
product's own filter would hide the model's ungrounded excerpts and bias the
hallucination rate, so the harness inspects what the provider actually
returned and classifies every excerpt itself, using the production grounding
implementation.

A run against the fake provider is plumbing-only.  A run against the real
provider is a genuine model-quality measurement, and only a genuine run may
become a baseline.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from evals import dataset as dataset_module
from evals import metrics as metrics_module
from evals import report as report_module
from evals.dataset import (
    DatasetIntegrityError,
    TranscriptCase,
    load_manifest,
    load_split,
    review_summary,
    verified_cases,
)

#: The dataset directory, relative to this package.
DATA_DIR = Path(__file__).resolve().parent / "data"

#: Where reports are written.
REPORTS_DIR = Path(__file__).resolve().parent / "reports"

#: The fuzzy threshold used when locating a raw excerpt, matching the
#: product's default so the harness measures the real behaviour.
DEFAULT_FUZZY_THRESHOLD = 0.85


def _build_provider(provider_name: str):
    """Instantiate the requested provider through the real interface."""
    if provider_name == "fake":
        from evals.reference_extraction import ReferenceExtractionProvider

        return ReferenceExtractionProvider()
    if provider_name == "openai":
        from app.core.config import settings
        from app.extraction.openai_provider import OpenAIExtractionProvider

        if not settings.openai_api_key:
            raise SystemExit(
                "OPENAI provider requested but OPENAI_API_KEY is not configured. "
                "Export a key, or use --provider fake for a plumbing-only run."
            )
        return OpenAIExtractionProvider()
    raise SystemExit(f"unknown provider: {provider_name}")


def _model_identifier(provider_name: str) -> str:
    """The model identifier actually used for this run."""
    if provider_name == "openai":
        from app.core.config import settings

        return settings.openai_model
    return "fake-reference-extractor"


def _prompt_metadata(provider_name: str) -> tuple[Optional[str], Optional[str]]:
    """Return (prompt_version, prompt_hash) for the provider in use."""
    if provider_name == "openai":
        from app.extraction.prompts import (
            EXTRACTION_PROMPT_VERSION,
            EXTRACTION_SYSTEM_PROMPT,
        )

        return (
            EXTRACTION_PROMPT_VERSION,
            report_module.prompt_fingerprint(EXTRACTION_SYSTEM_PROMPT),
        )
    return None, report_module.prompt_fingerprint(
        "evals.reference_extraction.ReferenceExtractionProvider"
    )


def _raw_items(result) -> list[metrics_module.PredictedItem]:
    """Flatten a raw ExtractionResult into predicted items.

    The raw provider output is used exactly as returned: no Stage 37
    rejection filter is applied here.
    """
    items: list[metrics_module.PredictedItem] = []
    for fact_type, source in (
        ("issue", result.issues),
        ("task", result.tasks),
        ("decision", result.decisions),
        ("risk", result.risks),
    ):
        for item in source:
            items.append(
                metrics_module.PredictedItem(
                    fact_type=fact_type,
                    description=item.description,
                    evidence_excerpt=item.evidence.source_text,
                    owner=getattr(item, "owner", None),
                    deadline=getattr(item, "deadline", None),
                    severity=getattr(item, "severity", None),
                )
            )
    return items


def _locate(
    transcript: str, excerpt: str, threshold: float
) -> tuple[str, Optional[int], Optional[int]]:
    """Classify one raw excerpt and return its located span, if any."""
    from app.extraction.grounding import locate_excerpt

    match = locate_excerpt(transcript, excerpt, threshold=threshold)
    if match is None:
        return metrics_module.GROUNDING_NOT_FOUND, None, None
    return match.match_type, match.start, match.end


@dataclass
class CaseResult:
    """Everything measured for one transcript."""

    row: dict
    tally: metrics_module.GroundingTally
    per_type: dict[str, metrics_module.MetricCounts] = field(default_factory=dict)


def evaluate_case(
    case: TranscriptCase,
    provider,
    threshold: float,
) -> CaseResult:
    """Evaluate one transcript."""
    result = provider.extract(case.text, case.transcript_id)
    raw_items = _raw_items(result)

    tally = metrics_module.GroundingTally()
    predictions: list[metrics_module.PredictedItem] = []
    for item in raw_items:
        classification, start, end = _locate(case.text, item.evidence_excerpt, threshold)
        tally.add(classification)
        predictions.append(
            metrics_module.PredictedItem(
                fact_type=item.fact_type,
                description=item.description,
                evidence_excerpt=item.evidence_excerpt,
                owner=item.owner,
                deadline=item.deadline,
                severity=item.severity,
                evidence_start=start,
                evidence_end=end,
            )
        )

    match = metrics_module.match_items(case.gold_items, predictions)
    counts = metrics_module.counts_from_match(case.gold_items, predictions, match)

    per_type_counts = metrics_module.per_type_counts(
        case.gold_items, predictions, match
    )

    owner_accuracy = metrics_module.field_accuracy(
        case.gold_items, predictions, match, "owner"
    )
    deadline_accuracy = metrics_module.field_accuracy(
        case.gold_items, predictions, match, "deadline"
    )
    severity_accuracy = metrics_module.field_accuracy(
        case.gold_items, predictions, match, "severity"
    )
    null_owner = metrics_module.null_handling_accuracy(
        case.gold_items, predictions, match, "owner"
    )
    null_deadline = metrics_module.null_handling_accuracy(
        case.gold_items, predictions, match, "deadline"
    )
    null_severity = metrics_module.null_handling_accuracy(
        case.gold_items, predictions, match, "severity"
    )

    row = {
        "transcript_id": case.transcript_id,
        "review_status": case.review_status,
        "gold": counts.gold,
        "predictions": counts.predictions,
        "matched": counts.matched,
        "unmatched_gold": counts.unmatched_gold,
        "unmatched_predictions": counts.unmatched_predictions,
        "precision": counts.precision,
        "recall": counts.recall,
        "f1": counts.f1,
        "owner_accuracy": owner_accuracy[0],
        "owner_accuracy_correct": owner_accuracy[1],
        "owner_accuracy_considered": owner_accuracy[2],
        "deadline_accuracy": deadline_accuracy[0],
        "deadline_accuracy_correct": deadline_accuracy[1],
        "deadline_accuracy_considered": deadline_accuracy[2],
        "severity_accuracy": severity_accuracy[0],
        "severity_accuracy_correct": severity_accuracy[1],
        "severity_accuracy_considered": severity_accuracy[2],
        "null_handling_owner": null_owner[0],
        "null_handling_owner_correct": null_owner[1],
        "null_handling_owner_considered": null_owner[2],
        "null_handling_deadline": null_deadline[0],
        "null_handling_deadline_correct": null_deadline[1],
        "null_handling_deadline_considered": null_deadline[2],
        "null_handling_severity": null_severity[0],
        "null_handling_severity_correct": null_severity[1],
        "null_handling_severity_considered": null_severity[2],
        "grounding_exact": tally.exact,
        "grounding_normalized": tally.normalized,
        "grounding_fuzzy": tally.fuzzy,
        "grounding_not_found": tally.not_found,
    }
    return CaseResult(row=row, tally=tally, per_type=per_type_counts)


def _pool_counts(rows: list[dict], key: str) -> tuple[Optional[float], int, int]:
    """Pool raw (correct, considered) item counts into a dataset-level ratio."""
    correct = sum(int(row.get(f"{key}_correct") or 0) for row in rows)
    considered = sum(int(row.get(f"{key}_considered") or 0) for row in rows)
    if considered == 0:
        return None, 0, 0
    return correct / considered, correct, considered


def _pool_accuracy(
    rows: list[dict], key: str
) -> tuple[Optional[float], int, int]:
    """Pool field accuracy across all matched items (not case-perfect rate)."""
    return _pool_counts(rows, key)


def _pool_null_handling(rows: list[dict], key: str) -> Optional[float]:
    """Pool null-handling accuracy across all considered null items."""
    return _pool_counts(rows, key)[0]


def run(
    split: str,
    provider_name: str,
    data_dir: Path = DATA_DIR,
    reports_dir: Path = REPORTS_DIR,
    threshold: float = DEFAULT_FUZZY_THRESHOLD,
) -> dict:
    """Run the extraction evaluation and write its reports."""
    provider = _build_provider(provider_name)
    prompt_version, prompt_hash = _prompt_metadata(provider_name)

    manifest = load_manifest(data_dir)
    cases = load_split(data_dir, split)
    verified = verified_cases(cases)
    verified_ids = {case.transcript_id for case in verified}

    results: list[CaseResult] = []
    failures: list[dict] = []
    for case in cases:
        try:
            results.append(evaluate_case(case, provider, threshold))
        except Exception as exc:  # a sample failure must not stop the run
            failures.append(
                {"id": case.transcript_id, "reason": f"{type(exc).__name__}: {exc}"}
            )

    rows = [result.row for result in results]
    verified_rows = [
        result.row for result in results if result.row["transcript_id"] in verified_ids
    ]

    tally = metrics_module.GroundingTally()
    type_counts: dict[str, list[metrics_module.MetricCounts]] = {
        fact_type: [] for fact_type in metrics_module.FACT_TYPES
    }
    verified_type_counts: dict[str, list[metrics_module.MetricCounts]] = {
        fact_type: [] for fact_type in metrics_module.FACT_TYPES
    }
    for result in results:
        tally.exact += result.tally.exact
        tally.normalized += result.tally.normalized
        tally.fuzzy += result.tally.fuzzy
        tally.not_found += result.tally.not_found
        is_verified = result.row["transcript_id"] in verified_ids
        for fact_type, counts in result.per_type.items():
            type_counts[fact_type].append(counts)
            if is_verified:
                verified_type_counts[fact_type].append(counts)

    counts = metrics_module.aggregate_counts(
        metrics_module.MetricCounts(
            gold=row["gold"],
            predictions=row["predictions"],
            matched=row["matched"],
            unmatched_gold=row["unmatched_gold"],
            unmatched_predictions=row["unmatched_predictions"],
        )
        for row in verified_rows
    )

    per_type: dict[str, dict] = {}
    for fact_type in metrics_module.FACT_TYPES:
        pooled = metrics_module.aggregate_counts(verified_type_counts[fact_type])
        per_type[fact_type] = {
            "gold": pooled.gold,
            "predictions": pooled.predictions,
            "matched": pooled.matched,
            "precision": pooled.precision,
            "recall": pooled.recall,
            "f1": pooled.f1,
        }

    owner_accuracy = _pool_accuracy(verified_rows, "owner_accuracy")
    deadline_accuracy = _pool_accuracy(verified_rows, "deadline_accuracy")
    severity_accuracy = _pool_accuracy(verified_rows, "severity_accuracy")

    headline_available = bool(verified_rows) and not failures
    if headline_available:
        headline_note = (
            f"Computed from {len(verified_rows)} transcript(s) whose gold "
            "annotations are human-verified."
        )
    elif failures:
        headline_note = (
            f"{len(failures)} transcript(s) failed to evaluate, so the headline "
            "denominator does not cover the split; no headline quality metric "
            "is reported. Partial numbers live in the diagnostics block."
        )
    else:
        headline_note = (
            "No gold annotations in this split are human-verified yet, so no "
            "headline quality metric is reported. The diagnostics block below "
            "describes how the harness behaved against the draft labels it "
            "loaded; it is not a quality metric."
        )

    # The headline block contains only verified-gold numbers.  The
    # diagnostics block contains the same computations over every label that
    # was loaded, so the two can never be confused for one another.
    headline_block: dict = {}
    if headline_available:
        headline_block = {
            "gold_items": counts.gold,
            "predictions": counts.predictions,
            "matched": counts.matched,
            "unmatched_gold": counts.unmatched_gold,
            "unmatched_predictions": counts.unmatched_predictions,
            "precision": counts.precision,
            "recall": counts.recall,
            "f1": counts.f1,
            "per_type": per_type,
            "owner_accuracy": owner_accuracy[0],
            "deadline_accuracy": deadline_accuracy[0],
            "severity_accuracy": severity_accuracy[0],
            "null_handling_owner": _pool_null_handling(
                verified_rows, "null_handling_owner"
            ),
            "null_handling_deadline": _pool_null_handling(
                verified_rows, "null_handling_deadline"
            ),
            "null_handling_severity": _pool_null_handling(
                verified_rows, "null_handling_severity"
            ),
        }

    diagnostic_counts = metrics_module.aggregate_counts(
        metrics_module.MetricCounts(
            gold=row["gold"],
            predictions=row["predictions"],
            matched=row["matched"],
            unmatched_gold=row["unmatched_gold"],
            unmatched_predictions=row["unmatched_predictions"],
        )
        for row in rows
    )
    diagnostic_per_type: dict[str, dict] = {}
    for fact_type in metrics_module.FACT_TYPES:
        pooled = metrics_module.aggregate_counts(type_counts[fact_type])
        diagnostic_per_type[fact_type] = {
            "gold": pooled.gold,
            "predictions": pooled.predictions,
            "matched": pooled.matched,
            "precision": pooled.precision,
            "recall": pooled.recall,
            "f1": pooled.f1,
        }
    diagnostics_block = {
        "label": "DRAFT-LABEL DIAGNOSTIC — NOT A QUALITY METRIC",
        "gold_items": diagnostic_counts.gold,
        "predictions": diagnostic_counts.predictions,
        "matched": diagnostic_counts.matched,
        "unmatched_gold": diagnostic_counts.unmatched_gold,
        "unmatched_predictions": diagnostic_counts.unmatched_predictions,
        "precision": diagnostic_counts.precision,
        "recall": diagnostic_counts.recall,
        "f1": diagnostic_counts.f1,
        "per_type": diagnostic_per_type,
        "owner_accuracy": _pool_accuracy(rows, "owner_accuracy")[0],
        "deadline_accuracy": _pool_accuracy(rows, "deadline_accuracy")[0],
        "severity_accuracy": _pool_accuracy(rows, "severity_accuracy")[0],
        "null_handling_owner": _pool_null_handling(rows, "null_handling_owner"),
        "null_handling_deadline": _pool_null_handling(rows, "null_handling_deadline"),
        "null_handling_severity": _pool_null_handling(rows, "null_handling_severity"),
    }

    # Grounding is measured over every raw excerpt, so it does not depend on
    # the gold labels being verified.  It lives in the diagnostics block and
    # is labelled as such.
    diagnostics_block["grounding"] = tally.as_dict()
    diagnostics_block["strict_mode_rejections"] = tally.not_found

    metrics = {
        "headline": headline_block,
        "diagnostics": diagnostics_block,
    }

    git_state = report_module.read_git_state(Path(__file__).resolve().parent.parent)
    complete = not failures
    incomplete_reason = ""
    if not complete:
        incomplete_reason = (
            f"{len(failures)} transcript(s) failed to evaluate; the reported "
            "numbers cover only the samples that completed."
        )
    metadata = report_module.RunMetadata(
        evaluation="extraction",
        run_kind="plumbing_only" if provider_name == "fake" else "live",
        provider=provider_name,
        model=_model_identifier(provider_name),
        prompt_version=prompt_version,
        prompt_hash=prompt_hash,
        git=git_state,
        split=split,
        dataset_id=manifest.dataset_id,
        dataset_fingerprint=dataset_module.dataset_fingerprint(manifest),
        metric_definitions_version=manifest.metric_definitions_version,
        gold_review_status=review_summary(cases),
        sample_count=len(cases),
        evaluated_count=len(rows),
        failed=failures,
        headline_available=headline_available,
        headline_note=headline_note,
        complete=complete,
        incomplete_reason=incomplete_reason,
    )
    report = report_module.build_report(metadata, metrics, rows)
    report_module.validate_report(report)
    json_path, markdown_path = report_module.write_reports(report, reports_dir)
    report["report_paths"] = {
        "json": str(json_path),
        "markdown": str(markdown_path),
    }
    return report


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m evals.run_extraction",
        description="Evaluate ThreadLine extraction quality against a synthetic gold set.",
    )
    parser.add_argument(
        "--provider",
        default="fake",
        choices=("fake", "openai"),
        help="Which provider to evaluate. 'fake' is a plumbing-only run.",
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
    parser.add_argument(
        "--threshold",
        type=float,
        default=DEFAULT_FUZZY_THRESHOLD,
        help="Fuzzy grounding threshold used to locate raw excerpts.",
    )
    args = parser.parse_args(argv)

    try:
        report = run(
            split=args.split,
            provider_name=args.provider,
            data_dir=Path(args.data_dir),
            reports_dir=Path(args.reports_dir),
            threshold=args.threshold,
        )
    except DatasetIntegrityError as exc:
        print(f"dataset integrity error: {exc}", file=sys.stderr)
        return 2

    print(report["banner"])
    print(
        f"split={report['split']} provider={report['provider']} "
        f"samples={report['sample_count']} evaluated={report['evaluated_count']}"
    )
    print(
        "headline quality metrics: "
        + ("available" if report["headline_available"] else "UNAVAILABLE")
    )
    if report["headline_available"]:
        headline = report["metrics"]["headline"]
        print(
            "  precision={precision} recall={recall} f1={f1}".format(
                precision=headline["precision"],
                recall=headline["recall"],
                f1=headline["f1"],
            )
        )
    diagnostics = report["metrics"]["diagnostics"]
    grounding = diagnostics["grounding"]
    print(
        f"  diagnostics (draft labels, not a quality metric): "
        f"precision={diagnostics['precision']} recall={diagnostics['recall']} "
        f"f1={diagnostics['f1']}"
    )
    print(
        f"  grounding: exact={grounding['exact']} normalized={grounding['normalized']} "
        f"fuzzy={grounding['fuzzy']} not_found={grounding['not_found']} "
        f"total={grounding['total']}"
    )
    if not report["complete"]:
        print(f"  INCOMPLETE: {report['incomplete_reason']}")
    print(f"  report: {report['report_paths']['json']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
