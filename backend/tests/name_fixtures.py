"""Synthetic meetings for the speaker-name association engine (tests and bench/names/sim_engine.py). No real audio, screens,
meetings or personal data: invented names and random word sequences. All noise levels are ASSUMPTIONS, not measurements of
any meeting application."""
from __future__ import annotations
from dataclasses import dataclass, field
import numpy as np

from app.names.engine import Turn
from app.names.reader import Observation

EN_WORDS = """budget release schedule customer backend frontend deploy testing review meeting design database server module
feature roadmap priority deadline quarter report invoice contract vendor pricing estimate sprint ticket bug fix patch merge branch
document slides presentation mockup prototype analytics dashboard metrics launch rollout migration security audit compliance
training onboarding support feedback survey interview budget forecast revenue margin supplier delivery shipment warehouse""".split()
HI_WORDS = """बजट रिलीज़ ग्राहक सर्वर डेटाबेस परीक्षण समीक्षा बैठक योजना समयसीमा रिपोर्ट अनुबंध कीमत अनुमान दस्तावेज़ प्रस्तुति
विश्लेषण प्रशिक्षण समर्थन सुझाव सर्वेक्षण साक्षात्कार पूर्वानुमान आपूर्ति वितरण भंडार काम कल आज सप्ताह महीना टीम परियोजना""".split()
LATIN_NAMES = ["Rahul Sharma", "Priya Nair", "Ananya Gupta", "Karan Mehta", "Meera Iyer", "Dev Patel", "Sandeep Kumar", "Sandip Kumar"]
DEVA_NAMES = ["राहुल शर्मा", "प्रिया नायर", "अनन्या गुप्ता", "करण मेहता", "मीरा अय्यर", "देव पटेल"]


@dataclass
class Scenario:
    name: str = "baseline"
    n: int = 4
    minutes: float = 20.0
    lang: str = "en"                      # "en" | "hi" | "mixed"
    names: str = "latin"                  # "latin" | "devanagari"
    captions: bool = True                 # the application shows captions with names
    indicator: bool = False               # a speaking heartbeat signal exists
    ours_wer: float = 0.12                # our transcript's word error rate against the true sentence
    caption_wer: float = 0.20             # the platform captions' word error rate
    ocr_name_err: float = 0.0             # chance that a name is misspelt in an observation
    caption_miss: float = 0.1             # chance a caption line is not seen at all
    delay_max_s: float = 3.0              # observation delivery delay (out-of-order arrival)
    unk: float = 0.07                     # chance a turn gets an Unknown/mixed voice label
    wrong: float = 0.05                   # chance a turn is given the wrong voice cluster
    overlap: float = 0.08                 # fraction of turns that overlap the previous speaker
    hidden: tuple[int, ...] = ()          # speakers whose identity is hidden ("Guest")
    dup: bool = False                     # speakers 0 and 1 show the same name
    dup_flagged: bool = True              # the reader reports the duplicate (False: it cannot tell)
    reports_duplicates: bool = True       # the reader sees the participant list and states how many tiles show each name (False: unknown)
    similar: bool = False                 # speakers 0 and 1 have look-alike names
    pin: float = 0.0                      # share of indicator time stuck on speaker 0
    ind_miss: float = 0.2
    ind_false: float = 0.08
    split: bool = False
    quiet_dup: bool = False               # speaker 1 (a duplicate-name participant) talks only about 4% of the time


@dataclass
class Meeting:
    turns: list[Turn]
    observations: list[tuple[float, Observation]]      # (arrival time s, observation)
    truth: dict[str, str]                              # cluster key -> true display name (None for hidden)
    first_turn_ms: dict[str, int]
    duration_ms: int
    scenario: Scenario
    label_of: dict[str, str] = field(default_factory=dict)
    extra_truth: dict[str, str] = field(default_factory=dict)   # clusters that exist only because a voice was split (they still belong to one person)


def _words(rng, lang):
    pool = EN_WORDS if lang == "en" else HI_WORDS if lang == "hi" else EN_WORDS + HI_WORDS
    return list(rng.choice(pool, size=int(rng.integers(7, 17))))


def _noisy(rng, words, wer):
    out = []
    for w in words:
        r = rng.random()
        if r < wer * 0.4:
            continue                                        # deletion
        if r < wer * 0.8 and len(w) > 3:
            i = int(rng.integers(1, len(w) - 1))
            out.append(w[:i] + w[i + 1:])                   # a character lost
        elif r < wer:
            out.append(str(rng.choice(EN_WORDS)))           # substitution
        else:
            out.append(w)
    return out


