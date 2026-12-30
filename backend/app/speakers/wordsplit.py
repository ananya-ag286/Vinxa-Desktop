"""Experimental word-level speaker attribution (offline mode only, off by default).

Whisper gives a start time for every word. When the speaker labeller finds exactly one reliable change of voice inside a
phrase (SplitPlan), the phrase is cut at the nearest word boundary into two lines. Nothing is rewritten: the two texts
are the original words, punctuation and order, and joining them reproduces the original phrase exactly. Any doubt keeps
the whole phrase with its "mixed speakers" marker. Overlapping speech is not separated.
"""
from __future__ import annotations
from dataclasses import dataclass

from ..transcription.base import Word

MIN_WORDS = 3            # each part keeps at least this many words
MIN_PART_MS = 1000       # and at least this much speech
SNAP_MAX_MS = 700        # the estimated change must be this close to a word start


@dataclass(frozen=True)
class WordSplit:
    first_text: str
    second_text: str
    split_ms: int        # session time where the first line ends and the second begins


def _norm(s: str) -> str:
    return " ".join(s.split())


def _join(words) -> str:
    """Word tokens carry their own leading space (Whisper), so concatenation restores the phrase."""
    return _norm("".join(w.text for w in words))


def split_at_change(text: str, words: tuple[Word, ...] | list[Word], offset_ms: int, start_ms: int, end_ms: int,
                    switch_ms: int) -> WordSplit | None:
    """Cut `text` at the word boundary nearest to `switch_ms` (session time), or return None when that is not safe.

    `words` use stream-relative seconds; `offset_ms` converts them to session time (the same conversion as the segment)."""
    n = len(words)
    if n < 2 * MIN_WORDS:
        return None
    if _join(words) != _norm(text):
        return None          # the word list does not reproduce the phrase exactly: never split on guesses
    starts = [offset_ms + int(w.start_s * 1000) for w in words]
    ends = [offset_ms + int(w.end_s * 1000) for w in words]
    best: int | None = None
    for k in range(MIN_WORDS, n - MIN_WORDS + 1):
        if starts[k] - start_ms < MIN_PART_MS or end_ms - starts[k] < MIN_PART_MS:
            continue
        if best is None or abs(starts[k] - switch_ms) < abs(starts[best] - switch_ms):
            best = k
    if best is None or abs(starts[best] - switch_ms) > SNAP_MAX_MS:
        return None
    first, second = _join(words[:best]), _join(words[best:])
    if not first or not second or _norm(first + " " + second) != _norm(text):
        return None
    split_ms = max(start_ms + 1, min(end_ms - 1, (ends[best - 1] + starts[best]) // 2))
    return WordSplit(first, second, split_ms)
