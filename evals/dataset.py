"""Dataset loading and integrity checks for the evaluation harness.

The loader is deliberately strict: a dataset that does not hold together
must fail loudly rather than produce a quietly meaningless number.

Integrity rules enforced here
-----------------------------
1. Every transcript listed in the manifest exists, is non-empty, and hashes
   to the value recorded in the manifest.
2. The dev and test splits do not overlap, and every transcript belongs to
   exactly one split.
3. Every gold file exists, names a known transcript, and declares a review
   status from the supported vocabulary.
4. Every gold excerpt occurs **verbatim** in its transcript, and the
   recorded offsets select exactly that excerpt.  Invented quotes and invalid
   spans are dataset defects, not evaluation results.
5. Every gold fact type is one the production extraction model supports.

Review status
-------------
Gold annotations carry an explicit review status:

``draft``      written by the authoring agent, not human-verified
``in_review``  submitted for maintainer review
``verified``   a maintainer has confirmed the labels
``rejected``   withdrawn from the dataset

Only ``verified`` annotations may enter the headline quality metrics.  A
split whose gold is not verified yet reports its headline quality as
unavailable, with the sample counts shown explicitly.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from evals.metrics import FACT_TYPES, GoldItem

#: Review statuses a gold file may declare.
REVIEW_STATUSES = ("draft", "in_review", "verified", "rejected")

#: The only status that may contribute to headline quality metrics.
VERIFIED_STATUS = "verified"

#: Splits the harness understands.
SPLITS = ("dev", "test")


class DatasetIntegrityError(Exception):
    """Raised when the dataset does not satisfy its own integrity rules."""


@dataclass
class Manifest:
    """The parsed dataset manifest."""

    manifest_version: int
    dataset_id: str
    metric_definitions_version: str
    description: str
    splits: dict[str, list[str]]
    transcripts: dict[str, dict]
    raw: dict = field(default_factory=dict)


@dataclass
class TranscriptCase:
    """One transcript with its (possibly unverified) gold annotations."""

    transcript_id: str
    split: str
    text: str
    review_status: str
    gold_items: list[GoldItem]


@dataclass
class QACase:
    """One question-answering evaluation case."""

    case_id: str
    kind: str
    question: str
    transcript_id: str
    organisation: str
    entity_name: str
    expected_evidence_excerpt: Optional[str]
    review_status: str = "draft"
    data_organisation: str = "alpha"
    cross_split_reference: bool = False


def load_manifest(data_dir: Path) -> Manifest:
    """Load and validate the dataset manifest."""
    path = data_dir / "manifest.json"
    if not path.is_file():
        raise DatasetIntegrityError(f"manifest not found: {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))

    manifest = Manifest(
        manifest_version=int(raw.get("manifest_version", 0)),
        dataset_id=str(raw.get("dataset_id", "unknown")),
        metric_definitions_version=str(raw.get("metric_definitions_version", "unknown")),
        description=str(raw.get("description", "")),
        splits={k: list(v) for k, v in (raw.get("splits") or {}).items()},
        transcripts=dict(raw.get("transcripts") or {}),
        raw=raw,
    )

    if not manifest.splits:
        raise DatasetIntegrityError("manifest declares no splits")
    for split in manifest.splits:
        if split not in SPLITS:
            raise DatasetIntegrityError(f"unknown split in manifest: {split}")

    overlap = set(manifest.splits["dev"]) & set(manifest.splits["test"])
    if overlap:
        raise DatasetIntegrityError(
            f"dev and test splits overlap: {sorted(overlap)}"
        )

    known = set(manifest.transcripts)
    for split, transcript_ids in manifest.splits.items():
        for transcript_id in transcript_ids:
            if transcript_id not in known:
                raise DatasetIntegrityError(
                    f"split {split} lists unknown transcript {transcript_id}"
                )
            declared = manifest.transcripts[transcript_id].get("split")
            if declared != split:
                raise DatasetIntegrityError(
                    f"transcript {transcript_id} is in split {split} but declares {declared}"
                )
    for transcript_id, entry in manifest.transcripts.items():
        if entry.get("split") not in manifest.splits:
            raise DatasetIntegrityError(
                f"transcript {transcript_id} belongs to no split"
            )
        if transcript_id not in {
            t for ids in manifest.splits.values() for t in ids
        }:
            raise DatasetIntegrityError(
                f"transcript {transcript_id} is in no split list"
            )
    return manifest


def _read_transcript(data_dir: Path, entry: dict) -> str:
    path = data_dir / entry["file"]
    if not path.is_file():
        raise DatasetIntegrityError(f"transcript file not found: {path}")
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        raise DatasetIntegrityError(f"transcript is empty: {path}")
    expected = entry.get("sha256")
    if expected:
        actual = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if actual != expected:
            raise DatasetIntegrityError(
                f"transcript checksum mismatch for {path.name}: "
                f"manifest {expected}, actual {actual}"
            )
    return text


def _load_gold(data_dir: Path, transcript_id: str, entry: dict) -> tuple[list[GoldItem], str]:
    gold_path = data_dir / entry["gold_file"]
    if not gold_path.is_file():
        raise DatasetIntegrityError(f"gold file not found: {gold_path}")
    raw = json.loads(gold_path.read_text(encoding="utf-8"))

    review_status = str(raw.get("review_status", "draft"))
    if review_status not in REVIEW_STATUSES:
        raise DatasetIntegrityError(
            f"{gold_path.name}: unsupported review status {review_status!r}"
        )
    if raw.get("transcript_id") != transcript_id:
        raise DatasetIntegrityError(
            f"{gold_path.name}: transcript_id does not match the manifest"
        )

    items: list[GoldItem] = []
    for index, item in enumerate(raw.get("items", [])):
        fact_type = str(item.get("fact_type", ""))
        if fact_type not in FACT_TYPES:
            raise DatasetIntegrityError(
                f"{gold_path.name}: item {index} has unsupported fact type {fact_type!r}"
            )
        items.append(
            GoldItem(
                fact_type=fact_type,
                description=str(item.get("description", "")),
                evidence_excerpt=str(item.get("evidence_excerpt", "")),
                owner=item.get("owner"),
                deadline=item.get("deadline"),
                severity=item.get("severity"),
                evidence_start=item.get("evidence_start"),
                evidence_end=item.get("evidence_end"),
            )
        )
    return items, review_status


def check_gold_grounding(
    transcript_id: str, text: str, items: list[GoldItem]
) -> None:
    """Verify every gold excerpt is a real, exactly-offset span of the transcript."""
    for index, item in enumerate(items):
        excerpt = item.evidence_excerpt
        if not excerpt:
            raise DatasetIntegrityError(
                f"{transcript_id}: gold item {index} has no excerpt"
            )
        start = item.evidence_start
        end = item.evidence_end
        if start is None or end is None:
            raise DatasetIntegrityError(
                f"{transcript_id}: gold item {index} has no offsets"
            )
        if not isinstance(start, int) or not isinstance(end, int):
            raise DatasetIntegrityError(
                f"{transcript_id}: gold item {index} has non-integer offsets"
            )
        if start < 0 or end > len(text) or end <= start:
            raise DatasetIntegrityError(
                f"{transcript_id}: gold item {index} has out-of-range offsets"
            )
        if text[start:end] != excerpt:
            raise DatasetIntegrityError(
                f"{transcript_id}: gold item {index} offsets do not select its excerpt"
            )
        if excerpt not in text:
            raise DatasetIntegrityError(
                f"{transcript_id}: gold item {index} excerpt is not in the transcript"
            )


def load_split(data_dir: Path, split: str) -> list[TranscriptCase]:
    """Load one split with full integrity checking.

    The manifest's split order is preserved, so the evaluation order — and
    therefore every metric — is deterministic.
    """
    if split not in SPLITS:
        raise DatasetIntegrityError(f"unknown split: {split}")
    manifest = load_manifest(data_dir)
    cases: list[TranscriptCase] = []
    for transcript_id in manifest.splits[split]:
        entry = manifest.transcripts[transcript_id]
        text = _read_transcript(data_dir, entry)
        items, review_status = _load_gold(data_dir, transcript_id, entry)
        check_gold_grounding(transcript_id, text, items)
        cases.append(
            TranscriptCase(
                transcript_id=transcript_id,
                split=split,
                text=text,
                review_status=review_status,
                gold_items=items,
            )
        )
    return cases


def verified_cases(cases: list[TranscriptCase]) -> list[TranscriptCase]:
    """Return only the cases whose gold has been verified by a maintainer."""
    return [case for case in cases if case.review_status == VERIFIED_STATUS]


def review_summary(cases: list[TranscriptCase]) -> dict[str, int]:
    """Count transcripts and gold items per review status."""
    summary: dict[str, int] = {}
    for case in cases:
        key = f"transcripts_{case.review_status}"
        summary[key] = summary.get(key, 0) + 1
        item_key = f"gold_items_{case.review_status}"
        summary[item_key] = summary.get(item_key, 0) + len(case.gold_items)
    return summary


def load_qa_cases(data_dir: Path, split: str) -> list[QACase]:
    """Load the Q&A cases for one split, validating their data references.

    Every case must reference a transcript that exists and belongs to the
    **same split**.  A case that deliberately spans splits must say so with
    ``"cross_split_reference": true``; the reference is then allowed but the
    case is still reported as a cross-split case.

    A missing or wrong-split reference is a dataset defect: it raises
    ``DatasetIntegrityError`` here, so the run cannot silently evaluate fewer
    cases than it claims and still publish a success rate.
    """
    if split not in SPLITS:
        raise DatasetIntegrityError(f"unknown split: {split}")
    path = data_dir / "qa" / f"{split}.json"
    if not path.is_file():
        raise DatasetIntegrityError(f"QA file not found: {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    manifest = load_manifest(data_dir)

    cases: list[QACase] = []
    for entry in raw.get("cases", []):
        kind = str(entry.get("kind", ""))
        if kind not in ("answerable", "unanswerable", "isolation"):
            raise DatasetIntegrityError(
                f"{path.name}: unsupported case kind {kind!r}"
            )
        case_id = str(entry.get("case_id", ""))
        transcript_id = str(entry.get("transcript_id", ""))
        cross_split = bool(entry.get("cross_split_reference", False))

        if transcript_id not in manifest.transcripts:
            raise DatasetIntegrityError(
                f"{path.name}: case {case_id!r} references unknown transcript "
                f"{transcript_id!r}"
            )
        declared_split = manifest.transcripts[transcript_id].get("split")
        if declared_split != split and not cross_split:
            raise DatasetIntegrityError(
                f"{path.name}: case {case_id!r} references transcript "
                f"{transcript_id!r} from the {declared_split!r} split. A case "
                "must reference its own split, or declare "
                '"cross_split_reference": true to state that the reference is '
                "intentional."
            )

        cases.append(
            QACase(
                case_id=case_id,
                kind=kind,
                question=str(entry.get("question", "")),
                transcript_id=transcript_id,
                organisation=str(entry.get("organisation", "alpha")),
                entity_name=str(entry.get("entity_name", "")),
                expected_evidence_excerpt=entry.get("expected_evidence_excerpt"),
                review_status=str(raw.get("review_status", "draft")),
                data_organisation=str(
                    entry.get("data_organisation", entry.get("organisation", "alpha"))
                ),
                cross_split_reference=cross_split,
            )
        )
    if not cases:
        raise DatasetIntegrityError(f"{path.name}: no cases")
    return cases


def dataset_fingerprint(manifest: Manifest) -> str:
    """A stable fingerprint of the dataset contents.

    Built from the manifest's own transcript checksums, so it changes
    whenever the data changes and stays stable across runs.
    """
    digest = hashlib.sha256()
    digest.update(manifest.dataset_id.encode("utf-8"))
    for transcript_id in sorted(manifest.transcripts):
        digest.update(transcript_id.encode("utf-8"))
        digest.update(
            str(manifest.transcripts[transcript_id].get("sha256", "")).encode("utf-8")
        )
    return digest.hexdigest()[:16]
