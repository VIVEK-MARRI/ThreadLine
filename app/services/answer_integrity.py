"""Answer integrity boundary (Stage 38).

Every generated answer passes through this module exactly once.  It is the
single place where a provider's citations are checked against the evidence
that was actually supplied for that request, where unsupported citation
markers are removed from the answer text, and where the decision to withhold
an answer is made.

Why a boundary, not scattered checks
------------------------------------
A provider may only cite evidence IDs that were present in the context built
for *that* request.  An ID that exists elsewhere in the organisation, in
another meeting, or in another tenant is just as invalid as one that exists
nowhere: it was not supplied to the model, so it cannot support an answer.
The allowed set is therefore exactly the context's evidence IDs — it is never
widened to make an answer pass.

Validation rules
----------------
1. A cited ID that is in the allowed set is kept, in first-seen order and
   without duplicates.
2. A cited ID that is not in the allowed set is removed, counted, and
   reported as a warning.  The offending ID itself is never echoed, so an
   invented (or foreign) identifier cannot leak through the response.
3. When the provider did not mark the response insufficient and no valid
   citation remains, the answer is withheld and replaced by a fixed message.
   The retrieved evidence stays in the response so a user can still inspect
   what was found.
4. Stray citation markers — bracketed tokens shaped like a ThreadLine
   evidence ID that are not validated citations — are removed from the
   answer text.  Only the exact evidence-ID shape is touched, so ordinary
   bracketed prose is never damaged.

Privacy
-------
This module never logs, returns or embeds question text, answer text,
transcript excerpts or evidence content.  It counts and classifies only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from app.models.natural_language import (
    AbstentionReason,
    ProviderAnswer,
)

#: The fixed message shown when a generated answer cites nothing valid.
UNCITED_ANSWER_MESSAGE = (
    "ThreadLine found related evidence, but the generated answer did not "
    "cite any of it, so it is not shown."
)

#: ThreadLine evidence identifiers are 12 lowercase hex characters
#: (see app.models.natural_language._make_evidence_id).  A bracketed token
#: of exactly this shape is a citation marker; nothing else is.
_CITATION_MARKER_PATTERN = re.compile(
    r"(?P<before>[ \t]?)\[(?P<id>[0-9a-f]{12})\](?P<after>[ \t]?)"
)

#: Process-local, privacy-safe counters.  No question, answer or evidence
#: content is ever recorded — only outcomes and reason codes.
_OUTCOME_COUNTS: dict[str, int] = {"answered": 0, "abstained": 0}
_REASON_COUNTS: dict[str, int] = {}


@dataclass
class AnswerIntegrityResult:
    """The outcome of validating one generated answer.

    answer_text
        The text that may be presented.  It is the provider's text with
        unsupported citation markers removed, or the fixed uncited-answer
        message when the answer is withheld.
    cited_evidence_ids
        The validated citations — every one of them is in the allowed set.
    insufficient_evidence
        True when the answer is withheld.
    abstention_reason
        Why the answer was withheld, or None when an answer is presented.
    invalid_citation_count
        How many cited IDs were removed because they were not supplied.
    warnings
        Non-sensitive warnings describing what happened.
    """

    answer_text: str
    cited_evidence_ids: list[str] = field(default_factory=list)
    insufficient_evidence: bool = False
    abstention_reason: Optional[AbstentionReason] = None
    invalid_citation_count: int = 0
    warnings: list[str] = field(default_factory=list)


def reset_counters() -> None:
    """Reset the process-local counters (used by tests)."""
    _OUTCOME_COUNTS["answered"] = 0
    _OUTCOME_COUNTS["abstained"] = 0
    _REASON_COUNTS.clear()


def counter_snapshot() -> dict[str, dict[str, int]]:
    """Return a copy of the privacy-safe counters."""
    return {
        "outcomes": dict(_OUTCOME_COUNTS),
        "reasons": dict(_REASON_COUNTS),
    }


def _record_outcome(abstained: bool, reason: Optional[AbstentionReason]) -> None:
    if abstained:
        _OUTCOME_COUNTS["abstained"] += 1
        if reason is not None:
            key = reason.value
            _REASON_COUNTS[key] = _REASON_COUNTS.get(key, 0) + 1
    else:
        _OUTCOME_COUNTS["answered"] += 1


def strip_unsupported_citation_markers(
    answer_text: str, valid_citation_ids: list[str]
) -> str:
    """Remove citation markers that do not refer to a validated citation.

    Only bracketed tokens shaped exactly like a ThreadLine evidence ID are
    considered.  A marker for a validated citation is kept; every other
    evidence-ID-shaped marker is removed.  Ordinary bracketed text — words,
    phrases, hyphenated references, short tokens — is never touched.
    """
    if not answer_text:
        return answer_text
    valid = set(valid_citation_ids)

    def replace(match: re.Match[str]) -> str:
        identifier = match.group("id")
        if identifier in valid:
            return match.group(0)
        # Collapse a doubled space only where this marker was removed; never
        # rewrite legitimate spacing elsewhere in the answer.
        before, after = match.group("before"), match.group("after")
        return " " if before and after else ""

    cleaned = _CITATION_MARKER_PATTERN.sub(replace, answer_text)
    return cleaned.strip() if cleaned != answer_text else answer_text


def validate_answer_integrity(
    provider_answer: ProviderAnswer,
    allowed_evidence_ids: list[str],
) -> AnswerIntegrityResult:
    """Validate one generated answer against the evidence supplied for it.

    Parameters
    ----------
    provider_answer:
        The provider's structured output.
    allowed_evidence_ids:
        The evidence IDs that were actually present in this request's
        context.  The allowed set is never widened.

    Returns
    -------
    AnswerIntegrityResult
        The validated answer, or a withheld answer with a reason.
    """
    allowed = set(allowed_evidence_ids)
    valid_citations: list[str] = []
    invalid_count = 0

    for citation in provider_answer.cited_evidence_ids:
        if citation in allowed:
            if citation not in valid_citations:
                valid_citations.append(citation)
        else:
            invalid_count += 1

    warnings: list[str] = list(provider_answer.warnings)
    if invalid_count:
        # The offending identifiers are counted, never echoed: an invented or
        # foreign identifier must not travel back to the client.
        warnings.append(
            f"Provider cited {invalid_count} invalid evidence ID"
            f"{'s' if invalid_count != 1 else ''}; "
            "they were removed because they were not supplied with this question."
        )

    if provider_answer.insufficient_evidence:
        _record_outcome(True, AbstentionReason.PROVIDER_MARKED_INSUFFICIENT)
        return AnswerIntegrityResult(
            answer_text=strip_unsupported_citation_markers(
                provider_answer.answer_text, valid_citations
            ),
            cited_evidence_ids=valid_citations,
            insufficient_evidence=True,
            abstention_reason=AbstentionReason.PROVIDER_MARKED_INSUFFICIENT,
            invalid_citation_count=invalid_count,
            warnings=warnings,
        )

    if not valid_citations:
        # Evidence was found and the provider produced an answer, but the
        # answer cited nothing that was supplied.  The answer is withheld.
        warnings.append(
            "The generated answer cited no supplied evidence, so it was not shown."
        )
        _record_outcome(True, AbstentionReason.UNCITED_ANSWER)
        return AnswerIntegrityResult(
            answer_text=UNCITED_ANSWER_MESSAGE,
            cited_evidence_ids=[],
            insufficient_evidence=True,
            abstention_reason=AbstentionReason.UNCITED_ANSWER,
            invalid_citation_count=invalid_count,
            warnings=warnings,
        )

    answer_text = strip_unsupported_citation_markers(
        provider_answer.answer_text, valid_citations
    )
    _record_outcome(False, None)
    return AnswerIntegrityResult(
        answer_text=answer_text,
        cited_evidence_ids=valid_citations,
        insufficient_evidence=False,
        abstention_reason=None,
        invalid_citation_count=invalid_count,
        warnings=warnings,
    )
