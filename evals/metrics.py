"""Pure, deterministic evaluation metrics.

Every function here is side-effect free: the same inputs always produce the
same outputs, with no clock, no randomness and no I/O.  That is what makes
the numbers reproducible and the unit tests hand-computable.

Matching rule
-------------
A predicted item matches a gold item only when **both** hold:

1. the fact types are equal, and
2. at least one of
   - the token-set Jaccard similarity of the descriptions is >= 0.5, or
   - the evidence-span intersection-over-union is >= 0.5 (using valid
     offsets into the same transcript).

Assignment is greedy and one-to-one: a single prediction can satisfy at most
one gold item, and duplicate predictions cannot inflate recall.

Determinism
-----------
Candidate pairs are scored, then ordered by (score DESC, gold index ASC,
prediction index ASC).  Pairs are assigned in that order, skipping any pair
whose gold item or prediction is already used.  Ties therefore always
resolve to the earliest gold item and then the earliest prediction, so
identical inputs always produce identical metrics.

Empty-set behaviour
-------------------
A metric over an empty set is *undefined*, never a perfect score:

- gold empty and predictions empty -> precision, recall and F1 are undefined
  (there was nothing to measure);
- gold empty and predictions present -> precision 0.0, recall and F1
  undefined;
- gold present and predictions empty -> recall 0.0, precision and F1
  undefined.

Undefined values are reported as ``None`` and counted, so an empty verified
gold set can never be mistaken for perfect performance.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Optional, Sequence

#: Description similarity above which two items may match.
JACCARD_THRESHOLD = 0.5

#: Evidence-span overlap above which two items may match.
IOU_THRESHOLD = 0.5

#: Fact types the production extraction model supports.  These map one to one
#: onto ExtractionResult.issues / tasks / decisions / risks.
FACT_TYPES = ("issue", "task", "decision", "risk")

#: Fields that are optional in the production model, per fact type.
NULLABLE_FIELDS: dict[str, tuple[str, ...]] = {
    "issue": (),
    "task": ("owner", "deadline"),
    "decision": (),
    "risk": ("severity",),
}

_TOKEN_PATTERN = re.compile(r"[\w']+", re.UNICODE)
_PUNCTUATION = " \t\r\n.,;:!?\"'()[]{}<>-—–…"


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

def normalize_text(value: Optional[str]) -> str:
    """Normalise a value for exact comparison.

    Lower-cased, stripped of surrounding punctuation, with internal
    whitespace collapsed to single spaces.
    """
    if value is None:
        return ""
    text = value.strip().strip(_PUNCTUATION)
    return " ".join(text.split()).lower()


def token_set(value: Optional[str]) -> set[str]:
    """Return the distinct word tokens of a value.

    Tokens are lower-cased word characters.  Repeated tokens collapse into a
    single set member, so "the the the" and "the" tokenise identically.
    """
    if not value:
        return set()
    return {token.lower() for token in _TOKEN_PATTERN.findall(value)}


def jaccard(left: Optional[str], right: Optional[str]) -> float:
    """Token-set Jaccard similarity of two descriptions.

    Two empty token sets are identical -> 1.0.  One empty and one not ->
    0.0.  Otherwise ``|A and B| / |A or B|``.
    """
    a = token_set(left)
    b = token_set(right)
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    union = a | b
    if not union:
        return 0.0
    return len(a & b) / len(union)


def span_iou(
    left_start: Optional[int],
    left_end: Optional[int],
    right_start: Optional[int],
    right_end: Optional[int],
) -> float:
    """Intersection-over-union of two evidence spans.

    Invalid spans (missing, non-integer, negative, or end <= start) score
    0.0 rather than raising, so malformed annotations cannot silently match.
    """
    spans = (left_start, left_end, right_start, right_end)
    if any(span is None for span in spans):
        return 0.0
    try:
        ls, le, rs, re_ = (int(span) for span in spans)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    if le <= ls or re_ <= rs:
        return 0.0
    if ls < 0 or rs < 0:
        # Negative offsets are invalid spans, never a partial overlap.
        return 0.0
    intersection = max(0, min(le, re_) - max(ls, rs))
    union = max(le, re_) - min(ls, rs)
    if union <= 0:
        return 0.0
    return intersection / union


# ---------------------------------------------------------------------------
# Items
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class GoldItem:
    """One gold-labelled fact."""

    fact_type: str
    description: str
    evidence_excerpt: str
    owner: Optional[str] = None
    deadline: Optional[str] = None
    severity: Optional[str] = None
    evidence_start: Optional[int] = None
    evidence_end: Optional[int] = None


@dataclass(frozen=True)
class PredictedItem:
    """One predicted fact produced by an extraction provider."""

    fact_type: str
    description: str
    evidence_excerpt: str
    owner: Optional[str] = None
    deadline: Optional[str] = None
    severity: Optional[str] = None
    evidence_start: Optional[int] = None
    evidence_end: Optional[int] = None


@dataclass
class MatchedPair:
    """A gold item and the prediction that satisfied it."""

    gold_index: int
    prediction_index: int
    score: float
    criterion: str  # "jaccard", "iou" or "jaccard+iou"


@dataclass
class MatchResult:
    """The outcome of matching predictions against gold items."""

    pairs: list[MatchedPair] = field(default_factory=list)
    unmatched_gold: list[int] = field(default_factory=list)
    unmatched_predictions: list[int] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

def _pair_score(
    gold: GoldItem,
    prediction: PredictedItem,
) -> tuple[bool, float, str]:
    """Return (qualifies, score, criterion) for one gold/prediction pair."""
    if gold.fact_type != prediction.fact_type:
        return False, 0.0, ""
    description_score = jaccard(gold.description, prediction.description)
    overlap_score = span_iou(
        gold.evidence_start,
        gold.evidence_end,
        prediction.evidence_start,
        prediction.evidence_end,
    )
    qualifies_jaccard = description_score >= JACCARD_THRESHOLD
    qualifies_iou = overlap_score >= IOU_THRESHOLD
    if not qualifies_jaccard and not qualifies_iou:
        return False, 0.0, ""
    criterion_parts = []
    if qualifies_jaccard:
        criterion_parts.append("jaccard")
    if qualifies_iou:
        criterion_parts.append("iou")
    score = max(description_score, overlap_score)
    return True, score, "+".join(criterion_parts)


def match_items(
    gold_items: Sequence[GoldItem],
    predictions: Sequence[PredictedItem],
) -> MatchResult:
    """Greedily and deterministically match predictions to gold items."""
    candidates: list[tuple[float, int, int, str]] = []
    for gold_index, gold in enumerate(gold_items):
        for prediction_index, prediction in enumerate(predictions):
            qualifies, score, criterion = _pair_score(gold, prediction)
            if qualifies:
                candidates.append((score, gold_index, prediction_index, criterion))

    # Highest score first; ties resolve to the earliest gold item, then the
    # earliest prediction.  Identical inputs therefore always match
    # identically.
    candidates.sort(key=lambda c: (-c[0], c[1], c[2]))

    used_gold: set[int] = set()
    used_predictions: set[int] = set()
    pairs: list[MatchedPair] = []
    for score, gold_index, prediction_index, criterion in candidates:
        if gold_index in used_gold or prediction_index in used_predictions:
            continue
        used_gold.add(gold_index)
        used_predictions.add(prediction_index)
        pairs.append(
            MatchedPair(
                gold_index=gold_index,
                prediction_index=prediction_index,
                score=score,
                criterion=criterion,
            )
        )
    pairs.sort(key=lambda p: (p.gold_index, p.prediction_index))

    return MatchResult(
        pairs=pairs,
        unmatched_gold=[i for i in range(len(gold_items)) if i not in used_gold],
        unmatched_predictions=[
            i for i in range(len(predictions)) if i not in used_predictions
        ],
    )


# ---------------------------------------------------------------------------
# Counts and rates
# ---------------------------------------------------------------------------

@dataclass
class MetricCounts:
    """Raw counts behind a precision/recall/F1 triple."""

    gold: int
    predictions: int
    matched: int
    unmatched_gold: int
    unmatched_predictions: int

    @property
    def precision(self) -> Optional[float]:
        if self.predictions == 0:
            return None
        return self.matched / self.predictions

    @property
    def recall(self) -> Optional[float]:
        if self.gold == 0:
            return None
        return self.matched / self.gold

    @property
    def f1(self) -> Optional[float]:
        precision = self.precision
        recall = self.recall
        if precision is None or recall is None:
            return None
        if precision + recall == 0:
            return 0.0
        return 2 * precision * recall / (precision + recall)


def counts_from_match(
    gold_items: Sequence[GoldItem],
    predictions: Sequence[PredictedItem],
    match: MatchResult,
) -> MetricCounts:
    """Build the raw counts for one transcript."""
    return MetricCounts(
        gold=len(gold_items),
        predictions=len(predictions),
        matched=len(match.pairs),
        unmatched_gold=len(match.unmatched_gold),
        unmatched_predictions=len(match.unmatched_predictions),
    )


def aggregate_counts(all_counts: Iterable[MetricCounts]) -> MetricCounts:
    """Pool per-transcript counts into dataset-level counts."""
    gold = predictions = matched = unmatched_gold = unmatched_predictions = 0
    for counts in all_counts:
        gold += counts.gold
        predictions += counts.predictions
        matched += counts.matched
        unmatched_gold += counts.unmatched_gold
        unmatched_predictions += counts.unmatched_predictions
    return MetricCounts(
        gold=gold,
        predictions=predictions,
        matched=matched,
        unmatched_gold=unmatched_gold,
        unmatched_predictions=unmatched_predictions,
    )


# ---------------------------------------------------------------------------
# Field accuracy
# ---------------------------------------------------------------------------

def field_accuracy(
    gold_items: Sequence[GoldItem],
    predictions: Sequence[PredictedItem],
    match: MatchResult,
    field: str,
) -> tuple[Optional[float], int, int]:
    """Accuracy of one optional field over matched items.

    Only fact types that actually carry the field are considered.  Returns
    ``(accuracy, correct, considered)``; accuracy is ``None`` when no matched
    item carries the field.
    """
    correct = 0
    considered = 0
    for pair in match.pairs:
        gold = gold_items[pair.gold_index]
        prediction = predictions[pair.prediction_index]
        if field not in NULLABLE_FIELDS.get(gold.fact_type, ()):
            continue
        considered += 1
        if normalize_text(getattr(gold, field)) == normalize_text(
            getattr(prediction, field)
        ):
            correct += 1
    if considered == 0:
        return None, 0, 0
    return correct / considered, correct, considered


def null_handling_accuracy(
    gold_items: Sequence[GoldItem],
    predictions: Sequence[PredictedItem],
    match: MatchResult,
    field: str,
) -> tuple[Optional[float], int, int]:
    """Accuracy of *not fabricating* an absent optional field.

    Considered are the matched items whose gold field is absent (null).  A
    prediction is correct when its field is absent too.  Returns
    ``(accuracy, correct, considered)``; accuracy is ``None`` when no matched
    item has an absent field.
    """
    correct = 0
    considered = 0
    for pair in match.pairs:
        gold = gold_items[pair.gold_index]
        prediction = predictions[pair.prediction_index]
        if field not in NULLABLE_FIELDS.get(gold.fact_type, ()):
            continue
        if normalize_text(getattr(gold, field)):
            continue
        considered += 1
        if not normalize_text(getattr(prediction, field)):
            correct += 1
    if considered == 0:
        return None, 0, 0
    return correct / considered, correct, considered


def per_type_counts(
    gold_items: Sequence[GoldItem],
    predictions: Sequence[PredictedItem],
    match: MatchResult,
) -> dict[str, MetricCounts]:
    """Per-fact-type counts, computed over the same one-to-one assignment."""
    result: dict[str, MetricCounts] = {}
    for fact_type in FACT_TYPES:
        gold_indices = [i for i, g in enumerate(gold_items) if g.fact_type == fact_type]
        prediction_indices = [
            i for i, p in enumerate(predictions) if p.fact_type == fact_type
        ]
        matched = [
            pair
            for pair in match.pairs
            if gold_items[pair.gold_index].fact_type == fact_type
        ]
        result[fact_type] = MetricCounts(
            gold=len(gold_indices),
            predictions=len(prediction_indices),
            matched=len(matched),
            unmatched_gold=len(gold_indices) - len(matched),
            unmatched_predictions=len(prediction_indices) - len(matched),
        )
    return result


# ---------------------------------------------------------------------------
# Grounding classification
# ---------------------------------------------------------------------------

#: Classification labels for one evidence excerpt.
GROUNDING_EXACT = "exact"
GROUNDING_NORMALIZED = "normalized"
GROUNDING_FUZZY = "fuzzy"
GROUNDING_NOT_FOUND = "not_found"

GROUNDING_CLASSES = (
    GROUNDING_EXACT,
    GROUNDING_NORMALIZED,
    GROUNDING_FUZZY,
    GROUNDING_NOT_FOUND,
)


@dataclass
class GroundingTally:
    """Counts of evidence excerpts by grounding classification."""

    exact: int = 0
    normalized: int = 0
    fuzzy: int = 0
    not_found: int = 0

    @property
    def total(self) -> int:
        return self.exact + self.normalized + self.fuzzy + self.not_found

    @property
    def found(self) -> int:
        return self.exact + self.normalized + self.fuzzy

    def rate(self, classification: str) -> Optional[float]:
        if self.total == 0:
            return None
        return getattr(self, classification) / self.total

    def as_dict(self) -> dict[str, object]:
        return {
            "exact": self.exact,
            "normalized": self.normalized,
            "fuzzy": self.fuzzy,
            "not_found": self.not_found,
            "total": self.total,
            "found": self.found,
            "rates": {
                name: self.rate(name) for name in GROUNDING_CLASSES
            },
            "grounded_rate": self.rate("found") if self.total else None,
        }

    def add(self, classification: str) -> None:
        if classification == GROUNDING_EXACT:
            self.exact += 1
        elif classification == GROUNDING_NORMALIZED:
            self.normalized += 1
        elif classification == GROUNDING_FUZZY:
            self.fuzzy += 1
        else:
            self.not_found += 1


def classify_grounding(transcript: str, excerpt: str) -> str:
    """Classify one excerpt against its transcript.

    Uses the production grounding implementation (Stage 37) rather than a
    competing algorithm, so the harness measures exactly what the product
    would do.
    """
    from app.extraction.grounding import locate_excerpt

    match = locate_excerpt(transcript, excerpt)
    if match is None:
        return GROUNDING_NOT_FOUND
    return match.match_type
