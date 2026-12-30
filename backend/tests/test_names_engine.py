"""Phase 3.1: the speaker-name association engine and name/text normalisation (pure, synthetic, no OS, no network)."""
from __future__ import annotations
import numpy as np
import pytest

from app.names.engine import NameEngine, Policy, Turn
from app.names.normalize import clean_name, name_key, ocr_variant, text_similarity, text_tokens
from app.names.reader import Observation
from tests.name_fixtures import Scenario, build, score, simulate


# ------------------------------------------------------------------ names
@pytest.mark.parametrize("raw,display,key", [
    ("Dr. Rahul Sharma (Host)", "Dr. Rahul Sharma", "rahul sharma"),
    ("  priya   NAIR ", "priya NAIR", "priya nair"),
    ("Rahul Sharma - Zoom", "Rahul Sharma", "rahul sharma"),
    ("श्री राहुल शर्मा जी", "श्री राहुल शर्मा जी", "राहुल शर्मा"),
    ("Anil\u200b Kumar", "Anil Kumar", "anil kumar"),
    ("Ravi Kumar (Guest)", "Ravi Kumar", "ravi kumar"),
])
def test_clean_name_normalises_honorifics_annotations_and_script(raw, display, key):
    c = clean_name(raw)
    assert c is not None and (c.display, c.key) == (display, key)


@pytest.mark.parametrize("raw", ["Guest", "Unknown", "Speaker 2", "+91 98765 43210", "iPhone", "Meeting Room 4", "अतिथि", "a@b.com",
                                 "Host", "Participant 3", "DESKTOP-4F2K", "x", "12345", "", None, "https://meet.example/abc"])
def test_generic_device_phone_and_empty_labels_are_never_names(raw):
    assert clean_name(raw) is None


def test_self_marker_and_nukta_variants():
    assert clean_name("Priya (You)").is_self is True and clean_name("Priya").is_self is False
    assert name_key("ज़ाकिर हुसैन") == name_key("जाकिर हुसैन")
    assert ocr_variant("meera iyer", "meera 'yer".replace("'", "")) and not ocr_variant("rahul sharma", "rohan sharma")


# ------------------------------------------------------------------ caption text
def test_text_similarity_tolerates_recognition_errors_in_latin_and_devanagari():
    ours = text_tokens("we should finalize the budget before the quarterly review meeting")
    cap = text_tokens("we should finalise the budget before quarterly review")
    q, shared = text_similarity(cap, ours)
    assert q >= 0.8 and shared >= 4
    hi_ours = text_tokens("हमें बजट की समीक्षा कल बैठक में करनी है परियोजना")
    hi_cap = text_tokens("बजट समीक्षा कल बैठक परियोजना")
    assert text_similarity(hi_cap, hi_ours)[0] >= 0.8
    assert text_similarity(text_tokens("completely different words here today"), ours)[0] < 0.3
    assert len(text_tokens("yes okay")) == 0                      # too little to match anything


# ------------------------------------------------------------------ engine: evidence, not visibility
def _turns(spec):
    return [Turn(f"t{i}", key, int(s * 1000), int(e * 1000), text, True) for i, (key, s, e, text) in enumerate(spec)]


SENT = ["finalize the quarterly budget before friday", "deploy the backend release tomorrow morning", "schedule the customer review meeting next week",
        "prepare the migration plan for database servers", "update the roadmap slides for leadership team", "investigate the failing integration tests today"]


def _conversation(n_turns=8, names=("Rahul Sharma", "Priya Nair")):
    turns, obs, t = [], [], 5.0
    for i in range(n_turns):
        who = i % 2
        text = SENT[i % len(SENT)] + f" item{i}x"
        turns.append(Turn(f"s{i}", f"remote-{who + 1}", int(t * 1000), int((t + 4) * 1000), text))
        obs.append(Observation(names[who], "caption", text, int((t + 1.5) * 1000), duplicates=1, seq=i + 1))
        t += 9.0
    return turns, obs


def _run(eng, turns, obs, until_s=200, step=5, **kw):
    out = {}
    for ob in obs:
        eng.observe(ob)
    for t in range(step, until_s, step):
        res = eng.evaluate(t * 1000, [x for x in turns if x.end_ms <= t * 1000], **kw)
        for s in res.suggestions:
            out.setdefault(s.speaker_key, s.name)
    return out, res


