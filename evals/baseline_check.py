"""Baseline regression checking.

A baseline is a *validated live* evaluation result.  The harness never
creates one: ``evals/baseline.json`` is written by the maintainer from an
archived genuine run, once the gold labels have been reviewed.

Honest behaviour
----------------
- No baseline file at all -> the comparison is **not applicable**.  The run
  is reported as such; absence is never treated as success.
- A baseline that is not a live run, or that belongs to a different dataset
  or metric definition -> the baseline is **rejected**, and the comparison is
  not applicable.
- A valid baseline -> the configured metrics are compared and the gate
  passes only when no metric drops by more than the margin.

The checker is deliberately independent of the runners: it takes a report
dictionary and a baseline document, and returns a verdict.  It performs no
I/O beyond reading the baseline file.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

#: Default permitted drop before the gate fails.
DEFAULT_MARGIN = 0.05

#: The metric each evaluation kind is gated on.
GATED_METRICS = {
    "extraction": ("f1",),
    "qa": ("answerable_success_rate",),
}


class BaselineError(Exception):
    """Raised when a baseline document is not usable."""


@dataclass
class MetricComparison:
    """The comparison of one gated metric."""

    name: str
    baseline_value: Optional[float]
    current_value: Optional[float]
    margin: float
    passed: bool
    note: str = ""


@dataclass
class BaselineComparison:
    """The verdict of a regression check."""

    applicable: bool
    passed: bool
    reason: str
    comparisons: list[MetricComparison] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "applicable": self.applicable,
            "passed": self.passed,
            "reason": self.reason,
            "comparisons": [
                {
                    "name": comparison.name,
                    "baseline": comparison.baseline_value,
                    "current": comparison.current_value,
                    "margin": comparison.margin,
                    "passed": comparison.passed,
                    "note": comparison.note,
                }
                for comparison in self.comparisons
            ],
        }


def load_baseline(path: Path) -> Optional[dict]:
    """Load a baseline document, or ``None`` when the file does not exist."""
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BaselineError(f"baseline file is not readable JSON: {exc}") from exc


def validate_baseline(baseline: dict, report: dict) -> None:
    """Check a baseline is usable for comparing against ``report``.

    Raises ``BaselineError`` with a specific reason when it is not.
    """
    if not isinstance(baseline, dict):
        raise BaselineError("baseline is not an object")
    for key in (
        "evaluation",
        "run_kind",
        "provider",
        "dataset_id",
        "dataset_fingerprint",
        "metric_definitions_version",
        "metrics",
    ):
        if key not in baseline:
            raise BaselineError(f"baseline is missing {key!r}")

    if baseline["run_kind"] != "live":
        raise BaselineError(
            "baseline must come from a live (real provider) run, not a "
            f"{baseline['run_kind']!r} run"
        )
    if not baseline.get("complete", False) or not baseline.get("headline_available", False):
        raise BaselineError(
            "baseline must be a complete run with headline metrics available"
        )
    if report.get("run_kind") != "live":
        raise BaselineError(
            "a plumbing-only run cannot be compared against a live baseline"
        )
    if baseline["evaluation"] != report.get("evaluation"):
        raise BaselineError(
            f"baseline evaluates {baseline['evaluation']!r}, not "
            f"{report.get('evaluation')!r}"
        )
    if baseline["dataset_id"] != report.get("dataset_id"):
        raise BaselineError("baseline belongs to a different dataset")
    if baseline["dataset_fingerprint"] != report.get("dataset_fingerprint"):
        raise BaselineError(
            "baseline was produced from a different version of the dataset"
        )
    if (
        baseline["metric_definitions_version"]
        != report.get("metric_definitions_version")
    ):
        raise BaselineError(
            "baseline uses different metric definitions than this run"
        )
    if baseline.get("split") != report.get("split"):
        raise BaselineError(
            f"baseline is for split {baseline.get('split')!r}, not "
            f"{report.get('split')!r}"
        )


def compare(
    report: dict,
    baseline: dict,
    *,
    margin: float = DEFAULT_MARGIN,
) -> BaselineComparison:
    """Compare a run against a baseline and return the verdict."""
    metric_names = GATED_METRICS.get(report.get("evaluation", ""), ())
    if not metric_names:
        return BaselineComparison(
            applicable=False,
            passed=False,
            reason=f"no gated metric is defined for {report.get('evaluation')!r}",
        )

    comparisons: list[MetricComparison] = []
    # The gated metrics live in the report's headline block: the numbers
    # computed from human-verified gold only.
    headline = report.get("metrics", {}).get("headline") or {}
    baseline_headline = baseline.get("metrics", {}).get("headline")
    if baseline_headline is None:
        # A baseline written before the headline/diagnostic split kept the
        # gated metric at the top level of its metrics object.
        baseline_headline = baseline.get("metrics", {})
    for name in metric_names:
        baseline_value = baseline_headline.get(name)
        current_value = headline.get(name)
        if baseline_value is None or current_value is None:
            comparisons.append(
                MetricComparison(
                    name=name,
                    baseline_value=baseline_value,
                    current_value=current_value,
                    margin=margin,
                    passed=False,
                    note="metric is undefined in the baseline or in this run",
                )
            )
            continue
        delta = baseline_value - current_value
        passed = delta <= margin
        comparisons.append(
            MetricComparison(
                name=name,
                baseline_value=baseline_value,
                current_value=current_value,
                margin=margin,
                passed=passed,
                note=(
                    f"drop of {delta:.4f} is within the {margin:.4f} margin"
                    if passed
                    else f"drop of {delta:.4f} exceeds the {margin:.4f} margin"
                ),
            )
        )

    failed = [comparison for comparison in comparisons if not comparison.passed]
    if failed:
        reason = "; ".join(
            f"{comparison.name} {comparison.note}" for comparison in failed
        )
        return BaselineComparison(
            applicable=True, passed=False, reason=reason, comparisons=comparisons
        )
    return BaselineComparison(
        applicable=True,
        passed=True,
        reason="; ".join(
            f"{comparison.name} {comparison.note}" for comparison in comparisons
        ),
        comparisons=comparisons,
    )


def check_regression(
    report: dict,
    baseline_path: Path,
    *,
    margin: float = DEFAULT_MARGIN,
) -> BaselineComparison:
    """Run the regression gate for a report.

    A missing baseline is reported as *not applicable* — never as a pass and
    never fabricated.
    """
    try:
        baseline = load_baseline(baseline_path)
    except BaselineError as exc:
        return BaselineComparison(
            applicable=False, passed=False, reason=f"baseline unreadable: {exc}"
        )
    if baseline is None:
        return BaselineComparison(
            applicable=False,
            passed=False,
            reason=(
                f"no baseline at {baseline_path}; the numerical regression "
                "comparison was skipped. Absence of a baseline is not proof "
                "of success."
            ),
        )
    try:
        validate_baseline(baseline, report)
    except BaselineError as exc:
        return BaselineComparison(
            applicable=False, passed=False, reason=f"baseline rejected: {exc}"
        )
    return compare(report, baseline, margin=margin)
