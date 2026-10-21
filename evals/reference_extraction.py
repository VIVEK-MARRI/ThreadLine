"""Deterministic stand-in extraction provider for the evaluation harness.

**This is an evaluation test double, not a product component.**  It exists so
the harness can be exercised end to end, offline and deterministically.  A
run against it is labelled *plumbing only*: it proves the harness computes
and reports metrics, and it says nothing whatsoever about the quality of any
real model.

The rules below are intentionally simple and readable, so a reviewer can
predict exactly what it will produce for a given transcript:

- a sentence is an **issue** when it reports something broken, blocked,
  missing, failed or out of date;
- a sentence is a **task** when it commits somebody to doing something;
- a sentence is a **decision** when it records an agreement or a chosen
  course of action;
- a sentence is a **risk** when it flags a possible future problem;
- the speaker of the line becomes the owner of a task whose sentence uses a
  first-person commitment;
- a relative deadline phrase and a severity word are copied only when the
  sentence actually contains them, never inferred.

Every excerpt it returns is an exact substring of the transcript, so the
Stage 37 grounding implementation classifies it as ``exact``.
"""

from __future__ import annotations

import re
from typing import Optional

from app.extraction.base import AbstractExtractionProvider
from app.models.extraction import (
    Decision,
    Evidence,
    ExtractionResult,
    Issue,
    Risk,
    Task,
)

#: Speaker label at the start of a transcript line.
_LINE = re.compile(r"^([A-Z][\w'.-]*(?: [A-Z][\w'.-]*){0,3}):[ \t]+(.*)$")

#: A sentence inside one line, keeping the original characters.
_SENTENCE = re.compile(r"[^.!?\n]*[.!?]?")

_ISSUE_MARKERS = (
    "blocked",
    "failing",
    "failed",
    "out of date",
    "not finished",
    "cannot",
    "missing",
    "expired",
    "broke",
    "broken",
    "problem",
    "error",
    "no longer",
    "too early",
)

_TASK_MARKERS = (
    "i will",
    "i can",
    "i have asked",
    "pick up",
    "take the",
    "take ownership",
    "sign off",
    "update the",
    "produce the",
    "pull the",
    "add a reconciliation",
    "review the mapping",
    "rebuild the",
    "rotate the",
    "do the manual",
    "summary",
)

_DECISION_MARKERS = (
    "we agreed",
    "we decided",
    "agreed,",
    "we should",
    "then we should",
    "should happen",
    "moves to",
    "we will",
)

_RISK_MARKERS = (
    "risk",
    "might slip",
    "may be",
    "could break",
    "stays dark",
    "unowned",
)

_OWNER_MARKERS = (
    "i will",
    "i can",
    "i have asked",
)

_DEADLINE_PATTERN = re.compile(
    r"\b(today|by friday|by thursday|by tuesday|by next week|"
    r"before the review|before the cutover|before the board pack|"
    r"from the next sprint|start of next quarter|this week|next quarter|"
    r"end of the sprint|another cycle|for another cycle)\b",
    re.IGNORECASE,
)

_SEVERITY_PATTERN = re.compile(r"\b(high|medium|low|critical)\b", re.IGNORECASE)


def _iter_sentences(text: str):
    """Yield (sentence, speaker) for every sentence in the text.

    The harness locates each excerpt itself, so the offsets are not needed
    here.
    """
    for raw_line in text.splitlines(keepends=True):
        line = raw_line.rstrip("\n")
        match = _LINE.match(line)
        speaker: Optional[str] = None
        content = line
        if match:
            speaker = match.group(1)
            content = match.group(2)
        for sentence_match in _SENTENCE.finditer(content):
            sentence = sentence_match.group(0).strip()
            if not sentence:
                continue
            yield sentence, speaker


class ReferenceExtractionProvider(AbstractExtractionProvider):
    """A deterministic, rule-based extraction stand-in for harness plumbing."""

    def extract(self, transcript: str, meeting_id: str) -> ExtractionResult:
        from datetime import datetime, timezone

        issues: list[Issue] = []
        tasks: list[Task] = []
        decisions: list[Decision] = []
        risks: list[Risk] = []

        for sentence, speaker in _iter_sentences(transcript):
            lowered = sentence.lower()
            evidence = Evidence(source_text=sentence)

            if any(marker in lowered for marker in _DECISION_MARKERS):
                decisions.append(
                    Decision(description=sentence, evidence=evidence)
                )
                continue
            if any(marker in lowered for marker in _RISK_MARKERS):
                severity_match = _SEVERITY_PATTERN.search(lowered)
                risks.append(
                    Risk(
                        description=sentence,
                        evidence=evidence,
                        severity=(
                            severity_match.group(1).lower()
                            if severity_match
                            else None
                        ),
                    )
                )
                continue
            if any(marker in lowered for marker in _TASK_MARKERS):
                owner = None
                if speaker and any(marker in lowered for marker in _OWNER_MARKERS):
                    owner = speaker
                deadline_match = _DEADLINE_PATTERN.search(sentence)
                tasks.append(
                    Task(
                        description=sentence,
                        owner=owner,
                        deadline=(
                            deadline_match.group(1).lower()
                            if deadline_match
                            else None
                        ),
                        evidence=evidence,
                    )
                )
                continue
            if any(marker in lowered for marker in _ISSUE_MARKERS):
                issues.append(Issue(description=sentence, evidence=evidence))
                continue

        return ExtractionResult(
            meeting_id=meeting_id,
            extracted_at=datetime.now(tz=timezone.utc),
            issues=issues,
            tasks=tasks,
            decisions=decisions,
            risks=risks,
        )
