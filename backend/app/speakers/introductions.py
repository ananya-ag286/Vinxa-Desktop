"""Introduction-based speaker name suggestions (Phase 1.2 Step E).

Pure local text rules over the saved transcript: no network, no model, no voiceprint, nothing carried between
meetings. A suggestion is made only when a remote speaker says an explicit self-introduction in a single, single-voice
phrase ("my name is Priya", "main Ananya hoon"). The result is only a suggestion; the user accepts, edits or dismisses it.
A name merely mentioned by someone ("Priya will send it", "Hi Rahul") is never an introduction.
"""
from __future__ import annotations
import re
from dataclasses import dataclass, field
from ..models import Segment, SessionSpeaker

# Words that follow "I am ..." / "main ... hoon" without being names. Compared case-insensitively.
_STOP = {w for w in """
a an the and or but so if then yes no ok okay fine good great sorry here there ready back done sure not just glad happy
excited busy late early new still also going trying calling joining speaking listening talking sharing looking thinking
hoping planning leaving muted unmuted audible lost blank tired free available online offline present absent interested
curious confused worried wondering afraid thanks thank please again everyone all team folks guys sir madam maam mam boss
hi hello hey from with in on at to of for by monday tuesday wednesday thursday friday saturday sunday january february
march april may june july august september october november december google meet zoom teams today tomorrow yesterday
theek thik yahan yaha wahan abhi bhi bahut sab kal aaj nahi nahin kuch aap tum ghar office taiyaar tayyar hazir khush
pareshan bimaar thaka thakaa bol bata dekh kar samajh soch sun gaya gayi aa ja jaa raha rahi rahe sakta sakti hai hoon hun hu ho hain naam mera meri mere main mai
""".split()}
_STOP_DEV = {"ठीक", "यहाँ", "यहां", "अभी", "बिज़ी", "बिजी", "तैयार", "नहीं", "नही", "आप", "हम", "सब", "कल", "आज", "है", "हूँ", "हूं",
             "हैं", "नाम", "मेरा", "मैं", "भी", "बहुत", "कुछ", "घर", "ऑफिस", "खुश", "परेशान", "हाज़िर", "हाजिर"}

_T = r"[^\W\d_][\w'’\-]*"           # one Latin-script word (letters, apostrophes, hyphens)
_NAME = rf"(?P<n1>{_T})(?:\s+(?P<n2>{_T}))?"
_D = r"[\u0900-\u097F]{2,25}"       # one Devanagari word
_NAME_DEV = rf"(?P<n1>{_D})(?:\s+(?P<n2>{_D}))?"

# (pattern, may_be_lowercase). Lowercase names are accepted only after an explicit "name" cue, because Hindi and
# English words such as "ready" or "yahan" follow the other cues.
# "main X hoon": a lowercase name ("main ananya hoon", common in Hinglish speech-to-text) is accepted only as ONE word that is not a
# stop word; "main ready hoon", "main aa gaya hoon" and similar stay rejected.
_MAIN_HOON = re.compile(rf"(?i:\bm(?:ain|ai|ein)\s+){_NAME}(?i:\s+(?:hoon|hun|hu|hoo)\b)")
_PATTERNS: list[tuple[re.Pattern[str], bool, bool]] = [
    (re.compile(rf"(?i:\bmy name(?:'s|’s| is)\s+){_NAME}"), True, False),
    (re.compile(rf"(?i:\b(?:i am|i'm|i’m|im)\s+){_NAME}"), False, False),
    (re.compile(rf"(?i:\bthis is\s+){_NAME}(?i:\s+(?:here|speaking|calling)\b)"), False, False),
    (re.compile(rf"(?i:\bmyself\s+){_NAME}"), False, False),
    (re.compile(rf"(?i:\b(?:you can )?call me\s+){_NAME}"), False, False),
    (re.compile(rf"(?i:\bmera naam\s+){_NAME}(?i:\s+hai\b)?"), True, False),
    (_MAIN_HOON, True, False),
    (re.compile(rf"(?i:\bmujhe\s+){_NAME}(?i:\s+kehte\s+hain\b)"), True, False),
    (re.compile(rf"मेरा नाम\s+{_NAME_DEV}(?:\s+है)?"), True, True),
    (re.compile(rf"मैं\s+{_NAME_DEV}\s+(?:हूँ|हूं|हु)"), True, True),
    (re.compile(rf"मुझे\s+{_NAME_DEV}\s+कहते\s+हैं"), True, True),
]
MAX_PHRASE_WORDS = 40


def _is_stop(token: str, dev: bool) -> bool:
    return token in _STOP_DEV if dev else token.casefold() in _STOP


