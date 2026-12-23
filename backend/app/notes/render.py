"""Turn stored speaker-aware notes into display text using the session's current speaker names.

Stored notes keep stable speaker keys (``{{remote-1}}`` tokens, ``owner_key``). Renaming a speaker therefore changes
what the notes show without another provider request, and the search index and exports use the same text.
"""
from __future__ import annotations
import re
from ..models import ActionItem, EvidenceStatement, Notes, SpeakerContribution

_TOKEN = re.compile(r"\{\{\s*([a-z0-9-]{1,20})\s*\}\}")
A_SPEAKER = "a speaker"


def fill(text: str, labels: dict[str, str]) -> str:
    return _TOKEN.sub(lambda m: labels.get(m.group(1), A_SPEAKER), text)


def render_notes(notes: Notes, labels: dict[str, str]) -> Notes:
    """Return a copy of `notes` with speaker tokens replaced by the current display names."""
    def statement(s: EvidenceStatement) -> EvidenceStatement:
        return s.model_copy(update={"text": fill(s.text, labels),
                                    "speakers": [labels[k] for k in s.speaker_keys if k in labels]})

    def action(a: ActionItem) -> ActionItem:
        owner, status = a.owner, a.owner_status
        if status == "speaker":
            owner = labels.get(a.owner_key or "")
            if owner is None:
                status = "needs_confirmation"  # the speaker no longer exists (merged or removed)
        elif status == "needs_confirmation":
            owner = labels.get(a.owner_key or "") if a.owner_key else None  # only a possible owner
        elif status == "unassigned":
            owner = None
        return a.model_copy(update={"task": fill(a.task, labels), "owner": owner, "owner_status": status})

    def contribution(c: SpeakerContribution) -> SpeakerContribution:
        return c.model_copy(update={"text": fill(c.text, labels), "speaker": labels.get(c.speaker_key, A_SPEAKER)})

    return notes.model_copy(update={
        "summary": [statement(s) for s in notes.summary],
        "decisions": [statement(d) for d in notes.decisions],
        "action_items": [action(a) for a in notes.action_items],
        "speaker_contributions": [contribution(c) for c in notes.speaker_contributions],
    })


def rewrite_key(notes: Notes, old: str, new: str) -> Notes:
    """Point every reference to speaker `old` at `new` (used when two speakers are merged)."""
    swap = lambda t: t.replace("{{" + old + "}}", "{{" + new + "}}")  # noqa: E731

    def keys(ks: list[str]) -> list[str]:
        out: list[str] = []
        for k in ks:
            k = new if k == old else k
            if k not in out:
                out.append(k)
        return out

    return notes.model_copy(update={
        "summary": [s.model_copy(update={"text": swap(s.text)}) for s in notes.summary],
        "decisions": [d.model_copy(update={"text": swap(d.text), "speaker_keys": keys(d.speaker_keys)}) for d in notes.decisions],
        "action_items": [a.model_copy(update={"task": swap(a.task), "owner_key": new if a.owner_key == old else a.owner_key})
                         for a in notes.action_items],
        "speaker_contributions": [c.model_copy(update={"text": swap(c.text), "speaker_key": new if c.speaker_key == old else c.speaker_key})
                                  for c in notes.speaker_contributions],
    })
