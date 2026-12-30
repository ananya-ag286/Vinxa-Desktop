"""Speaker-name association engine (Phase 3.1): pure, session-scoped, no I/O, no OS access.

It combines (a) the voice clusters Vinxa already makes (`Turn`: a transcript segment with its CAM++ speaker key and text) with
(b) what a meeting-window reader saw (`Observation`: a participant name, usually with caption text) and only ever answers
"this cluster may be this person". A visible name alone is never evidence: a name is suggested for a cluster only after
repeated, independent, time-aligned evidence that agrees from both directions (cluster -> name and name -> cluster).

Evidence
- text: a caption line whose words match the transcript of exactly one turn (Latin or Devanagari, tolerant to spelling and
  recognition errors). One independent utterance counts once, weighted by match quality.
- timing: "speaking" heartbeats that cover a turn exclusively (no other name active), shifted by an estimated display lag.
Decision (policy "adaptive"; "timing_only" and "text_fixed" exist so the trade-offs can be measured)
- tier A, fast: >= 2 strong text matches from independent utterances at least 8 s apart, no contradicting evidence at all;
- tier B, standard: >= 3 evidence units, purity and reverse purity >= 0.90;
- tier C, slow: >= 4 units, >= 15 s of evidence mass, purity and reverse purity >= 0.80;
- always: the same pair at two evaluations >= 5 s apart, one-to-one, no duplicate or generic or self name, no confirmed name
  touched, cluster not overlapped or mixed. Names that are easy to confuse with another name need tier A or B.
Raw caption text is dropped after at most `retain_ms`; only per-turn aggregates are kept.
"""
from __future__ import annotations
import bisect
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from typing import Collection, Mapping, Sequence

from .normalize import clean_name, ocr_variant, text_similarity, text_tokens
from .reader import MAX_NAME_CHARS, MAX_TEXT_CHARS, Observation


@dataclass(frozen=True)
class Turn:
    segment_id: str
    key: str                  # "remote-N", or "you" for the microphone
    start_ms: int
    end_ms: int
    text: str = ""
    reliable: bool = True     # False for Unknown, pending and mixed-speaker phrases: never used as evidence


@dataclass(frozen=True)
class Policy:
    name: str = "adaptive"            # "adaptive" | "text_fixed" | "timing_only"
    use_text: bool = True
    use_timing: bool = True
    text_before_ms: int = 1500        # a caption may appear this long before the end of the phrase it belongs to
    text_after_ms: int = 9000         # ... or up to this long after its start
    text_min_shared: int = 3
    text_min_q: float = 0.55
    text_strong_q: float = 0.75
    ambiguity_margin: float = 0.12
    group_gap_ms: int = 3000          # turns closer than this are one utterance (not independent)
    fast_min_gap_ms: int = 8000
    fast_purity: float = 0.97
    std_units: float = 3.0
    std_purity: float = 0.90
    slow_units: float = 4.0
    slow_mass_s: float = 15.0
    slow_purity: float = 0.80
    text_mass_s: float = 8.0          # one strong independent text match is worth this many seconds of timing evidence
    adaptive_tiers: bool = True
    min_cluster_turns: int = 3
    stability_gap_ms: int = 5000
    sample_ms: int = 500
    retain_ms: int = 45000
    settle_ms: int = 12000
    overlap_limit: float = 0.30
    initial_lag_ms: int = 500
    lag_grid_ms: tuple[int, ...] = (0, 200, 400, 600, 800, 1000, 1200, 1400)
    lag_refresh_ms: int = 30000
    # What an unknown duplicate state means. "withhold" (default): a name whose uniqueness the reader never confirmed is not suggested,
    # because a quiet participant with the same name leaves no trace yet. "trust" is the Phase 3.1 behaviour, kept only so the two can be compared.
    unknown_duplicates: str = "withhold"

    @staticmethod
    def preset(name: str) -> "Policy":
        if name == "adaptive_trust":                      # Phase 3.1 behaviour (unknown duplicate state treated as unique)
            return Policy(name=name, unknown_duplicates="trust")
        if name == "timing_only":
            return Policy(name=name, use_text=False, adaptive_tiers=False)
        if name == "text_fixed":
            return Policy(name=name, adaptive_tiers=False)
        return Policy()