def _name_from(m: re.Match[str], lower_ok: bool, dev: bool) -> str | None:
    n1, n2 = m.group("n1"), m.group("n2")
    if m.re is _MAIN_HOON and not n1[0].isupper() and (n2 or len(n1) < 3):
        return None
    if not dev and not n1[0].isupper() and not lower_ok:
        return None
    if _is_stop(n1, dev) or len(n1) < 2:
        return None
    parts = [n1]
    if n2 and not _is_stop(n2, dev) and (dev or n2[0].isupper()):
        parts.append(n2)
    name = " ".join(parts)
    return name if dev else " ".join(p[0].upper() + p[1:] for p in name.split())


def find_names(text: str) -> list[str]:
    """Every distinct name introduced in `text` (normally zero or one)."""
    if "?" in text or len(text.split()) > MAX_PHRASE_WORDS:
        return []
    hits: list[tuple[int, str]] = []
    for pattern, lower_ok, dev in _PATTERNS:
        for m in pattern.finditer(text):
            name = _name_from(m, lower_ok, dev)
            if name:
                hits.append((m.start(), name))
    found: list[str] = []
    for _, name in sorted(hits):                       # in the order spoken
        if name.casefold() not in {f.casefold() for f in found}:
            found.append(name)
    return found


def extract_name(text: str) -> str | None:
    """The introduced name, or None when there is none or the phrase is ambiguous (two different names)."""
    names = find_names(text)
    return names[0] if len(names) == 1 else None


@dataclass
class Suggestion:
    segment_id: str                   # earliest supporting phrase; also the id used to accept or dismiss
    speaker_key: str
    speaker: str                      # current display text of the speaker
    name: str                         # "" for a conflict
    phrase: str
    start_ms: int
    status: str                       # "suggested" | "conflict"
    names: list[str] = field(default_factory=list)
    candidates: list[tuple[str, str]] = field(default_factory=list)  # (segment_id, name_key); not sent to the UI

    def public(self) -> dict:
        return {"segment_id": self.segment_id, "speaker_key": self.speaker_key, "speaker": self.speaker, "name": self.name,
                "phrase": self.phrase, "start_ms": self.start_ms, "status": self.status, "names": self.names}


_REMOTE = re.compile(r"^remote-\d{1,3}$")


def name_key(name: str) -> str:
    return " ".join(name.split()).casefold()


def suggest(segments: list[Segment], speakers: list[SessionSpeaker], dismissed: set[tuple[str, str]]) -> list[Suggestion]:
    """Name suggestions for a saved session, derived from the current transcript and speaker assignments."""
    rows = {s.speaker_key: s for s in speakers}
    shown = {k: (s.display_name if s.name_confirmed and s.display_name else s.label) for k, s in rows.items()}
    taken = {name_key(shown[k]) for k, s in rows.items() if s.name_confirmed and s.display_name}
    per_speaker: dict[str, list[tuple[Segment, str]]] = {}
    for seg in segments:
        key = seg.speaker_key or ""
        if seg.source != "system" or not _REMOTE.match(key) or seg.speaker_change or key not in rows:
            continue                                       # only single-voice phrases of numbered remote speakers
        if rows[key].name_confirmed:
            continue                                       # a confirmed name is never overwritten
        name = extract_name(seg.text)
        if name and (seg.id, name_key(name)) not in dismissed:
            per_speaker.setdefault(key, []).append((seg, name))
    # The same name introduced by two different speakers is ambiguous for both.
    speakers_by_name: dict[str, set[str]] = {}
    for key, items in per_speaker.items():
        for _, name in items:
            speakers_by_name.setdefault(name_key(name), set()).add(key)
    out: list[Suggestion] = []
    for key, items in per_speaker.items():
        names: list[str] = []
        for _, n in items:
            if n.casefold() not in {x.casefold() for x in names}:
                names.append(n)
        first_seg, first_name = items[0]
        cands = [(s.id, name_key(n)) for s, n in items]
        shared = any(len(speakers_by_name[name_key(n)]) > 1 for n in names)
        if len(names) > 1 or shared:
            out.append(Suggestion(first_seg.id, key, shown[key], "", first_seg.text, first_seg.start_ms, "conflict", names, cands))
        elif name_key(first_name) in taken:
            continue                                       # already the name of another speaker; merging is the user's call
        else:
            out.append(Suggestion(first_seg.id, key, shown[key], first_name, first_seg.text, first_seg.start_ms, "suggested",
                                  names, cands))
    out.sort(key=lambda s: s.start_ms)
    return out
