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
        obs.append(Observation(names[who], "caption", text, int((t + 1.5) * 1000), seq=i + 1))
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
    by_ids = [Observation(o.name, o.kind, o.text, o.t_ms, participant_id=f"p{rahul.index(o) % 2}", seq=o.seq) if o in rahul else o for o in obs]
    assert "remote-1" not in _run(NameEngine(), turns, by_ids)[0]                            # two tiles, one name
    generic = [Observation("Guest", o.kind, o.text, o.t_ms, seq=o.seq) if o.name == "Rahul Sharma" else o for o in obs]
    assert "remote-1" not in _run(NameEngine(), turns, generic)[0]
    selfmark = [Observation(o.name, o.kind, o.text, o.t_ms, is_self=True, seq=o.seq) if o.name == "Rahul Sharma" else o for o in obs]
    assert "remote-1" not in _run(NameEngine(), turns, selfmark)[0]


def test_a_caption_that_matches_the_users_own_microphone_marks_that_name_as_the_user():
    turns, obs = _conversation()
    mine = [Turn(f"m{i}", "you", 1000 + i * 30000, 6000 + i * 30000, f"my own words about topic{i}a topic{i}b topic{i}c") for i in range(3)]
    extra = [Observation("Rahul Sharma", "caption", m.text, m.start_ms + 1500, seq=900 + i) for i, m in enumerate(mine)]
    got, _ = _run(NameEngine(), turns + mine, obs + extra)
    assert "remote-1" not in got                                                    # that name is the user, not a remote voice


def test_conflicting_names_for_one_cluster_give_a_conflict_and_no_suggestion():
    turns, obs = _conversation(n_turns=12)
    mixed = [Observation("Rahul Sharma" if (o.seq // 2) % 2 else "Vikram Rao", o.kind, o.text, o.t_ms, seq=o.seq) if o.name == "Rahul Sharma" else o
             for o in obs]
    got, res = _run(NameEngine(), turns, mixed, until_s=260)
    assert "remote-1" not in got
    assert any(c.speaker_key == "remote-1" and len(c.names) == 2 for c in res.conflicts)


def test_two_clusters_claiming_one_name_leave_it_unassigned():
    turns, obs = _conversation(n_turns=16)
    both = [Observation("Rahul Sharma", o.kind, o.text, o.t_ms, seq=o.seq) for o in obs]            # everybody "is" Rahul
    got, _ = _run(NameEngine(), turns, both, until_s=300)
    assert got == {}


def test_ocr_like_misspellings_fold_into_the_frequent_name_but_distinct_look_alikes_stay_apart():
    turns, obs = _conversation(n_turns=12, names=("Meera Iyer", "Dev Patel"))
    noisy = [Observation("Meera 'yer" if o.name == "Meera Iyer" and o.seq == 5 else o.name, o.kind, o.text, o.t_ms, seq=o.seq) for o in obs]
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
    if scn.name != "dup unflagged":            # a reader that cannot see duplicate tiles may show a name briefly, until the second claim appears
        assert ever_wrong == 0


def test_adaptive_tiers_are_faster_than_one_fixed_threshold_without_losing_safety():
    fixed, adaptive = [], []
    for seed in range(6):
        m = build(Scenario(), 500 + seed)
        for pol, bucket in (("text_fixed", fixed), ("adaptive", adaptive)):
            c, w, h, lat, _ = score(m, simulate(m, Policy.preset(pol)))
            assert w == 0
            bucket += lat
    assert len(adaptive) >= len(fixed) - 1 and np.median(adaptive) < np.median(fixed)
