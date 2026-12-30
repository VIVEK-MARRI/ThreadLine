"""Export human fact-review corrections as reusable evaluation data (Stage 51).

Human decisions are valuable evaluation material, but they are **not**
automatically ground truth.  This script therefore produces a *correction
export*: a machine-readable record of what people decided, from which a
maintainer can deliberately build evaluation data.

What it never does
------------------
- It never writes into ``evals/data/gold/`` or ``evals/data/manifest.json``.
- It never marks a label ``verified``.
- It never turns a rejected prediction into a positive gold fact.
- It never fabricates evidence for a record that has none.

What it produces
----------------
``records``
    Every reviewed fact: its stable identity, the original machine
    prediction, the effective (human) values, the review action, the
    reviewer, the timestamp, the reason, and the original evidence excerpt
    with its offsets.  ``label_source`` is always ``"human"``.
``corrections``
    The negative decisions (rejections) on their own, so a rejection is
    represented as an explicit correction rather than a missing item.
``gold_candidates``
    Stage 44-shaped items, produced **only** for confirmed and edited facts
    whose evidence excerpt occurs verbatim in the stored transcript with
    valid offsets — exactly what the Stage 44 loader requires.  These are
    candidates for a maintainer to review, not a promoted gold file.

Usage
-----
    python scripts/export_corrections.py
    python scripts/export_corrections.py --output evals/exports/my-run.json
    python scripts/export_corrections.py --organisation <organisation-id>

The script reads the durable review store, so it needs
``SOURCE_REPOSITORY_BACKEND=database``.  With the in-memory backend the
review records live only inside the running process and cannot be exported;
the script says so and exits rather than pretending.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

REPO = Path(__file__).resolve().parent.parent

#: The Stage 44 gold directory this script must never write into.
PROTECTED_GOLD_DIR = REPO / "evals" / "data" / "gold"
PROTECTED_MANIFEST = REPO / "evals" / "data" / "manifest.json"

#: The default output directory: deliberately outside the gold dataset.
DEFAULT_OUTPUT_DIR = REPO / "evals" / "exports"

EXPORT_VERSION = 1
LABEL_SOURCE = "human"

#: The Stage 44 fact types, and the fields the gold format uses.
FACT_TYPES = ("issue", "task", "decision", "risk")
FACT_VALUE_FIELDS = {
    "issue": ("description",),
    "task": ("description", "owner", "deadline"),
    "decision": ("description",),
    "risk": ("description", "severity"),
}


def _load_store():
    """Open the durable store configured for this deployment."""
    sys.path.insert(0, str(REPO))
    from app.core.config import settings

    if settings.source_repository_backend.lower() != "database":
        raise SystemExit(
            "The review records live in the durable store, which this "
            "deployment does not use (SOURCE_REPOSITORY_BACKEND="
            f"{settings.source_repository_backend!r}).  Start the application "
            "with the database backend to export corrections."
        )
    from app.persistence.source_backend import build_sqlite_source_store

    return build_sqlite_source_store()


def _read_reviews(store, organisation_id: Optional[str]):
    """Read the review states and their meetings from the durable store."""
    connection = store._connection
    if organisation_id is None:
        rows = connection.execute(
            "SELECT * FROM fact_reviews ORDER BY organisation_id, meeting_id, fact_id"
        ).fetchall()
        meetings = {
            (row["organisation_id"], row["meeting_id"]): row
            for row in connection.execute(
                "SELECT organisation_id, meeting_id, payload FROM meetings"
            ).fetchall()
        }
    else:
        rows = connection.execute(
            "SELECT * FROM fact_reviews WHERE organisation_id = ? "
            "ORDER BY meeting_id, fact_id",
            (organisation_id,),
        ).fetchall()
        meetings = {
            (row["organisation_id"], row["meeting_id"]): row
            for row in connection.execute(
                "SELECT organisation_id, meeting_id, payload FROM meetings WHERE organisation_id = ?",
                (organisation_id,),
            ).fetchall()
        }
    return rows, meetings


def _transcript_of(meeting_row) -> Optional[str]:
    if meeting_row is None:
        return None
    try:
        payload = json.loads(meeting_row["payload"])
    except (TypeError, ValueError):
        return None
    transcript = payload.get("transcript")
    return transcript if isinstance(transcript, str) else None


def _values_of(row, column: str) -> dict:
    try:
        return json.loads(row[column]) or {}
    except (TypeError, ValueError):
        return {}


def build_export(store, organisation_id: Optional[str] = None) -> dict:
    """Build the correction export document."""
    rows, meetings = _read_reviews(store, organisation_id)

    records: list[dict] = []
    corrections: list[dict] = []
    gold_candidates: list[dict] = []
    skipped: list[dict] = []
    counts = {"confirmed": 0, "edited": 0, "rejected": 0, "proposed": 0}

    for row in rows:
        fact_id = row["fact_id"]
        status = row["status"]
        counts[status] = counts.get(status, 0) + 1
        original = _values_of(row, "original_values")
        effective = _values_of(row, "effective_values")
        excerpt = row["evidence_excerpt"] or ""
        start = row["evidence_start"]
        end = row["evidence_end"]
        transcript = _transcript_of(
            meetings.get((row["organisation_id"], row["meeting_id"]))
        )

        record = {
            "fact_id": fact_id,
            "meeting_id": row["meeting_id"],
            "organisation_id": row["organisation_id"],
            "fact_type": row["fact_type"],
            "action": status,
            "original": original,
            "effective": effective,
            "values": effective,
            "reviewer_user_id": row["reviewer_user_id"],
            "reviewed_at": row["reviewed_at"],
            "reason": row["reason"],
            "evidence_excerpt": excerpt,
            "evidence_start": start,
            "evidence_end": end,
            "match_type": row["match_type"],
            "match_score": row["match_score"],
            "speaker": row["speaker"],
            "grounded": bool(row["grounded"]),
            "legacy": bool(row["legacy"]),
            "source_revision": row["source_revision"],
            "label_source": LABEL_SOURCE,
        }
        records.append(record)

        if status == "rejected":
            # A rejection is an explicit negative decision, never a positive
            # gold item.
            corrections.append(
                {
                    "fact_id": fact_id,
                    "meeting_id": row["meeting_id"],
                    "fact_type": row["fact_type"],
                    "action": "rejected",
                    "reason": row["reason"],
                    "reviewer_user_id": row["reviewer_user_id"],
                    "reviewed_at": row["reviewed_at"],
                    "label_source": LABEL_SOURCE,
                }
            )
            continue

        if status not in ("confirmed", "edited"):
            # A proposed fact is a machine suggestion, not a human decision.
            continue

        # Only a fact with evidence that really occurs in the transcript can
        # become a Stage 44 candidate.
        if not excerpt or start is None or end is None:
            skipped.append(
                {
                    "fact_id": fact_id,
                    "reason": "no evidence offsets recorded; not a gold candidate",
                }
            )
            continue
        if transcript is None:
            skipped.append(
                {
                    "fact_id": fact_id,
                    "reason": "the source transcript is not available; not a gold candidate",
                }
            )
            continue
        if start < 0 or end > len(transcript) or end <= start:
            skipped.append(
                {
                    "fact_id": fact_id,
                    "reason": "evidence offsets are out of range; not a gold candidate",
                }
            )
            continue
        if transcript[start:end] != excerpt:
            skipped.append(
                {
                    "fact_id": fact_id,
                    "reason": "evidence offsets do not select the excerpt; not a gold candidate",
                }
            )
            continue

        candidate = {
            "transcript_id": row["meeting_id"],
            "fact_type": row["fact_type"],
            "description": effective.get("description")
            or original.get("description")
            or "",
            "owner": effective.get("owner"),
            "deadline": effective.get("deadline"),
            "severity": effective.get("severity"),
            "evidence_excerpt": excerpt,
            "evidence_start": start,
            "evidence_end": end,
            "label_source": LABEL_SOURCE,
        }
        gold_candidates.append(candidate)

    return {
        "export_version": EXPORT_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "label_source": LABEL_SOURCE,
        "organisation_id": organisation_id,
        "records": records,
        "corrections": corrections,
        "gold_candidates": gold_candidates,
        "summary": {
            "records": len(records),
            "confirmed": counts.get("confirmed", 0),
            "edited": counts.get("edited", 0),
            "rejected": counts.get("rejected", 0),
            "proposed": counts.get("proposed", 0),
            "corrections": len(corrections),
            "gold_candidates": len(gold_candidates),
            "skipped": len(skipped),
        },
        "skipped": skipped,
        "notes": [
            "These are human review decisions, not verified ground truth.",
            "A maintainer must review this export before it is used for an "
            "evaluation run; the export never writes into evals/data/gold and "
            "never marks a label verified.",
            "Rejected facts appear in 'corrections', never in 'gold_candidates'.",
        ],
    }


def _default_output() -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    return DEFAULT_OUTPUT_DIR / f"corrections-{stamp}.json"


def _guard_output(path: Path) -> None:
    """Refuse to write into the Stage 44 gold dataset, or overwrite a file."""
    resolved = path.resolve()
    protected_dir = PROTECTED_GOLD_DIR.resolve()
    if resolved == PROTECTED_MANIFEST.resolve() or protected_dir in resolved.parents:
        raise SystemExit(
            f"refusing to write into the Stage 44 gold dataset: {path}.  "
            "Corrections are exported to a separate directory and promoted by "
            "a maintainer, deliberately."
        )
    if path.exists():
        raise SystemExit(
            f"refusing to overwrite an existing export: {path}.  Choose a new "
            "path, or remove the old export deliberately."
        )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python scripts/export_corrections.py",
        description="Export human fact-review corrections for evaluation use.",
    )
    parser.add_argument(
        "--output",
        default=None,
        help=f"Output file (default: {DEFAULT_OUTPUT_DIR}/corrections-<timestamp>.json).",
    )
    parser.add_argument(
        "--organisation",
        default=None,
        help="Export only one organisation's records.",
    )
    args = parser.parse_args(argv)

    store = _load_store()
    try:
        export = build_export(store, args.organisation)
    finally:
        store.close()

    output = Path(args.output) if args.output else _default_output()
    _guard_output(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(export, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    print(json.dumps({"output": str(output), **export["summary"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