def test_text_evidence_from_independent_utterances_names_each_cluster():
    turns, obs = _conversation()
    got, _ = _run(NameEngine(), turns, obs)
    assert got == {"remote-1": "Rahul Sharma", "remote-2": "Priya Nair"}


def test_a_visible_name_alone_is_never_evidence():
    turns, _ = _conversation()
    eng = NameEngine()
    for k in range(200):                                       # a name that is merely shown, with no caption and no speaking signal
        eng.observe(Observation("Rahul Sharma", "caption", None, 6000 + k * 500, seq=k))
    res = eng.evaluate(120_000, turns)
    assert res.suggestions == [] and res.conflicts == []


def test_one_utterance_is_not_enough_and_unknown_or_mixed_turns_are_ignored():
    turns, obs = _conversation(n_turns=2)
    got, _ = _run(NameEngine(), turns, obs)
    assert got == {}
    turns, obs = _conversation()
    unreliable = [Turn(t.segment_id, t.key, t.start_ms, t.end_ms, t.text, False) for t in turns]
    assert _run(NameEngine(), unreliable, obs)[0] == {}


def test_confirmed_names_are_never_overridden_and_a_confirmed_name_is_not_given_to_another_cluster():
    turns, obs = _conversation()
    got, _ = _run(NameEngine(), turns, obs, confirmed={"remote-1": "Asha Verma"})
    assert "remote-1" not in got and got.get("remote-2") == "Priya Nair"
    got, _ = _run(NameEngine(), turns, obs, confirmed={"remote-2": "Priya Nair"})
    assert got.get("remote-1") == "Rahul Sharma" and "remote-2" not in got
    got, _ = _run(NameEngine(), turns, obs, confirmed={"remote-2": "priya nair"})        # same person, different spelling case
    assert "remote-1" in got and "remote-2" not in got


def test_dismissed_pair_is_not_suggested_again():
    turns, obs = _conversation()
    got, _ = _run(NameEngine(), turns, obs, dismissed={("remote-1", "rahul sharma")})
    assert "remote-1" not in got and got.get("remote-2") == "Priya Nair"


def test_duplicate_names_generic_labels_and_the_users_own_name_never_get_a_cluster():
    turns, obs = _conversation()
    flagged = [Observation(o.name, o.kind, o.text, o.t_ms, duplicates=2, seq=o.seq) if o.name == "Rahul Sharma" else o for o in obs]
    assert "remote-1" not in _run(NameEngine(), turns, flagged)[0]
    rahul = [o for o in obs if o.name == "Rahul Sharma"]
    by_ids = [Observation(o.name, o.kind, o.text, o.t_ms, participant_id=f"p{rahul.index(o) % 2}", duplicates=1, seq=o.seq) if o in rahul else o for o in obs]
    assert "remote-1" not in _run(NameEngine(), turns, by_ids)[0]                            # two tiles, one name
    generic = [Observation("Guest", o.kind, o.text, o.t_ms, duplicates=1, seq=o.seq) if o.name == "Rahul Sharma" else o for o in obs]
    assert "remote-1" not in _run(NameEngine(), turns, generic)[0]
    selfmark = [Observation(o.name, o.kind, o.text, o.t_ms, is_self=True, duplicates=1, seq=o.seq) if o.name == "Rahul Sharma" else o for o in obs]
    assert "remote-1" not in _run(NameEngine(), turns, selfmark)[0]


def test_a_caption_that_matches_the_users_own_microphone_marks_that_name_as_the_user():
    turns, obs = _conversation()
    mine = [Turn(f"m{i}", "you", 1000 + i * 30000, 6000 + i * 30000, f"my own words about topic{i}a topic{i}b topic{i}c") for i in range(3)]
    extra = [Observation("Rahul Sharma", "caption", m.text, m.start_ms + 1500, duplicates=1, seq=900 + i) for i, m in enumerate(mine)]
    got, _ = _run(NameEngine(), turns + mine, obs + extra)
    assert "remote-1" not in got                                                    # that name is the user, not a remote voice