@dataclass
class Suggestion:
    speaker_key: str
    name: str
    name_key: str
    tier: str                 # "A" | "B" | "C"
    confidence: str           # "medium" | "high"
    units: float
    mass_s: float
    groups: int
    purity: float
    reverse_purity: float
    kinds: tuple[str, ...]
    first_ok_ms: int = 0
    confusable: bool = False


@dataclass
class Conflict:
    speaker_key: str
    names: list[str]


@dataclass
class Held:
    """A cluster/name pair that has evidence but is deliberately not suggested, and why."""
    speaker_key: str
    name: str
    reason: str               # "duplicate_unverified" | "duplicate" | "contested" | "turn_conflict"


@dataclass
class EvalResult:
    suggestions: list[Suggestion] = field(default_factory=list)
    conflicts: list[Conflict] = field(default_factory=list)
    held: list[Held] = field(default_factory=list)
    withdrawn: list[tuple[str, str]] = field(default_factory=list)   # (speaker_key, name) offered before, no longer valid
    lag_ms: int = 0
    stats: dict = field(default_factory=dict)


@dataclass
class _Name:
    variants: Counter = field(default_factory=Counter)
    ids: set = field(default_factory=set)
    count: int = 0
    duplicate: bool = False            # sticky: two tiles or two participant ids showed this name
    dup_state: str = "unknown"         # "unique" (the reader confirmed one tile) | "unknown" (it cannot tell) | "duplicate"
    is_self: bool = False
    last_ms: int = 0


@dataclass
class _Pending:
    t_ms: int
    nk: str
    tokens: list
    seq: int


