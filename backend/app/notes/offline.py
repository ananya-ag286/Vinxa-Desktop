"""Basic offline notes (Phase 2): extractive key points plus explicit-cue decisions and action items. No model, no network.

This is NOT AI-written: key points are the most central transcript lines (TF-IDF PageRank), decisions and action items are lines
that contain explicit cues ("we decided", "I will ... by Friday", Hindi/Hinglish equivalents). Every item cites its line, owners
are only set for first-person commitments by an identified speaker, and everything else is "Unassigned".
"""
from __future__ import annotations
import re
from collections import Counter

import numpy as np

from ..models import ActionItem, EvidenceStatement, Notes, Segment, SpeakerContribution
from ..storage.repository import utc_now
from .speaker_notes import is_speaker_aware, speaker_key_of

PROVIDER = "Local offline notes (rules, not AI)"
MODEL = "extractive-rules-1"
MAX_KEY_POINTS = 6
MAX_CONTRIBUTIONS = 2
_DAYS = (r"(monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow|tonight|today|next week|next month|end of (?:the )?(?:day|week|month)|"
         r"by \w+day|कल|परसों|आज|सोमवार|मंगलवार|बुधवार|गुरुवार|शुक्रवार|शनिवार|रविवार|अगले हफ्ते|अगले सप्ताह|kal|parson|agle hafte|somvar|mangalvar|budhvar|guruvar|shukravar)")
DUE = re.compile(_DAYS, re.I)
DECISION = re.compile(r"\b(we (?:have )?decided|we(?:'ll| will) go with|let'?s go with|we agreed|the decision is|it'?s settled|that'?s agreed|"
                      r"tay (?:kiya|hua)|final hai|faisla)\b|तय (?:किया|हुआ)|फैसला|निर्णय", re.I)
FIRST_PERSON = re.compile(r"\b(i(?:'ll| will| am going to)|i'?m going to|let me|main .{0,30}(?:karunga|karungi|kar dunga|kar dungi|bhej dunga|bhej dungi))\b|"
                          r"मैं .{0,30}(?:करूँगा|करूंगी|करूंगा|करूँगी|भेज दूँगा|भेज दूंगा|भेज दूँगी|भेज दूंगी)", re.I)
OTHER_ACTION = re.compile(r"\b(we need to|you need to|someone (?:should|needs to|has to)|can you|could you|please (?:send|check|make|update|prepare|share)|"
                          r"(?:aap|tum) .{0,25}(?:kar dena|bhej dena|kar dijiye|bhej dijiye))\b|आप .{0,25}(?:कर दीजिए|भेज दीजिए|कर दें)|कर दीजिए|भेज दीजिए", re.I)
HEDGE = re.compile(r"\b(maybe|might|perhaps|probably|possibly|i think|i guess|try to|trying to|hopefully|if (?:i|we) can|should be able|"
                   r"shayad|koshish|agar ho saka)\b|शायद|कोशिश", re.I)
CONDITIONAL = re.compile(r"\b(if we|unless|should we|did we|have we|whether we|once we)\b", re.I)
FILLER = re.compile(r"^(um+|uh+|yeah|okay|ok|right|mm+|so|and|but|yes|no)\b[\s,.]*$", re.I)


def _tokens(s: str) -> list[str]:
    return re.findall(r"[\w\u0900-\u097f']+", s.lower())


def _central(segs: list[Segment], k: int) -> list[Segment]:
    docs = [_tokens(s.text) for s in segs]
    keep = [i for i, d in enumerate(docs) if len(d) >= 6 and not FILLER.match(segs[i].text)]
    if len(keep) <= k:
        return [segs[i] for i in keep] or [s for s in segs if len(_tokens(s.text)) >= 3][:k]
    vocab = {w: j for j, w in enumerate(sorted({w for i in keep for w in docs[i]}))}
    df = Counter(w for i in keep for w in set(docs[i]))
    X = np.zeros((len(keep), len(vocab)), dtype=np.float32)
    for r, i in enumerate(keep):
        for w, c in Counter(docs[i]).items():
            X[r, vocab[w]] = (1 + np.log(c)) * np.log(len(keep) / df[w] + 1)
    X /= np.linalg.norm(X, axis=1, keepdims=True) + 1e-9
    S = X @ X.T
    np.fill_diagonal(S, 0)
    S[S < 0.1] = 0
    P = S / (S.sum(1, keepdims=True) + 1e-9)
    rank = np.ones(len(keep)) / len(keep)
    for _ in range(30):
        rank = 0.15 / len(keep) + 0.85 * P.T @ rank
    return [segs[keep[i]] for i in sorted(np.argsort(-rank)[:k])]


def _clean_line(text: str) -> str:
    return " ".join(text.split())


def build_offline_notes(segments: list[Segment]) -> Notes:
    """Basic extractive notes. Nothing here is generated: every statement is a transcript line (or a speaker's central line)
    and cites its segment id. Ownership is only set for a first-person commitment by an identified speaker; hedged or
    unattributed commitments are "needs confirmation"; everything else is "unassigned". Deadlines are only the day words
    found in the same line."""
    segs = sorted(segments, key=lambda s: (s.start_ms, s.id))
    summary = [EvidenceStatement(text=s.text[:600], evidence_segment_ids=[s.id]) for s in _central(segs, MAX_KEY_POINTS)]
    aware = is_speaker_aware(segs, True)           # identified remote speakers exist: use the speaker-aware layout
    contributions: list[SpeakerContribution] = []
    if aware:
        by_key: dict[str, list[Segment]] = {}
        for s in segs:
            by_key.setdefault(speaker_key_of(s), []).append(s)
        for key in sorted(by_key, key=lambda k: (k != "you", k)):
            if not (key == "you" or key.startswith("remote-")):
                continue                            # unidentified voices get no summarised contribution
            picks = _central(by_key[key], MAX_CONTRIBUTIONS) if len(by_key[key]) >= 2 else []
            for s in picks:
                if len(_tokens(s.text)) >= 6 and not FILLER.match(s.text):
                    contributions.append(SpeakerContribution(speaker_key=key, text=_clean_line(s.text)[:600], evidence_segment_ids=[s.id]))
    decisions: list[EvidenceStatement] = []
    actions: list[ActionItem] = []
    for s in segs:
        text = _clean_line(s.text)
        if len(_tokens(text)) < 4:
            continue
        key = speaker_key_of(s)
        identified = key == "you" or key.startswith("remote-")
        question = text.rstrip().endswith("?")
        if DECISION.search(text) and not question and not CONDITIONAL.search(text):
            decisions.append(EvidenceStatement(text=text[:600], evidence_segment_ids=[s.id], speaker_keys=[key] if identified else []))
        first = FIRST_PERSON.search(text)
        if first or OTHER_ACTION.search(text):
            m = DUE.search(text)
            hedged = bool(HEDGE.search(text))
            if first and identified and not hedged:
                status, owner_key = "speaker", key
            elif first:                              # someone committed, but who (or how firmly) is not established
                status, owner_key = "needs_confirmation", (key if identified else None)
            else:
                status, owner_key = "unassigned", None
            actions.append(ActionItem(task=text[:400], due_date_text=m.group(0)[:80] if m else None, evidence_segment_ids=[s.id],
                                      owner_status=status, owner_key=owner_key))
    return Notes(provider=PROVIDER, model=MODEL, generated_at=utc_now(), summary=summary[:25], decisions=decisions[:25],
                 action_items=actions[:25], speaker_aware=aware, speaker_contributions=contributions[:20])
