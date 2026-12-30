"""Deterministic grounding of extracted excerpts against a source transcript.

An extraction provider returns model-generated excerpts.  Those excerpts are
*claims* about the transcript, not proof: a model may paraphrase, invent, or
mis-quote.  This module provides the independent verification step — a pure,
deterministic function that locates an excerpt inside the original transcript
and reports the exact character span it came from.

Design contract
---------------
- ``locate_excerpt`` is pure: it never mutates its inputs, never touches a
  repository or the network, and returns the same result for the same inputs.
- Every returned offset refers to the *original* transcript.  Normalised
  comparisons are used to find candidates, but the reported ``start``/``end``
  always slice back into the original string.
- No new dependency: only the Python standard library is used.

Matching strategy (first match wins, in this order)
---------------------------------------------------
1. ``exact``      — the excerpt occurs verbatim in the transcript.  Score 1.0.
2. ``normalized`` — the excerpt occurs after conservative formatting
   normalisation (case, whitespace, quotation/dash variants, surrounding
   punctuation).  Score 1.0 when the whole normalised excerpt is covered; the
   match type distinguishes it from a verbatim match.
3. ``fuzzy``      — the excerpt does not occur verbatim but is close to a
   deterministic candidate window (a transcript line, or a sentence inside a
   line).  Accepted only when the similarity reaches the configured
   threshold.

Repeated excerpts
-----------------
When an excerpt occurs more than once, the **first** qualifying occurrence in
the original transcript is returned.  This keeps the mapping from an excerpt
to a source span stable and reproducible, and matches the "earliest source
wins" convention already used for mention windows elsewhere in the codebase.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from typing import Optional

from app.models.extraction import (
    MATCH_TYPE_EXACT,
    MATCH_TYPE_FUZZY,
    MATCH_TYPE_NORMALIZED,
)

# The match-type vocabulary itself lives in app.models.extraction so the
# domain model, the API schemas and this module can never disagree about it.

#: Default similarity threshold for accepting a fuzzy match.
DEFAULT_FUZZY_THRESHOLD = 0.85

#: Accepted configuration range for the fuzzy threshold.
MIN_FUZZY_THRESHOLD = 0.5
MAX_FUZZY_THRESHOLD = 1.0

#: Longest speaker label accepted by the speaker heuristic.
_MAX_SPEAKER_WORDS = 4
_MAX_SPEAKER_CHARS = 60

# Characters treated as equivalent during normalisation.
_QUOTE_MAP = {
    "‘": "'",  # left single quote
    "’": "'",  # right single quote
    "ʼ": "'",  # modifier letter apostrophe
    "“": '"',  # left double quote
    "”": '"',  # right double quote
    "„": '"',  # double low-9 quote
    "«": '"',  # left-pointing double angle quote
    "»": '"',  # right-pointing double angle quote
    "–": "-",  # en dash
    "—": "-",  # em dash
    "―": "-",  # horizontal bar
    "−": "-",  # minus sign
    "‐": "-",  # hyphen
}

# Punctuation ignored at the edges of an excerpt during normalisation.
_EDGE_PUNCTUATION = " \t\r\n\"'“”‘’«»„()[]{}.,;:!?…-–—"

# The same set without whitespace: a located span must never grow into a
# line break when it is widened back over the excerpt's punctuation.
_EDGE_PUNCT_NO_WS = _EDGE_PUNCTUATION.replace(" ", "").replace("\t", "").replace("\r", "").replace("\n", "")

# A speaker label is "Name:" at the start of a transcript line.
_SPEAKER_PATTERN = re.compile(r"^([^\n:]{1,60}?)\s*:\s")

# Sentence boundary used to build fuzzy candidate windows.
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True)
class GroundingMatch:
    """A located excerpt span in the original transcript.

    Attributes
    ----------
    match_type:
        ``exact``, ``normalized`` or ``fuzzy``.
    start:
        Inclusive character offset into the original transcript.
    end:
        Exclusive character offset into the original transcript.
    score:
        Match confidence in ``[0.0, 1.0]``.
    """

    match_type: str
    start: int
    end: int
    score: float

    def slice_of(self, transcript: str) -> str:
        """Return ``transcript[start:end]`` — the matched original text."""
        return transcript[self.start:self.end]


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------

def _normalize_char(char: str) -> str:
    """Return the normalised form of a single character."""
    if char in _QUOTE_MAP:
        return _QUOTE_MAP[char]
    if char.isspace():
        return " "
    return char.casefold()


def normalize_with_map(text: str) -> tuple[str, list[int]]:
    """Normalise ``text`` and keep a map back to the original positions.

    Normalisation is deliberately conservative and reversible:

    - case is folded (using ``str.casefold``);
    - whitespace runs collapse to a single space;
    - straight/curly quotation marks and dash variants are unified;
    - every other character is preserved.

    Returns
    -------
    (normalized, index_map)
        ``index_map[i]`` is the index in the original string of the character
        that produced ``normalized[i]``.
    """
    if not text:
        return "", []

    chars: list[str] = []
    index_map: list[int] = []
    previous_was_space = True  # suppress a leading collapsed space
    for original_index, char in enumerate(text):
        folded = _normalize_char(char)
        if not folded:
            continue
        if folded == " ":
            if previous_was_space:
                continue
            previous_was_space = True
        else:
            previous_was_space = False
        for produced in folded:
            chars.append(produced)
            index_map.append(original_index)
    return "".join(chars), index_map


def normalize_text(text: str) -> str:
    """Normalise ``text`` for comparison without keeping an index map."""
    return normalize_with_map(text)[0]


def _normalized_excerpt(excerpt: str) -> tuple[str, int, int]:
    """Normalise an excerpt and drop its surrounding punctuation.

    Returns
    -------
    (core, leading_punctuation_count, trailing_punctuation_count)
        The normalised core text and how many punctuation characters were
        removed from each edge.  The counts let the located span be widened
        back over the original punctuation so the reported offsets still
        describe the excerpt the provider returned.
    """
    normalized = normalize_text(excerpt).strip()
    core = normalized.strip(_EDGE_PUNCTUATION)
    leading = len(normalized) - len(normalized.lstrip(_EDGE_PUNCTUATION))
    trailing = len(normalized) - len(normalized.rstrip(_EDGE_PUNCTUATION))
    return core.strip(), leading, trailing


# ---------------------------------------------------------------------------
# Exact and normalized matching
# ---------------------------------------------------------------------------

def _match_exact(transcript: str, excerpt: str) -> Optional[GroundingMatch]:
    index = transcript.find(excerpt)
    if index < 0:
        return None
    return GroundingMatch(
        match_type=MATCH_TYPE_EXACT,
        start=index,
        end=index + len(excerpt),
        score=1.0,
    )


def _match_normalized(
    transcript: str, excerpt: str
) -> Optional[GroundingMatch]:
    normalized_excerpt, leading_extra, trailing_extra = _normalized_excerpt(excerpt)
    if not normalized_excerpt:
        return None
    normalized_transcript, index_map = normalize_with_map(transcript)
    if not normalized_transcript:
        return None
    position = normalized_transcript.find(normalized_excerpt)
    if position < 0:
        return None
    end_position = position + len(normalized_excerpt) - 1
    if end_position >= len(index_map):
        return None
    start = index_map[position]
    end = index_map[end_position] + 1
    if start < 0 or end > len(transcript) or start >= end:
        return None
    # Widen the span back over the punctuation the excerpt carried, so the
    # reported offsets describe the excerpt the provider actually returned.
    # Whitespace is never absorbed: the span must not grow into a line break.
    while (
        leading_extra > 0
        and start > 0
        and transcript[start - 1] in _EDGE_PUNCT_NO_WS
    ):
        start -= 1
        leading_extra -= 1
    while (
        trailing_extra > 0
        and end < len(transcript)
        and transcript[end] in _EDGE_PUNCT_NO_WS
    ):
        end += 1
        trailing_extra -= 1
    return GroundingMatch(
        match_type=MATCH_TYPE_NORMALIZED,
        start=start,
        end=end,
        score=1.0,
    )


# ---------------------------------------------------------------------------
# Fuzzy matching
# ---------------------------------------------------------------------------

def _candidate_windows(transcript: str) -> list[tuple[int, int]]:
    """Return deterministic candidate spans: transcript lines and sentences.

    The windows are produced in transcript order and cover only non-empty
    line/sentence content, so the number of comparisons is linear in the
    number of transcript lines rather than quadratic in transcript length.
    """
    windows: list[tuple[int, int]] = []
    offset = 0
    for raw_line in transcript.splitlines(keepends=True):
        line_start = offset
        line_end = offset + len(raw_line)
        offset = line_end
        stripped = raw_line.strip()
        if not stripped:
            continue
        lead = len(raw_line) - len(raw_line.lstrip())
        content_start = line_start + lead
        content_end = content_start + len(stripped)
        windows.append((content_start, content_end))
        # Sentences inside the line, anchored by their actual offsets (not
        # str.find(), which maps every repeated sentence to its first copy).
        boundaries = [0] + [m.start() for m in _SENTENCE_SPLIT.finditer(stripped)] + [len(stripped)]
        for left, right in zip(boundaries[:-1], boundaries[1:], strict=True):
            sentence = stripped[left:right].strip()
            if not sentence:
                continue
            position = stripped.find(sentence, left, right)
            if position < 0:
                continue
            span = (content_start + position, content_start + position + len(sentence))
            if span != (content_start, content_end):
                windows.append(span)
    return windows


def _match_fuzzy(
    transcript: str,
    excerpt: str,
    threshold: float,
) -> Optional[GroundingMatch]:
    normalized_excerpt, _leading_extra, _trailing_extra = _normalized_excerpt(excerpt)
    if not normalized_excerpt:
        return None
    excerpt_length = len(normalized_excerpt)
    for start, end in _candidate_windows(transcript):
        candidate = normalize_text(transcript[start:end])
        if not candidate:
            continue
        # Cheap length gate first: a candidate wildly different in length
        # cannot reach the threshold.  This bounds the comparison work.
        ratio = len(candidate) / excerpt_length
        if ratio < 0.5 or ratio > 3.0:
            continue
        matcher = difflib.SequenceMatcher(
            None, normalized_excerpt, candidate, autojunk=False
        )
        if matcher.real_quick_ratio() < threshold:
            continue
        if matcher.quick_ratio() < threshold:
            continue
        score = matcher.ratio()
        if score < threshold:
            continue
        # First qualifying occurrence in transcript order wins (matches the
        # module's repeated-excerpt contract and detect_speaker()).
        return GroundingMatch(
            match_type=MATCH_TYPE_FUZZY,
            start=start,
            end=end,
            score=score,
        )
    return None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def locate_excerpt(
    transcript: str,
    excerpt: str,
    *,
    threshold: float = DEFAULT_FUZZY_THRESHOLD,
) -> Optional[GroundingMatch]:
    """Locate ``excerpt`` inside ``transcript``.

    Parameters
    ----------
    transcript:
        The original meeting transcript.
    excerpt:
        The model-provided excerpt to verify.
    threshold:
        Minimum similarity for a fuzzy match.  Values outside
        ``[MIN_FUZZY_THRESHOLD, MAX_FUZZY_THRESHOLD]`` are clamped to that
        range by the caller; this function treats an unusable value as the
        default.

    Returns
    -------
    GroundingMatch or None
        The located span, or ``None`` when the excerpt cannot be verified.
    """
    if not isinstance(transcript, str) or not isinstance(excerpt, str):
        return None
    if not transcript or not excerpt.strip():
        return None
    if not (MIN_FUZZY_THRESHOLD <= threshold <= MAX_FUZZY_THRESHOLD):
        threshold = DEFAULT_FUZZY_THRESHOLD

    exact = _match_exact(transcript, excerpt)
    if exact is not None:
        return exact

    normalized = _match_normalized(transcript, excerpt)
    if normalized is not None:
        return normalized

    return _match_fuzzy(transcript, excerpt, threshold)


def detect_speaker(transcript: str, start: int) -> Optional[str]:
    """Return the speaker label for the transcript line containing ``start``.

    The heuristic is intentionally minimal: when the line begins with
    ``Name: text`` the label is returned, otherwise ``None``.  This is not a
    transcript parser.  A candidate is only accepted when it is short, has no
    more than a few words, does not end in sentence punctuation, and every
    word starts with a capital letter — so a sentence fragment such as
    ``The payment gateway: is still unstable`` is not mistaken for a name.
    A transcript that uses lower-case speaker labels therefore yields no
    speaker rather than a guessed one.
    """
    if not isinstance(transcript, str) or start < 0 or start > len(transcript):
        return None
    line_start = transcript.rfind("\n", 0, start) + 1
    line_end = transcript.find("\n", start)
    if line_end < 0:
        line_end = len(transcript)
    line = transcript[line_start:line_end]
    match = _SPEAKER_PATTERN.match(line)
    if match is None:
        return None
    candidate = match.group(1).strip()
    if not candidate or len(candidate) > _MAX_SPEAKER_CHARS:
        return None
    words = candidate.split()
    if len(words) > _MAX_SPEAKER_WORDS:
        return None
    if candidate[-1] in ".!?":
        return None
    for word in words:
        if not word[:1].isupper():
            return None
    return candidate
