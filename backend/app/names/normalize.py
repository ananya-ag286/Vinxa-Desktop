"""Name and caption-text normalisation for meeting-name association (Phase 3.1). Pure functions, no I/O.

Handles Latin and Devanagari text, honorifics, platform annotations such as "(You)" or "(Guest)", generic labels,
OCR-like spelling noise and caption/transcript text comparison. Cross-script identity ("Rahul" vs "राहुल") is NOT
inferred: the same person written in two scripts counts as two names (documented limitation).
"""
from __future__ import annotations
import re
import unicodedata
from dataclasses import dataclass

_ZW = re.compile("[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
_BRACKETS = re.compile(r"[\(\[\{（【][^\)\]\}）】]{0,40}[\)\]\}）】]")
_SELF_WORDS = {"you", "me", "myself", "आप", "मैं", "मै"}
_TRAILING_APP = re.compile(r"\s+[-–—|]\s+(zoom|google meet|meet|microsoft teams|teams)\s*$", re.I)

HONORIFIC_PREFIXES = {"mr", "mrs", "ms", "miss", "mx", "dr", "prof", "professor", "sir", "madam", "maam", "shri", "sri", "smt",
                      "shrimati", "kumari", "adv", "ca", "er", "श्री", "श्रीमती", "सुश्री", "डॉ", "डॉक्टर", "प्रो"}
HONORIFIC_SUFFIXES = {"ji", "bhai", "bhaiya", "sahab", "saab", "sahib", "didi", "madam", "sir", "जी", "भाई", "साहब", "साहेब", "दीदी", "सर"}

_GENERIC = re.compile(
    r"^(guest|guests|unknown( speaker)?|speaker( \d+)?|participant( \d+)?|user( \d+)?|attendee( \d+)?|host|co ?host|presenter|"
    r"organi[sz]er|caller|someone|anonymous|unnamed|(meeting |conference |conf |board |training )?room( \w{1,3})?|zoom user|teams user|google meet user|"
    r"meet user|external( user)?|dial ?in|phone|telephone|mobile|laptop|desktop|tablet|android|iphone|ipad|"
    r"अतिथि|अज्ञात|मेहमान|होस्ट|प्रतिभागी|उपयोगकर्ता|अनाम)$", re.I)
_DEVICE = re.compile(r"(iphone|ipad|galaxy|pixel|android|desktop-|laptop-|-pc$|\bpc-\d|redmi|oneplus|realme|vivo|oppo)", re.I)
_PHONE = re.compile(r"\+?\d[\d\s\-().]{6,}")


@dataclass(frozen=True)
class CleanName:
    display: str          # as shown to the user, annotations removed
    key: str              # comparison key (honorifics, case, punctuation, nukta removed)
    is_self: bool = False  # the meeting application marked it as the user's own tile


def _nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", _ZW.sub("", s))


def clean_name(raw: str | None) -> CleanName | None:
    """A usable participant name, or None for empty, generic, device, phone or otherwise unusable labels."""
    if not raw:
        return None
    s = _nfkc(raw)
    notes = " ".join(m.group(0)[1:-1].casefold() for m in _BRACKETS.finditer(s))
    is_self = any(w in notes.replace(",", " ").split() or w == notes for w in _SELF_WORDS)
    s = _BRACKETS.sub(" ", s)
    s = _TRAILING_APP.sub("", s)
    s = " ".join(s.split()).strip(" -–—|:,.")
    if not s or len(s) < 2 or len(s) > 60:
        return None
    if not any(ch.isalpha() for ch in s) or "@" in s or "://" in s or "www." in s.lower():
        return None
    folded = " ".join(re.sub(r"[^\w\u0900-\u097f ]+", " ", s.casefold()).split())
    if _GENERIC.match(folded) or _PHONE.fullmatch(s.strip()) or (_DEVICE.search(s) and len(s.split()) <= 3):
        return None
    if sum(ch.isdigit() for ch in s) > len(s) // 3:
        return None
    key = name_key(s)
    return CleanName(s, key, is_self) if key else None


def name_key(display: str) -> str:
    """Comparison key. Case, punctuation, honorifics, nukta and zero-width characters do not matter."""
    s = unicodedata.normalize("NFD", _nfkc(display).casefold())
    s = s.replace("\u093c", "").replace("\u0901", "\u0902")             # nukta removed; chandrabindu ~ anusvara
    s = unicodedata.normalize("NFC", s)
    s = re.sub(r"[.\-'’`´\"_]+", " ", s)
    toks = [t for t in re.sub(r"[^\w\u0900-\u097f ]+", " ", s).split() if t]
    while len(toks) > 1 and toks[0] in HONORIFIC_PREFIXES:
        toks.pop(0)
    while len(toks) > 1 and toks[-1] in HONORIFIC_SUFFIXES:
        toks.pop()
    return " ".join(toks)


def edit_distance(a: str, b: str, cap: int = 3) -> int:
    """Levenshtein distance, stopping early above `cap`."""
    if a == b:
        return 0
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
        if min(cur) > cap:
            return cap + 1
        prev = cur
    return prev[-1]


def ocr_variant(a: str, b: str) -> bool:
    """True when two keys differ only by OCR-like noise: same token count, at most 2 character edits, long enough to be safe."""
    ta, tb = a.split(), b.split()
    if len(ta) != len(tb) or min(len(a), len(b)) < 5:
        return False
    return edit_distance(a, b, 2) <= 2


# ---------------------------------------------------------------- caption / transcript text
_STOP = {w for w in """
the a an and or but so if then of to in on at for with from by is are was were be been am do does did have has had not no yes it its
this that these those i you he she we they me my your our their what which who how when where why can could will would should just
also very okay ok well like about there here one
है हैं था थे थी का की के को में से पर और या तो भी कि यह वह हम आप मैं नहीं हाँ जी एक
hai hain tha the thi ka ki ke ko mein se par aur ya toh to bhi ke ki yeh woh hum aap main nahi haan
""".split()}
_DEV_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def text_tokens(s: str) -> list[str]:
    """Normalised content tokens: case-folded, punctuation and nukta removed, Devanagari digits mapped, short and common words dropped."""
    t = unicodedata.normalize("NFD", _nfkc(s).casefold())
    t = t.replace("\u093c", "").replace("\u0901", "\u0902")
    t = unicodedata.normalize("NFC", t).translate(_DEV_DIGITS)
    toks = re.sub(r"[^\w\u0900-\u097f]+", " ", t).split()
    return [w for w in toks if len(w) > 2 and w not in _STOP]


def _token_close(a: str, b: str) -> bool:
    if a == b:
        return True
    n = min(len(a), len(b))
    if n < 4 or abs(len(a) - len(b)) > 2:
        return False
    return edit_distance(a, b, 2) <= (1 if n <= 6 else 2)


def shared_tokens(a: list[str], b: list[str]) -> int:
    """Number of tokens of `a` matched (one-to-one, exact first, then close spellings) by tokens of `b`."""
    rest = list(b)
    hits, leftover = 0, []
    for w in a:
        if w in rest:
            rest.remove(w)
            hits += 1
        else:
            leftover.append(w)
    for w in leftover:
        for i, v in enumerate(rest):
            if _token_close(w, v):
                del rest[i]
                hits += 1
                break
    return hits


def text_similarity(caption: list[str], transcript: list[str]) -> tuple[float, int]:
    """(score, shared tokens). The score is the larger share of either text found in the other, so a caption that covers
    only part of a phrase, or a phrase split into several captions, still matches. Nothing is guessed from very short texts."""
    if not caption or not transcript:
        return 0.0, 0
    shared = shared_tokens(caption, transcript)
    return max(shared / len(caption), shared / len(transcript)), shared