class NameEngine:
    def __init__(self, policy: Policy | None = None) -> None:
        self.p = policy or Policy()
        self.lag_ms = self.p.initial_lag_ms
        self._names: dict[str, _Name] = {}
        self._pending: deque[_Pending] = deque()              # caption observations waiting for their transcript
        self._samples: list[tuple[int, str, float]] = []      # (t_ms, name key, weight) timing heartbeats, sorted by time
        self._text: dict[tuple[str, str], float] = {}         # (segment id, name key) -> best match quality
        self._time: dict[tuple[str, str], float] = {}         # (segment id, name key) -> exclusive seconds
        self._timed: set[str] = set()                         # turns whose timing evidence was computed
        self._self_hits: Counter = Counter()                  # name key -> captions that matched the user's own speech
        self._streak: dict[tuple[str, str], tuple[int, int]] = {}
        self._offered: set[tuple[str, str]] = set()            # pairs suggested at the previous evaluation (to detect withdrawal)
        self._contested_seen: set[str] = set()                 # names that two clusters have claimed (see hysteresis in evaluate)
        self._lag_at = -10**9
        self.dropped = 0
        self.ingested = 0

    # ------------------------------------------------------------------ ingest
    def observe(self, obs: Observation) -> bool:
        """Accept one resolved observation (t_ms set). Returns False when it is unusable (generic name, bad data)."""
        if obs.t_ms is None or len(obs.name) > MAX_NAME_CHARS:
            self.dropped += 1
            return False
        cn = clean_name(obs.name)
        if cn is None:
            self.dropped += 1
            return False
        info = self._names.setdefault(cn.key, _Name())
        info.variants[cn.display] += 1
        info.count += 1
        info.last_ms = obs.t_ms
        info.is_self = info.is_self or obs.is_self or cn.is_self
        if obs.participant_id:
            info.ids.add(obs.participant_id)
        if (obs.duplicates or 1) > 1 or len(info.ids) > 1:
            info.duplicate = True
        info.dup_state = "duplicate" if info.duplicate else ("unique" if obs.duplicates == 1 else "unknown")   # latest report wins; None is not 1
        self.ingested += 1
        queued = False
        if obs.kind == "caption" and obs.text and self.p.use_text:
            toks = text_tokens(obs.text[:MAX_TEXT_CHARS])
            if len(toks) >= self.p.text_min_shared:
                self._pending.append(_Pending(obs.t_ms, cn.key, toks, obs.seq))
                queued = True
        if not queued and self.p.use_timing:
            w = {"speaking": 1.0, "caption": 0.8, "border": 0.6}[obs.kind]
            bisect.insort(self._samples, (obs.t_ms, cn.key, w))
        return True

    def clear(self) -> None:
        """Forget everything (consent withdrawn, recording stopped, failure, shutdown)."""
        self._names.clear()
        self._pending.clear()
        self._samples.clear()
        self._text.clear()
        self._time.clear()
        self._timed.clear()
        self._self_hits.clear()
        self._streak.clear()
        self._offered.clear()
        self._contested_seen.clear()

    # ------------------------------------------------------------------ evaluation
    def evaluate(self, now_ms: int, turns: Sequence[Turn], confirmed: Mapping[str, str] | None = None,
                 dismissed: Collection[tuple[str, str]] = ()) -> EvalResult:
        p = self.p
        confirmed = confirmed or {}
        by_id = {t.segment_id: t for t in turns}
        usable = sorted((t for t in turns if t.reliable and t.end_ms > t.start_ms), key=lambda t: t.start_ms)
        overlapped = self._overlapped(usable)
        tstarts = [t.start_ms for t in usable]
        tokens_cache: dict[str, list] = {}

        def toks(t: Turn) -> list:
            if t.segment_id not in tokens_cache:
                tokens_cache[t.segment_id] = text_tokens(t.text)
            return tokens_cache[t.segment_id]

        # 1. caption text -> turn
        keep: deque[_Pending] = deque()
        for ob in self._pending:
            if now_ms - ob.t_ms > p.retain_ms:
                continue
            if not self._match_text(ob, usable, tstarts, toks, overlapped):
                keep.append(ob)
        self._pending = keep
        # 2. timing heartbeats -> settled turns
        if p.use_timing:
            if now_ms - self._lag_at >= p.lag_refresh_ms:
                self._estimate_lag(now_ms, usable, overlapped)
            for t in usable:
                if t.segment_id in self._timed or now_ms < t.end_ms + p.settle_ms or t.segment_id in overlapped:
                    continue
                self._timed.add(t.segment_id)
                for nk, secs in self._turn_timing(t).items():
                    self._time[(t.segment_id, nk)] = secs
        horizon = now_ms - p.retain_ms
        cut = bisect.bisect_left(self._samples, (horizon, "", 0.0))
        if cut:
            del self._samples[:cut]
        # 3. aggregate by the CURRENT cluster key of each turn (survives stop-time refinement, merges and reassignment)
        alias = self._aliases()
        confirmed_keys = set(confirmed)
        taken_names = {clean_name(v).key for v in confirmed.values() if clean_name(v)} if confirmed else set()
        # Duplicate visibility per (canonical) name: the worst report of any spelling wins. UNKNOWN IS NOT UNIQUE: a participant who has
        # not spoken yet leaves no evidence, so "nobody else claimed it" proves nothing when the reader cannot see the participant list.
        rank = {"unique": 0, "unknown": 1, "duplicate": 2}
        state: dict[str, str] = {}
        for nk, info in self._names.items():
            cn, st = alias.get(nk, nk), ("duplicate" if info.duplicate else info.dup_state)
            if cn not in state or rank[st] > rank[state[cn]]:
                state[cn] = st
        duplicates = {n for n, st in state.items() if st == "duplicate"}
        unverified = {n for n, st in state.items() if st != "unique"} if p.unknown_duplicates == "withhold" else set()
        blocked = {alias.get(nk, nk) for nk, i in self._names.items() if i.is_self} | duplicates | taken_names
        for nk, hits in self._self_hits.items():
            if hits >= 1:                      # a caption under this name matched the user's own speech: it is the user
                blocked.add(nk)
        text_groups: dict[tuple[str, str], list[tuple[int, float]]] = defaultdict(list)
        time_mass: dict[tuple[str, str], float] = defaultdict(float)
        time_turns: dict[tuple[str, str], int] = defaultdict(int)
        by_turn: dict[str, set[str]] = defaultdict(set)
        for (sid, nk) in self._text:
            by_turn[sid].add(alias.get(nk, nk))
        conflicted_turns = {sid for sid, names in by_turn.items() if len(names) > 1}      # captions named two people for one utterance: no evidence
        for (sid, nk), q in self._text.items():
            t = by_id.get(sid)
            if sid in conflicted_turns:
                continue
            if t is not None and t.reliable and t.key.startswith("remote-") and sid not in overlapped:
                text_groups[(t.key, alias.get(nk, nk))].append((t.start_ms, q))
        for (sid, nk), secs in self._time.items():
            t = by_id.get(sid)
            if t is None or not t.reliable or not t.key.startswith("remote-") or sid in overlapped:
                continue
            k = (t.key, alias.get(nk, nk))
            time_mass[k] += secs
            if secs * 1000 >= 0.6 * (t.end_ms - t.start_ms):
                time_turns[k] += 1
        cluster_turns = Counter(t.key for t in usable if t.key.startswith("remote-") and t.segment_id not in overlapped)

        pairs: dict[tuple[str, str], dict] = {}
        for k in set(text_groups) | set(time_mass):
            groups = self._independent(sorted(text_groups.get(k, [])))
            strong = [g for g in groups if g[1] >= p.text_strong_q]
            weak = [g for g in groups if p.text_min_q <= g[1] < p.text_strong_q]
            units = len(strong) + 0.6 * len(weak) + 0.5 * time_turns.get(k, 0)
            mass = p.text_mass_s * sum(g[1] for g in groups) + time_mass.get(k, 0.0)
            kinds = tuple(x for x, on in (("text", bool(groups)), ("timing", time_mass.get(k, 0.0) > 0)) if on)
            gap_ok = len(strong) >= 2 and strong[-1][0] - strong[0][0] >= p.fast_min_gap_ms
            pairs[k] = {"units": units, "mass": mass, "strong": len(strong), "groups": len(groups), "gap_ok": gap_ok, "kinds": kinds}
        row: dict[str, float] = defaultdict(float)
        col: dict[str, float] = defaultdict(float)
        for (c, n), v in pairs.items():
            row[c] += v["mass"]
            col[n] += v["mass"]
        confusable = self._confusable(alias)
        # A name that two voice clusters both substantially claim is ambiguous (two people may share it, or one voice is split):
        # nobody gets it. Stray evidence from a few mislabelled turns stays below this bar (relative to the stronger claim).
        by_name: dict[str, list[float]] = defaultdict(list)
        for (_, n), v in pairs.items():
            by_name[n].append(v["units"])
        # Hysteresis: a name that was once contested stays contested until the second claim has clearly faded (half the entry bar), so a
        # suggestion does not appear, vanish and reappear as noisy labels come and go. Leaving contest is stricter than entering it.
        contested = {n for n, us in by_name.items() if len(us) > 1 and
                     (sorted(us)[-2] >= 1.0 and sorted(us)[-2] >= 0.05 * max(us) if n in self._contested_seen
                      else sorted(us)[-2] >= 1.5 and sorted(us)[-2] >= 0.10 * max(us))}
        self._contested_seen |= contested

        cands: list[Suggestion] = []
        other_names: dict[str, list[tuple[str, float]]] = defaultdict(list)
        held: list[Held] = []
        for (c, n), v in pairs.items():
            if c in confirmed_keys or (c, n) in dismissed:
                continue
            if n in blocked or n in contested:
                self._streak.pop((c, n), None)
                if v["units"] >= 2:
                    held.append(Held(c, self._display(n, alias), "duplicate" if n in duplicates else ("contested" if n in contested else "excluded")))
                continue
            other_names[c].append((n, v["units"]))
            purity = v["mass"] / row[c] if row[c] else 0.0
            rev = v["mass"] / col[n] if col[n] else 0.0
            tier = self._tier(v, purity, rev, n in confusable, cluster_turns.get(c, 0))
            if tier is None:
                self._streak.pop((c, n), None)
                continue
            if n in unverified:
                self._streak.pop((c, n), None)
                held.append(Held(c, self._display(n, alias), "duplicate_unverified"))
                continue
            first_ok, count = self._streak.get((c, n), (now_ms, 0))
            self._streak[(c, n)] = (first_ok, count + 1)
            if count + 1 < 2 or now_ms - first_ok < p.stability_gap_ms:
                continue
            high = v["units"] >= 6 and purity >= 0.95 and rev >= 0.95
            cands.append(Suggestion(c, self._display(n, alias), n, tier, "high" if high else "medium", round(v["units"], 2),
                                    round(v["mass"], 1), v["groups"], round(purity, 3), round(rev, 3), v["kinds"], first_ok, n in confusable))
        for key in [k for k in self._streak if k not in pairs]:
            self._streak.pop(key, None)
        cands.sort(key=lambda s: ("ABC".index(s.tier), -s.units, -s.mass_s))
        out: list[Suggestion] = []
        used_c: set[str] = set()
        used_n: set[str] = set()
        for s in cands:
            if s.speaker_key not in used_c and s.name_key not in used_n:
                out.append(s)
                used_c.add(s.speaker_key)
                used_n.add(s.name_key)
        conflicts = []
        chosen = {s.speaker_key for s in out}
        for c, lst in other_names.items():
            strong_names = [n for n, u in lst if u >= 2.0]
            if c not in chosen and len(strong_names) >= 2:
                conflicts.append(Conflict(c, [self._display(n, alias) for n in sorted(strong_names)]))
        now_offered = {(s.speaker_key, s.name_key) for s in out}
        withdrawn = [(c, self._display(n, alias)) for (c, n) in sorted(self._offered - now_offered)
                     if c not in confirmed_keys and (c, n) not in dismissed]
        self._offered = now_offered
        return EvalResult(out, conflicts, held, withdrawn, self.lag_ms,
                          {"pairs": len(pairs), "pending": len(self._pending), "dropped": self.dropped, "blocked_names": len(blocked),
                           "conflicted_turns": len(conflicted_turns)})

    # ------------------------------------------------------------------ pieces
    def _tier(self, v: dict, purity: float, rev: float, confusable: bool, cluster_turns: int) -> str | None:
        p = self.p
        if cluster_turns < p.min_cluster_turns and not (p.adaptive_tiers and v["strong"] >= 2 and cluster_turns >= 2):
            return None
        if p.adaptive_tiers:
            if v["gap_ok"] and purity >= p.fast_purity and rev >= p.fast_purity:
                return "A"
            if v["units"] >= p.std_units and purity >= p.std_purity and rev >= p.std_purity:
                return "B"
        if not confusable and v["units"] >= p.slow_units and v["mass"] >= p.slow_mass_s and purity >= p.slow_purity and rev >= p.slow_purity:
            return "C"
        return None

    def _independent(self, items: list[tuple[int, float]]) -> list[tuple[int, float]]:
        """Merge turns closer than `group_gap_ms` into one utterance; keep the best quality of each group."""
        groups: list[list] = []
        for start, q in items:
            if groups and start - groups[-1][2] < self.p.group_gap_ms:
                groups[-1][1] = max(groups[-1][1], q)
                groups[-1][2] = start
            else:
                groups.append([start, q, start])
        return [(g[0], g[1]) for g in groups]

    def _match_text(self, ob: _Pending, usable: list[Turn], tstarts: list[int], toks, overlapped: set[str]) -> bool:
        p = self.p
        lo = bisect.bisect_left(tstarts, ob.t_ms - p.text_after_ms)
        hi = bisect.bisect_right(tstarts, ob.t_ms + p.text_before_ms)
        scored: list[tuple[float, int, Turn]] = []
        for t in usable[lo:hi]:
            if t.end_ms > ob.t_ms + p.text_before_ms + 4000:
                continue
            q, shared = text_similarity(ob.tokens, toks(t))
            if shared >= p.text_min_shared and q >= p.text_min_q:
                scored.append((q, shared, t))
        if not scored:
            return False
        scored.sort(key=lambda x: (-x[0], -x[1]))
        best_q, _, best = scored[0]
        rivals = [s for s in scored[1:] if s[2].key != best.key and s[0] >= best_q - p.ambiguity_margin]
        if rivals:
            return True                      # ambiguous between different speakers: no evidence, and do not retry
        if best.key == "you":
            self._self_hits[ob.nk] += 1      # the caption belongs to the user's own speech: this name is the user
            return True
        if not best.key.startswith("remote-") or best.segment_id in overlapped:
            return True
        k = (best.segment_id, ob.nk)
        self._text[k] = max(self._text.get(k, 0.0), best_q)
        return True

    def _overlapped(self, usable: list[Turn]) -> set[str]:
        """Turns that overlap a turn of another speaker by more than `overlap_limit` of their length."""
        out: set[str] = set()
        usable = [t for t in usable if t.key.startswith("remote-")]       # the user's own microphone is not a cluster
        for i, a in enumerate(usable):
            for b in usable[i + 1:]:
                if b.start_ms >= a.end_ms:
                    break
                if b.key == a.key:
                    continue
                ov = min(a.end_ms, b.end_ms) - b.start_ms
                if ov > self.p.overlap_limit * (a.end_ms - a.start_ms):
                    out.add(a.segment_id)
                if ov > self.p.overlap_limit * (b.end_ms - b.start_ms):
                    out.add(b.segment_id)
        return out

    def _turn_timing(self, t: Turn, lag: int | None = None) -> dict[str, float]:
        p = self.p
        lag = self.lag_ms if lag is None else lag
        lo = bisect.bisect_left(self._samples, (t.start_ms + lag, "", 0.0))
        hi = bisect.bisect_left(self._samples, (t.end_ms + lag, "", 0.0))
        buckets: dict[int, dict[str, float]] = defaultdict(dict)
        for ts, nk, w in self._samples[lo:hi]:
            buckets[ts // p.sample_ms][nk] = max(w, buckets[ts // p.sample_ms].get(nk, 0.0))
        out: dict[str, float] = defaultdict(float)
        used = 0
        for names in buckets.values():
            if len(names) == 1:                 # exclusive: exactly one participant shown as active in this slice
                (nk, w), = names.items()
                out[nk] += w * p.sample_ms / 1000
                used += 1
        return dict(out) if used >= 2 else {}

    def _estimate_lag(self, now_ms: int, usable: list[Turn], overlapped: set[str]) -> None:
        self._lag_at = now_ms
        recent = [t for t in usable if t.key.startswith("remote-") and t.segment_id not in overlapped and t.end_ms > now_ms - 300000
                  and t.end_ms + self.p.settle_ms <= now_ms][-60:]
        if len(recent) < 4 or not self._samples:
            return
        best_lag, best = self.lag_ms, -1.0
        for lag in self.p.lag_grid_ms:
            score = sum(max(self._turn_timing(t, lag).values(), default=0.0) for t in recent)
            if score > best * 1.001:
                best_lag, best = lag, score
        if best > 0:
            self.lag_ms = best_lag

    def _aliases(self) -> dict[str, str]:
        """Rare OCR-like spelling variants of a frequent name are folded into it. Two frequent look-alikes stay apart."""
        out: dict[str, str] = {}
        items = sorted(self._names.items(), key=lambda kv: (-kv[1].count, kv[0]))
        for i, (nk, info) in enumerate(items):
            for ck, cinfo in items[:i]:
                if ck in out:
                    continue                                  # the target must itself be a real name, not a variant
                if info.ids and cinfo.ids and info.ids != cinfo.ids:
                    continue                                  # the application says these are different participants
                if info.count <= 0.2 * cinfo.count and ocr_variant(nk, ck):
                    out[nk] = ck
                    break
        return out

    def _confusable(self, alias: dict[str, str]) -> set[str]:
        """Names with a frequent look-alike (for example Sandeep / Sandip): they need the stronger evidence tiers."""
        canon = {alias.get(k, k) for k in self._names}
        return {a for a in canon if any(b != a and ocr_variant(a, b) for b in canon)}

    def _display(self, nk: str, alias: dict[str, str]) -> str:
        total: Counter = Counter()
        for k, info in self._names.items():
            if alias.get(k, k) == nk:
                total.update(info.variants)
        return total.most_common(1)[0][0] if total else nk
