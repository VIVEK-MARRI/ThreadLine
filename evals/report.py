"""Evaluation report construction, validation and rendering.

A report must be reproducible: someone reading it later has to be able to
tell exactly what was run, against which data, with which provider and
prompt, and whether the numbers mean anything at all.

Every piece of metadata is read from the real runtime — the git commit, the
dirty state of the working tree, the configured model, the prompt that was
actually used, the dataset fingerprint and the review status of the gold
labels.  Nothing is hard-coded to an expected value.

Label honesty
-------------
A run against the fake provider is **plumbing only**.  It proves the harness
executes end to end; it says nothing about model quality.  Such reports are
labelled prominently, in both the JSON and the Markdown, and they are never
eligible to become a baseline.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

#: Bumped when the report structure changes incompatibly.
REPORT_VERSION = 1

#: The banner every plumbing-only report must carry.
PLUMBING_ONLY_BANNER = "PLUMBING ONLY — NOT A MODEL-QUALITY RESULT"

#: The banner a genuine live run carries.
LIVE_RUN_BANNER = "LIVE RUN — real provider output"

REQUIRED_REPORT_KEYS = (
    "banner",
    "report_version",
    "evaluation",
    "run_kind",
    "provider",
    "model",
    "prompt_version",
    "prompt_hash",
    "git_commit",
    "git_dirty",
    "split",
    "dataset_id",
    "dataset_fingerprint",
    "metric_definitions_version",
    "gold_review_status",
    "sample_count",
    "evaluated_count",
    "timestamp_utc",
    "headline_available",
    "headline_note",
    "complete",
    "incomplete_reason",
    "metrics",
    "per_sample",
    "skipped",
    "failed",
)

#: The label used wherever draft-label numbers are shown.  These numbers
#: describe the harness against unverified labels; they are not quality
#: metrics and must never be read as such.
DIAGNOSTIC_LABEL = "DRAFT-LABEL DIAGNOSTIC — NOT A QUALITY METRIC"


class ReportValidationError(Exception):
    """Raised when a report does not satisfy the report schema."""


def _git(args: list[str], cwd: Path) -> str:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    if result.returncode != 0:
        return ""
    return result.stdout.strip()


@dataclass
class GitState:
    """The git facts a report must record."""

    commit: str
    dirty: bool
    branch: str


def read_git_state(cwd: Path) -> GitState:
    """Read the commit, branch and dirty state from the real repository."""
    commit = _git(["rev-parse", "HEAD"], cwd) or "unknown"
    branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], cwd) or "unknown"
    status = _git(["status", "--porcelain"], cwd)
    return GitState(commit=commit, dirty=bool(status), branch=branch)


def prompt_fingerprint(text: Optional[str]) -> Optional[str]:
    """Return a short, stable hash of a prompt body."""
    if not text:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


@dataclass
class RunMetadata:
    """Reproducibility metadata gathered from the real runtime."""

    evaluation: str
    run_kind: str
    provider: str
    model: str
    prompt_version: Optional[str]
    prompt_hash: Optional[str]
    git: GitState
    split: str
    dataset_id: str
    dataset_fingerprint: str
    metric_definitions_version: str
    gold_review_status: dict[str, int]
    sample_count: int
    evaluated_count: int
    skipped: list[dict] = field(default_factory=list)
    failed: list[dict] = field(default_factory=list)
    headline_available: bool = True
    headline_note: str = ""
    complete: bool = True
    incomplete_reason: str = ""

    @property
    def banner(self) -> str:
        return PLUMBING_ONLY_BANNER if self.run_kind == "plumbing_only" else LIVE_RUN_BANNER


def build_report(
    metadata: RunMetadata,
    metrics: dict,
    per_sample: list[dict],
) -> dict:
    """Assemble the report dictionary."""
    return {
        "report_version": REPORT_VERSION,
        "evaluation": metadata.evaluation,
        "run_kind": metadata.run_kind,
        "banner": metadata.banner,
        "provider": metadata.provider,
        "model": metadata.model,
        "prompt_version": metadata.prompt_version,
        "prompt_hash": metadata.prompt_hash,
        "git_commit": metadata.git.commit,
        "git_branch": metadata.git.branch,
        "git_dirty": metadata.git.dirty,
        "split": metadata.split,
        "dataset_id": metadata.dataset_id,
        "dataset_fingerprint": metadata.dataset_fingerprint,
        "metric_definitions_version": metadata.metric_definitions_version,
        "gold_review_status": metadata.gold_review_status,
        "sample_count": metadata.sample_count,
        "evaluated_count": metadata.evaluated_count,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "headline_available": metadata.headline_available,
        "headline_note": metadata.headline_note,
        "complete": metadata.complete,
        "incomplete_reason": metadata.incomplete_reason,
        "metrics": metrics,
        "per_sample": per_sample,
        "skipped": metadata.skipped,
        "failed": metadata.failed,
    }


def validate_report(report: dict) -> None:
    """Check a report satisfies the schema. Raises on the first problem."""
    for key in REQUIRED_REPORT_KEYS:
        if key not in report:
            raise ReportValidationError(f"report is missing key {key!r}")
    if report["report_version"] != REPORT_VERSION:
        raise ReportValidationError(
            f"unsupported report version {report['report_version']!r}"
        )
    if report["run_kind"] not in ("plumbing_only", "live"):
        raise ReportValidationError(f"unknown run kind {report['run_kind']!r}")
    if report["run_kind"] == "plumbing_only":
        if report["banner"] != PLUMBING_ONLY_BANNER:
            raise ReportValidationError(
                "a plumbing-only report must carry the plumbing-only banner"
            )
    if report["sample_count"] < 0 or report["evaluated_count"] < 0:
        raise ReportValidationError("sample counts must not be negative")
    if report["evaluated_count"] > report["sample_count"]:
        raise ReportValidationError("evaluated count exceeds sample count")
    accounted = (
        report["evaluated_count"]
        + len(report["failed"])
        + len(report["skipped"])
    )
    if accounted > report["sample_count"]:
        raise ReportValidationError(
            "evaluated + failed + skipped exceeds the sample count"
        )
    if report["failed"] and report["complete"]:
        raise ReportValidationError(
            "a run with failed samples must not be marked complete"
        )
    if report["failed"] and report["headline_available"]:
        raise ReportValidationError(
            "a run with failed samples must not publish headline metrics"
        )
    if not report["complete"] and not report["incomplete_reason"]:
        raise ReportValidationError(
            "an incomplete run must explain why it is incomplete"
        )
    if report["complete"] and report["incomplete_reason"]:
        raise ReportValidationError(
            "a complete run must not carry an incomplete reason"
        )
    if not isinstance(report["metrics"], dict):
        raise ReportValidationError("metrics must be an object")
    headline = report["metrics"].get("headline")
    diagnostics = report["metrics"].get("diagnostics")
    if headline is None or diagnostics is None:
        raise ReportValidationError(
            "metrics must separate 'headline' (verified) from 'diagnostics'"
        )
    if report["headline_available"] and not headline:
        raise ReportValidationError(
            "headline metrics are marked available but are empty"
        )
    if not report["headline_available"] and headline:
        raise ReportValidationError(
            "headline metrics are present but marked unavailable"
        )
    if not isinstance(report["per_sample"], list):
        raise ReportValidationError("per_sample must be a list")
    if report["headline_available"] and not report["headline_note"]:
        raise ReportValidationError(
            "a report with headline metrics must explain them"
        )


def _format_rate(value) -> str:
    if value is None:
        return "n/a"
    return f"{value:.3f}"


def _render_metric_table(lines: list[str], title: str, block: dict, note: str) -> None:
    """Render one metric block under its own heading."""
    lines.append(f"### {title}")
    lines.append("")
    if note:
        lines.append(note)
        lines.append("")
    if not block:
        lines.append("Not available.")
        lines.append("")
        return
    lines.append("| Metric | Value |")
    lines.append("|---|---|")
    for key in sorted(block):
        value = block[key]
        if isinstance(value, float):
            lines.append(f"| {key} | {_format_rate(value)} |")
        elif isinstance(value, dict):
            lines.append(
                f"| {key} | "
                + ", ".join(
                    f"{k}={_format_rate(v) if isinstance(v, float) else v}"
                    for k, v in sorted(value.items())
                )
                + " |"
            )
        else:
            lines.append(f"| {key} | {value} |")
    lines.append("")


def render_markdown(report: dict) -> str:
    """Render the human-readable summary of a report."""
    validate_report(report)
    lines: list[str] = []
    lines.append(f"# ThreadLine evaluation — {report['evaluation']} ({report['split']})")
    lines.append("")
    if report["run_kind"] == "plumbing_only":
        lines.append(f"> **{PLUMBING_ONLY_BANNER}**")
        lines.append(">")
        lines.append(
            "> This run exercised the evaluation harness with a deterministic "
            "stand-in provider. The numbers below describe the harness, not "
            "the quality of any model."
        )
    else:
        lines.append(f"> **{LIVE_RUN_BANNER}**")
    lines.append("")
    if not report["complete"]:
        lines.append(f"> **INCOMPLETE RUN** — {report['incomplete_reason']}")
        lines.append("")

    lines.append("## Run metadata")
    lines.append("")
    lines.append("| Field | Value |")
    lines.append("|---|---|")
    lines.append(f"| Evaluation | {report['evaluation']} |")
    lines.append(f"| Split | {report['split']} |")
    lines.append(f"| Run kind | {report['run_kind']} |")
    lines.append(f"| Provider | {report['provider']} |")
    lines.append(f"| Model | {report['model']} |")
    lines.append(f"| Prompt version | {report['prompt_version'] or 'n/a'} |")
    lines.append(f"| Prompt hash | {report['prompt_hash'] or 'n/a'} |")
    lines.append(f"| Git commit | {report['git_commit']} |")
    lines.append(f"| Git branch | {report['git_branch']} |")
    lines.append(f"| Git dirty | {report['git_dirty']} |")
    lines.append(f"| Dataset | {report['dataset_id']} |")
    lines.append(f"| Dataset fingerprint | {report['dataset_fingerprint']} |")
    lines.append(
        f"| Metric definitions | {report['metric_definitions_version']} |"
    )
    lines.append(f"| Timestamp (UTC) | {report['timestamp_utc']} |")
    lines.append(f"| Samples | {report['sample_count']} |")
    lines.append(f"| Evaluated | {report['evaluated_count']} |")
    lines.append(f"| Failed | {len(report['failed'])} |")
    lines.append(f"| Skipped | {len(report['skipped'])} |")
    lines.append(f"| Complete | {report['complete']} |")
    lines.append("")

    lines.append("## Gold review status")
    lines.append("")
    if report["gold_review_status"]:
        lines.append("| Status | Count |")
        lines.append("|---|---|")
        for key in sorted(report["gold_review_status"]):
            lines.append(f"| {key} | {report['gold_review_status'][key]} |")
    else:
        lines.append("No gold annotations were loaded.")
    lines.append("")
    if report["headline_available"]:
        lines.append(
            f"**Headline quality metrics: available.** {report['headline_note']}"
        )
    else:
        lines.append(
            f"**Headline quality metrics: UNAVAILABLE.** {report['headline_note']}"
        )
    lines.append("")

    metrics = report["metrics"]
    _render_metric_table(
        lines,
        "Headline metrics (human-verified gold only)",
        metrics.get("headline") or {},
        report["headline_note"],
    )
    _render_metric_table(
        lines,
        "Diagnostics (all loaded labels, including unverified drafts)",
        metrics.get("diagnostics") or {},
        f"**{DIAGNOSTIC_LABEL}.** These numbers describe how the harness "
        "behaves against the labels it loaded. They are not quality metrics "
        "and must not be quoted as such.",
    )

    if report["skipped"]:
        lines.append("## Skipped samples")
        lines.append("")
        for item in report["skipped"]:
            lines.append(
                f"- `{item.get('id', 'unknown')}` — {item.get('reason', 'no reason given')}"
            )
        lines.append("")

    if report["failed"]:
        lines.append("## Failed samples")
        lines.append("")
        for item in report["failed"]:
            lines.append(
                f"- `{item.get('id', 'unknown')}` — {item.get('reason', 'no reason given')}"
            )
        lines.append("")

    lines.append("## Per-sample results")
    lines.append("")
    if report["per_sample"]:
        headers = sorted({key for row in report["per_sample"] for key in row})
        lines.append("| " + " | ".join(headers) + " |")
        lines.append("|" + "|".join("---" for _ in headers) + "|")
        for row in report["per_sample"]:
            lines.append(
                "| "
                + " | ".join(
                    _format_rate(row.get(header)) if isinstance(row.get(header), float)
                    else str(row.get(header, ""))
                    for header in headers
                )
                + " |"
            )
    else:
        lines.append("No per-sample results were recorded.")
    lines.append("")
    return "\n".join(lines)


def report_filename(report: dict, extension: str) -> str:
    """Build a deterministic, collision-resistant report filename."""
    stamp = report["timestamp_utc"].replace(":", "").replace("-", "")
    stamp = stamp.split(".")[0]
    parts = [
        stamp,
        report["evaluation"],
        report["split"],
        report["provider"],
        report["dataset_fingerprint"],
    ]
    return f"{'-'.join(parts)}.{extension}"


def write_reports(report: dict, out_dir: Path) -> tuple[Path, Path]:
    """Write the JSON and Markdown reports with timestamped names."""
    validate_report(report)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / report_filename(report, "json")
    markdown_path = out_dir / report_filename(report, "md")
    json_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    markdown_path.write_text(render_markdown(report), encoding="utf-8")
    return json_path, markdown_path