def test_conflicting_names_for_one_cluster_give_a_conflict_and_no_suggestion():
    turns, obs = _conversation(n_turns=12)
    mixed = [Observation("Rahul Sharma" if (o.seq // 2) % 2 else "Vikram Rao", o.kind, o.text, o.t_ms, duplicates=1, seq=o.seq) if o.name == "Rahul Sharma" else o
             for o in obs]
    got, res = _run(NameEngine(), turns, mixed, until_s=260)
    assert "remote-1" not in got
    assert any(c.speaker_key == "remote-1" and len(c.names) == 2 for c in res.conflicts)


def test_two_clusters_claiming_one_name_leave_it_unassigned():
    turns, obs = _conversation(n_turns=16)
    both = [Observation("Rahul Sharma", o.kind, o.text, o.t_ms, duplicates=1, seq=o.seq) for o in obs]            # everybody "is" Rahul
    got, _ = _run(NameEngine(), turns, both, until_s=300)
    assert got == {}


def test_ocr_like_misspellings_fold_into_the_frequent_name_but_distinct_look_alikes_stay_apart():
    turns, obs = _conversation(n_turns=12, names=("Meera Iyer", "Dev Patel"))
    noisy = [Observation("Meera 'yer" if o.name == "Meera Iyer" and o.seq == 5 else o.name, o.kind, o.text, o.t_ms, duplicates=1, seq=o.seq) for o in obs]
    got, _ = _run(NameEngine(), turns, noisy, until_s=260)
    assert got.get("remote-1") == "Meera Iyer" and got.get("remote-2") == "Dev Patel"
    turns, obs = _conversation(n_turns=16, names=("Sandeep Kumar", "Sandip Kumar"))
    got, res = _run(NameEngine(), turns, obs, until_s=320)
    assert got == {"remote-1": "Sandeep Kumar", "remote-2": "Sandip Kumar"} and all(s.tier in "AB" for s in res.suggestions)


def test_evidence_follows_cluster_refinement_merge_and_reassignment():
    turns, obs = _conversation(n_turns=10)
    eng = NameEngine()
    for ob in obs:
        eng.observe(ob)
    eng.evaluate(60_000, [t for t in turns if t.end_ms <= 60_000])
    renamed = [Turn(t.segment_id, "remote-7" if t.key == "remote-1" else t.key, t.start_ms, t.end_ms, t.text) for t in turns]   # stop-time relabel
    out = {}
    for t in range(65, 200, 5):
        for s in eng.evaluate(t * 1000, [x for x in renamed if x.end_ms <= t * 1000]).suggestions:
            out.setdefault(s.speaker_key, s.name)
    assert out.get("remote-7") == "Rahul Sharma" and "remote-1" not in out


def test_overlapping_speech_is_not_used_as_evidence():
    turns, obs = _conversation()
    over = [Turn(t.segment_id, t.key, t.start_ms, t.end_ms, t.text) for t in turns]
    clash = [Turn(f"c{i}", "remote-2" if t.key == "remote-1" else "remote-1", t.start_ms + 200, t.end_ms - 200, "unrelated noise words here") for i, t in enumerate(turns)]
    assert _run(NameEngine(), over + clash, obs)[0] == {}


def test_late_and_out_of_order_observations_still_associate_correctly():
    m = build(Scenario(delay_max_s=8.0), 7)
    got = simulate(m, Policy())
    c, w, h, *_ = score(m, got)
    assert w == 0 and c >= 3


def test_clear_forgets_everything_and_engines_are_isolated():
    turns, obs = _conversation()
    a, b = NameEngine(), NameEngine()
    for ob in obs:
        a.observe(ob)
    assert b.evaluate(200_000, turns).suggestions == []
    a.clear()
    assert a.evaluate(200_000, turns).suggestions == [] and not a._names and not a._pending and not a._samples and not a._text


def test_garbage_observations_are_rejected_without_error():
    eng = NameEngine()
    assert eng.observe(Observation("Rahul", "caption", "x", None)) is False
    assert eng.observe(Observation("G" * 500, "caption", "x", 1)) is False
    assert eng.observe(Observation("Guest", "caption", "some words that look fine here", 1)) is False


# ------------------------------------------------------------------ safety and latency on synthetic meetings
SAFE_SCENARIOS = [Scenario("clean"), Scenario("noisy", caption_wer=0.4, caption_miss=0.3), Scenario("ocr", ocr_name_err=0.1),
                  Scenario("devanagari", lang="hi", names="devanagari"), Scenario("mixed", lang="mixed"),
                  Scenario("indicator", captions=False, indicator=True), Scenario("pinned", captions=False, indicator=True, pin=0.3),
                  Scenario("hidden", hidden=(3,)), Scenario("dup flagged", dup=True), Scenario("dup unflagged", dup=True, dup_flagged=False),
                  Scenario("dup unknown quiet", dup=True, dup_flagged=False, quiet_dup=True),
                  Scenario("dup unknown indicator", captions=False, indicator=True, dup=True, dup_flagged=False),
                  Scenario("no dup info captions", reports_duplicates=False), Scenario("no dup info indicator", captions=False, indicator=True, reports_duplicates=False),
                  Scenario("similar", similar=True), Scenario("overlap", overlap=0.3), Scenario("weak voices", unk=0.2, wrong=0.15),
                  Scenario("split voice", split=True), Scenario("six", n=6)]


@pytest.mark.parametrize("scn", SAFE_SCENARIOS, ids=lambda s: s.name)
def test_no_wrong_name_is_ever_suggested_in_any_synthetic_scenario(scn):
    ever_wrong = final_wrong = 0
    for seed in range(4):
        m = build(scn, 300 + seed)
        ever, final = simulate(m, Policy(), with_final=True)
        ever_wrong += score(m, ever)[1]
        final_wrong += score(m, final)[1]
    assert final_wrong == 0                    # what the user is left with is never a wrong or ambiguous name
    assert ever_wrong == 0                     # and none was offered at any time: a duplicate the reader cannot see is not invisible to the rules


def test_adaptive_tiers_are_faster_than_one_fixed_threshold_without_losing_safety():
    fixed, adaptive = [], []
    for seed in range(6):
        m = build(Scenario(), 500 + seed)
        for pol, bucket in (("text_fixed", fixed), ("adaptive", adaptive)):
            c, w, h, lat, _ = score(m, simulate(m, Policy.preset(pol)))
            assert w == 0
            bucket += lat
    assert len(adaptive) >= len(fixed) - 1 and np.median(adaptive) < np.median(fixed)


# ------------------------------------------------------------------ Phase 3.2 part 1: duplicate-name safety
def _silent(obs):
    """The same observations from a reader that cannot tell whether a name is unique (duplicates unknown)."""
    return [Observation(o.name, o.kind, o.text, o.t_ms, duplicates=None, seq=o.seq) for o in obs]


def test_unknown_duplicate_state_is_uncertainty_not_uniqueness():
    turns, obs = _conversation()
    got, res = _run(NameEngine(), turns, _silent(obs))
    assert got == {}                                              # strong, clean evidence, but nothing proves the names are unique
    assert {h.reason for h in res.held} == {"duplicate_unverified"} and {h.name for h in res.held} == {"Rahul Sharma", "Priya Nair"}
    trust, _ = _run(NameEngine(Policy.preset("adaptive_trust")), turns, _silent(obs))
    assert trust == {"remote-1": "Rahul Sharma", "remote-2": "Priya Nair"}      # the Phase 3.1 behaviour, kept only for comparison


def test_the_reader_must_confirm_uniqueness_and_the_latest_report_wins():
    turns, obs = _conversation()
    mixed = [Observation(o.name, o.kind, o.text, o.t_ms, duplicates=(1 if o.t_ms < 40_000 else None), seq=o.seq) for o in obs]
    assert "remote-1" not in _run(NameEngine(), turns, mixed)[0]                 # it stopped confirming: unknown again
    ok = [Observation(o.name, o.kind, o.text, o.t_ms, duplicates=(None if o.t_ms < 40_000 else 1), seq=o.seq) for o in obs]
    assert _run(NameEngine(), turns, ok)[0].get("remote-1") == "Rahul Sharma"    # confirmed later: allowed from then on
    flagged_once = [Observation(o.name, o.kind, o.text, o.t_ms, duplicates=(2 if o.seq == 3 else 1), seq=o.seq) for o in obs]
    assert "remote-1" not in _run(NameEngine(), turns, flagged_once)[0]          # one duplicate report is sticky


def test_indicator_evidence_has_the_same_duplicate_rules_as_caption_evidence():
    m = build(Scenario(captions=False, indicator=True), 21)
    assert len(simulate(m, Policy())) >= 3                                       # reader confirms uniqueness: names are offered
    silent = build(Scenario(captions=False, indicator=True, reports_duplicates=False), 21)
    assert simulate(silent, Policy()) == {}                                      # reader cannot tell: none, whatever the evidence kind
    dup = build(Scenario(captions=False, indicator=True, dup=True, dup_flagged=False), 21)
    assert simulate(dup, Policy()) == {}


def test_the_phase_31_failure_is_reproduced_by_the_previous_policy_and_absent_now():
    """Two participants share a name, the reader cannot tell: the old rule offered the name to one voice cluster before the quiet
    namesake had spoken. Measured over every evaluation, not just the end."""
    shown_wrong_prev = shown_wrong_now = exposure_prev = exposure_now = 0
    for scn in (Scenario(dup=True, dup_flagged=False), Scenario(dup=True, dup_flagged=False, quiet_dup=True),
                Scenario(captions=False, indicator=True, dup=True, dup_flagged=False)):
        for seed in range(6):
            m = build(scn, 700 + seed)
            for preset in ("adaptive_trust", "adaptive"):
                ever, final, expo, _ = simulate(m, Policy.preset(preset), step_s=5.0, with_exposure=True)
                if preset == "adaptive_trust":
                    shown_wrong_prev += score(m, ever)[1]
                    exposure_prev += expo
                else:
                    shown_wrong_now += score(m, ever)[1]
                    exposure_now += expo
                    assert score(m, final)[1] == 0
    assert shown_wrong_prev >= 5 and exposure_prev > 0                          # the failure is real and reproducible
    assert shown_wrong_now == 0 and exposure_now == 0


def test_a_suggestion_is_withdrawn_when_a_second_voice_turns_out_to_share_the_name():
    turns, obs = _conversation(n_turns=12)
    eng = NameEngine()
    for ob in obs:
        eng.observe(ob)
    seen, withdrawn = {}, []
    # from 90 s on, the cluster remote-3 (a quiet namesake) is captioned with the same name
    extra_turns = [Turn(f"q{i}", "remote-3", 90_000 + i * 12_000, 94_000 + i * 12_000, f"another person says unrelated thing number{i}a number{i}b number{i}c") for i in range(4)]
    extra_obs = [Observation("Rahul Sharma", "caption", t.text, t.start_ms + 1500, duplicates=1, seq=500 + i) for i, t in enumerate(extra_turns)]
    for ob in extra_obs:
        eng.observe(ob)
    for t in range(5, 200, 5):
        res = eng.evaluate(t * 1000, [x for x in turns + extra_turns if x.end_ms <= t * 1000])
        now = {(s.speaker_key, s.name) for s in res.suggestions}
        withdrawn += res.withdrawn
        seen[t] = now
    assert any(("remote-1", "Rahul Sharma") in v for k, v in seen.items() if k < 120)         # it was offered first
    assert ("remote-1", "Rahul Sharma") in withdrawn                                          # then withdrawn
    assert all(("remote-1", "Rahul Sharma") not in v and ("remote-3", "Rahul Sharma") not in v for k, v in seen.items() if k >= 150)


def test_a_contested_name_does_not_flicker_back_on_noise():
    """Hysteresis: once two voices have claimed a name it stays withheld until the second claim has clearly faded."""
    turns, obs = _conversation(n_turns=16)
    stray = [Turn("z1", "remote-2", 20_000, 24_000, "stray words about topicz1a topicz1b topicz1c here")]
    eng = NameEngine()
    for ob in obs + [Observation("Rahul Sharma", "caption", stray[0].text, 21_500, duplicates=1, seq=900),
                     Observation("Rahul Sharma", "caption", stray[0].text.replace("z1", "z2"), 22_000, duplicates=1, seq=901)]:
        eng.observe(ob)
    flips = 0
    last = None
    for t in range(5, 300, 5):
        r = eng.evaluate(t * 1000, [x for x in turns + stray if x.end_ms <= t * 1000])
        now = ("remote-1", "Rahul Sharma") in {(s.speaker_key, s.name) for s in r.suggestions}
        flips += last is not None and now != last
        last = now
    assert flips <= 2                                                                         # at most appear -> withdraw -> (late) appear


def test_captions_that_name_two_people_for_one_utterance_give_no_evidence():
    turns, obs = _conversation()
    both = obs + [Observation("Vikram Rao", o.kind, o.text, o.t_ms + 200, duplicates=1, seq=o.seq + 1000) for o in obs if o.name == "Rahul Sharma"]
    got, res = _run(NameEngine(), turns, both)
    assert "remote-1" not in got and res.stats["conflicted_turns"] > 0


def test_a_late_conflicting_caption_neutralises_that_utterance_but_one_past_the_retention_window_is_ignored():
    turns, obs = _conversation(n_turns=12)
    eng = NameEngine()
    for ob in obs:
        eng.observe(ob)
    for t in range(5, 130, 5):
        eng.evaluate(t * 1000, [x for x in turns if x.end_ms <= t * 1000])
    assert ("remote-1", "rahul sharma") in eng._offered
    victim = next(x for x in reversed(turns) if x.key == "remote-1" and x.end_ms < 125_000)      # a recent one: still inside the 45 s window
    eng.observe(Observation("Vikram Rao", "caption", victim.text, victim.start_ms + 1500, duplicates=1, seq=800))     # late, but inside the window
    res = eng.evaluate(130_000, [x for x in turns if x.end_ms <= 130_000])
    assert (victim.segment_id, "vikram rao") in eng._text and res.stats["conflicted_turns"] >= 1                     # that utterance now names two people
    eng.observe(Observation("Vikram Rao", "caption", turns[0].text, 5_000, duplicates=1, seq=801))                    # 125 s old: past retention
    res = eng.evaluate(135_000, [x for x in turns if x.end_ms <= 135_000])
    assert (turns[0].segment_id, "vikram rao") not in eng._text
    assert all(s.name != "Vikram Rao" for s in res.suggestions)                                                         # never offered on one stray line

def test_cluster_refinement_that_merges_two_people_withdraws_the_name_instead_of_misattributing_it():
    turns, obs = _conversation(n_turns=12)
    eng = NameEngine()
    for ob in obs:
        eng.observe(ob)
    for t in range(5, 130, 5):
        eng.evaluate(t * 1000, [x for x in turns if x.end_ms <= t * 1000])
    assert ("remote-1", "rahul sharma") in eng._offered and ("remote-2", "priya nair") in eng._offered
    merged = [Turn(x.segment_id, "remote-1", x.start_ms, x.end_ms, x.text) for x in turns]       # stop-time correction folded both voices together
    withdrawn, last = [], None
    for t in range(135, 260, 5):
        last = eng.evaluate(t * 1000, [x for x in merged if x.end_ms <= t * 1000])
        withdrawn += last.withdrawn
    assert last is not None and last.suggestions == []                                           # two people under one voice: nobody gets a name
    assert any(c.speaker_key == "remote-1" and len(c.names) == 2 for c in last.conflicts)
    assert {n for _, n in withdrawn} >= {"Rahul Sharma", "Priya Nair"}


def test_confirmed_names_are_never_withdrawn_or_replaced_by_the_engine_and_not_counted_as_withdrawn():
    turns, obs = _conversation()
    eng = NameEngine()
    for ob in obs:
        eng.observe(ob)
    for t in range(5, 130, 5):
        eng.evaluate(t * 1000, [x for x in turns if x.end_ms <= t * 1000])
    res = eng.evaluate(135_000, [x for x in turns if x.end_ms <= 135_000], confirmed={"remote-1": "Rahul Sharma"})   # the user accepted it
    assert ("remote-1", "Rahul Sharma") not in res.withdrawn and all(s.speaker_key != "remote-1" for s in res.suggestions)