def _dups(scn: Scenario, who: int):
    """What the reader says about how many tiles show this participant name: None = it cannot tell (not the same as 1)."""
    if not scn.reports_duplicates or (scn.dup and not scn.dup_flagged):
        return None
    return 2 if (scn.dup and who in (0, 1)) else 1


def _ocr(rng, name, p):
    if p <= 0 or rng.random() >= p or len(name) < 4:
        return name
    i = int(rng.integers(1, len(name) - 1))
    return name[:i] + name[i + 1:] if rng.random() < 0.5 else name[:i] + "'" + name[i + 1:]


def build(scn: Scenario, seed: int) -> Meeting:
    rng = np.random.default_rng(seed)
    pool = list(DEVA_NAMES if scn.names == "devanagari" else LATIN_NAMES)
    names = pool[: scn.n]
    if scn.similar:
        names[0], names[1] = "Sandeep Kumar", "Sandip Kumar"
    if scn.dup:
        names[1] = names[0]
    perm = rng.permutation(scn.n)
    key_of = {s: f"remote-{int(perm[s]) + 1}" for s in range(scn.n)}
    shown = [("Guest" if s in scn.hidden else names[s]) for s in range(scn.n)]
    weights = rng.dirichlet(np.ones(scn.n) * 2)
    if scn.quiet_dup:
        weights[1] = 0.04
        weights = weights / weights.sum()
    turns: list[Turn] = []
    obs: list[tuple[float, Observation]] = []
    truth: dict[str, str] = {}
    extra_truth: dict[str, str] = {}
    first: dict[str, int] = {}
    seq = 0
    t, last_end, last_spk, uid = 3.0, 0.0, -1, 0
    end_s = scn.minutes * 60
    ind_t: list[tuple[float, int]] = []                        # (time, true speaker) segments for the indicator
    while t < end_s:
        s = int(rng.choice(scn.n, p=weights))
        bursts = int(rng.integers(1, 4))
        start = t
        if rng.random() < scn.overlap and last_spk >= 0 and s != last_spk:
            start = max(0.0, last_end - rng.uniform(0.8, 2.5))   # talks over the previous speaker
        for _ in range(bursts):
            words = _words(rng, scn.lang)
            dur = max(1.5, len(words) * rng.uniform(0.32, 0.5))
            a, b = start, start + dur
            r = rng.random()
            if r < scn.unk:
                key, reliable = key_of[s], False
            elif r < scn.unk + scn.wrong:
                key, reliable = f"remote-{int(rng.integers(1, scn.n + 1))}", True
            else:
                key, reliable = key_of[s], True
            if scn.split and key == key_of[0] and rng.random() < 0.5:
                key = f"remote-{scn.n + 1}"
                extra_truth[key] = names[s]
            uid += 1
            turns.append(Turn(f"s{uid}", key, int(a * 1000), int(b * 1000), " ".join(_noisy(rng, words, scn.ours_wer)), reliable))
            first.setdefault(key_of[s], int(a * 1000))
            truth[key_of[s]] = names[s] if s not in scn.hidden else ""
            ind_t.append((a, s))
            if scn.captions and s not in scn.hidden:
                cap_words = _noisy(rng, words, scn.caption_wer)
                steps = max(1, int(dur / 1.1))
                for k in range(1, steps + 2):
                    when = a + min(k * 1.1, dur + 0.8)
                    if rng.random() < scn.caption_miss:
                        continue
                    part = cap_words[: max(3, int(len(cap_words) * min(1.0, k / (steps + 0.5))))]
                    seq += 1
                    name = _ocr(rng, shown[s], scn.ocr_name_err)
                    arrival = when + rng.uniform(0.0, scn.delay_max_s)
                    obs.append((arrival, Observation(name, "caption", " ".join(part), int(when * 1000),
                                                     participant_id=f"p{s}" if not (scn.dup and not scn.dup_flagged) else None,
                                                     duplicates=_dups(scn, s), seq=seq)))
            last_end, last_spk = b, s
            start = b + rng.uniform(0.4, 1.2)
        t = max(t, last_end) + rng.uniform(0.5, 2.5)
    if scn.indicator:
        lag = rng.uniform(0.3, 1.0)
        grid = np.arange(0, end_s + 5, 0.5)
        active = np.full(len(grid), -1)
        for (a, s), turn in zip(ind_t, turns):
            b = turn.end_ms / 1000
            active[(grid >= a) & (grid < b)] = s
        for i, g in enumerate(grid):
            j = int(np.searchsorted(grid, g - lag))
            s = active[max(j, 0)]
            if s < 0 or s in scn.hidden or rng.random() < scn.ind_miss:
                continue
            who = s
            if rng.random() < scn.ind_false:
                who = int(rng.integers(scn.n))
            if scn.pin and rng.random() < scn.pin:
                who = 0
            seq += 1
            obs.append((float(g) + rng.uniform(0.0, 0.6), Observation(shown[who], "speaking", None, int(g * 1000),
                                                                      participant_id=(f"p{who}" if not (scn.dup and not scn.dup_flagged) else None), seq=seq,
                                                                      duplicates=_dups(scn, who))))
    obs.sort(key=lambda x: x[0])
    return Meeting(turns, obs, truth, first, int(end_s * 1000), scn, extra_truth=extra_truth)


def _dup_keys(m: Meeting) -> set[str]:
    from app.names.normalize import clean_name
    ks = [clean_name(n).key for n in m.truth.values() if clean_name(n)]
    return {k for k in ks if ks.count(k) > 1}


def is_wrong(m: Meeting, key: str, name: str) -> bool:
    """A suggestion is wrong when the cluster's true name differs, or when the name belongs to more than one participant (ambiguous)."""
    from app.names.normalize import clean_name
    g, tk = clean_name(name), clean_name(m.truth.get(key) or m.extra_truth.get(key, ""))
    return g is None or tk is None or g.key != tk.key or tk.key in _dup_keys(m)


def simulate(m: Meeting, policy, step_s: float = 10.0, label_delay_s: float = 1.5, with_final: bool = False, with_exposure: bool = False):
    """Replay a meeting through the real engine. Returns {cluster key: (suggested name, session ms of the first suggestion)}.
    with_final adds what the user is left with at the end; with_exposure adds (seconds during which at least one WRONG suggestion
    was visible, number of withdrawals) measured over the whole meeting, not just at its end."""
    from app.names.engine import NameEngine
    eng = NameEngine(policy)
    out: dict[str, tuple[str, int]] = {}
    final: dict[str, tuple[str, int]] = {}
    exposure, withdrawn = 0.0, 0
    i, t = 0, step_s
    ordered = sorted(m.turns, key=lambda x: x.end_ms)
    while t <= m.duration_ms / 1000 + 30:
        while i < len(m.observations) and m.observations[i][0] <= t:
            eng.observe(m.observations[i][1])
            i += 1
        known = [x for x in ordered if x.end_ms / 1000 + label_delay_s <= t]
        res = eng.evaluate(int(t * 1000), known)
        final = {s.speaker_key: (s.name, int(t * 1000)) for s in res.suggestions}      # what the user sees at the end
        withdrawn += len(res.withdrawn)
        if any(is_wrong(m, s.speaker_key, s.name) for s in res.suggestions):
            exposure += step_s
        for s in res.suggestions:
            out.setdefault(s.speaker_key, (s.name, int(t * 1000)))
        t += step_s
    if with_exposure:
        return out, final, exposure, withdrawn
    return (out, final) if with_final else out


def score(m: Meeting, got: dict[str, tuple[str, int]]):
    """(correct, wrong, withheld, latencies_from_meeting_start_s, latencies_from_first_speech_s) over the real speakers."""
    from app.names.normalize import clean_name
    correct = wrong = withheld = 0
    lat, lat_first = [], []
    dup = {k for k in (clean_name(n).key for n in m.truth.values() if clean_name(n)) if sum(1 for n in m.truth.values() if clean_name(n) and clean_name(n).key == k) > 1}
    for key, name in m.truth.items():
        if key in got:
            g = clean_name(got[key][0])
            tk = clean_name(name)
            if tk is not None and g is not None and g.key == tk.key and tk.key not in dup:
                correct += 1
                lat.append(got[key][1] / 1000)
                lat_first.append((got[key][1] - m.first_turn_ms.get(key, 0)) / 1000)
            else:
                wrong += 1
        else:
            withheld += 1
    return correct, wrong, withheld, lat, lat_first