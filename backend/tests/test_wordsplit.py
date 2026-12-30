"""Phase 2 enhancement: experimental word-level speaker attribution (offline, speaker sessions, off by default).
Synthetic voices are constant PCM sample values (FakeSpeakerEngine); the fake Whisper returns known word times. No model, no network."""
from __future__ import annotations
import asyncio

import numpy as np
import pytest

from app.speakers import SessionSpeakers
from app.speakers.separator import SR
from app.speakers.wordsplit import split_at_change
from app.transcription.base import Word
from tests.conftest import wait_for
from tests.fakes import FakeSpeakerEngine
from tests.test_offline import EnergyVad, FakeEngine, U, provider
from tests.test_speakers import A, B, clocked, enable, play, remote, service, start as start_speakers, stop

TEXT = "alpha beta gamma, delta epsilon zeta eta theta."
WORDS = tuple(Word(f" {t}", i * 0.75, i * 0.75 + 0.6) for i, t in enumerate(TEXT.split()))     # 8 words over 6 s


# ------------------------------------------------------------------ pure splitting
def test_split_keeps_every_word_punctuation_and_order():
    cut = split_at_change(TEXT, WORDS, 0, 0, 6000, 3100)
    assert cut is not None
    assert cut.first_text == "alpha beta gamma, delta" and cut.second_text == "epsilon zeta eta theta."
    assert cut.first_text + " " + cut.second_text == TEXT
    assert 2400 < cut.split_ms < 3100


def test_split_applies_the_stream_offset_to_word_times():
    assert split_at_change(TEXT, WORDS, 10_000, 10_000, 16_000, 13_100) is not None
    assert split_at_change(TEXT, WORDS, 10_000, 10_000, 16_000, 3_100) is None   # change estimate nowhere near a word start


@pytest.mark.parametrize("switch_ms", [200, 700, 5600, 9000])
def test_no_split_when_a_part_would_be_too_short_or_the_change_is_far_from_any_word(switch_ms):
    assert split_at_change(TEXT, WORDS, 0, 0, 6000, switch_ms) is None


def test_no_split_when_the_word_list_does_not_reproduce_the_phrase():
    assert split_at_change(TEXT + " extra", WORDS, 0, 0, 6000, 3000) is None
    assert split_at_change(TEXT, WORDS[:5], 0, 0, 6000, 3000) is None
    assert split_at_change("one two", WORDS[:2], 0, 0, 1500, 700) is None


# ------------------------------------------------------------------ the voice-change evidence
def _speakers(word_split=True):
    sp = SessionSpeakers(FakeSpeakerEngine())
    sp.word_split = word_split
    return sp


def _feed(sp, parts):
    at = 0
    for value, seconds in parts:
        for _ in range(int(seconds * 10)):
            sp.feed(int(value).to_bytes(2, "little", signed=True) * 1600, at)
            at += 100
    return at


def test_one_clean_change_gives_a_plan_with_a_switch_estimate_near_the_truth():
    sp = _speakers()
    try:
        end = _feed(sp, [(A, 3.0), (B, 3.0)])
        res = sp.request_label("s1", 0, end).result(timeout=5)
        assert res.speaker_change is True and res.split is not None
        assert res.split.first_key != res.split.second_key and {res.split.first_key, res.split.second_key} <= {"remote-1", "remote-2"}
        assert abs(res.split.switch_ms - 3000) <= 600
    finally:
        sp.close()


def test_a_single_voice_or_a_disabled_feature_gives_no_plan():
    sp = _speakers()
    try:
        end = _feed(sp, [(A, 6.0)])
        res = sp.request_label("s1", 0, end).result(timeout=5)
        assert res.split is None and res.speaker_change is False
    finally:
        sp.close()
    off = _speakers(word_split=False)
    try:
        end = _feed(off, [(A, 3.0), (B, 3.0)])
        res = off.request_label("s1", 0, end).result(timeout=5)
        assert res.speaker_change is True and res.split is None       # still flagged as mixed, never split
    finally:
        off.close()


def test_three_voices_or_a_stray_window_are_not_split():
    sp = _speakers()
    try:
        end = _feed(sp, [(A, 2.0), (B, 2.0), (A, 2.0)])                 # A B A: two changes in one phrase
        res = sp.request_label("s1", 0, end).result(timeout=5)
        assert res.split is None
    finally:
        sp.close()


# ------------------------------------------------------------------ end to end (fake Whisper words, fake voices)
class WordEngine(FakeEngine):
    def __init__(self, text=TEXT, words=WORDS) -> None:
        super().__init__()
        self.text, self.words = text, words

    def transcribe(self, audio):
        return self.text

    def transcribe_words(self, audio):
        return self.text, [(w.text, w.start_s, w.end_s) for w in self.words]


def _offline_speaker_session(harness, tmp_path, engine, split: bool, delay_s: float = 0.0):
    svc, _ = service(engine=FakeSpeakerEngine(delay_s=delay_s))
    client, devices, stt, notes, repo = harness(speakers=svc, offline=provider(tmp_path, engine))
    enable(client)
    if split:
        assert client.patch(f"{U}/settings", json={"offline_word_split": True}).status_code == 200
    clk = clocked(client)
    r = client.post(f"{U}/consent", json={"accepted": True, "notice_version": "1", "mode": "offline", "mic_device_id": "mic:Fake Mic",
                                           "system_device_id": "system:Fake Speakers", "speaker_separation": True, "speaker_notice_version": "1"})
    assert r.status_code == 201, r.text
    s = client.post(f"{U}/recording/start", json={"receipt_id": r.json()["receipt_id"], "mode": "offline", "mic_device_id": "mic:Fake Mic",
                                                   "system_device_id": "system:Fake Speakers", "language": "en"})
    assert s.status_code == 200, s.text
    return client, devices, repo, clk, s.json()["session_id"]


def test_end_to_end_two_voices_in_one_phrase_become_two_lines_when_enabled(harness, tmp_path):
    client, devices, repo, clk, sid = _offline_speaker_session(harness, tmp_path, WordEngine(), split=True)
    play(devices, [((A, 3.0), (B, 3.0))], clk=clk)
    play(devices, [((0, 1.5),)], clk=clk)
    lines = wait_for(lambda: (lambda x: x if len(x) >= 2 else None)(remote(repo, sid)), timeout=10)
    assert lines, "the phrase was not split"
    lines = sorted(lines, key=lambda s: s.start_ms)
    assert " ".join(s.text for s in lines) == TEXT                    # every word, punctuation and the order are preserved
    assert lines[0].speaker_key != lines[1].speaker_key and all(not s.speaker_change for s in lines)
    assert lines[0].end_ms == lines[1].start_ms and lines[0].start_ms < lines[0].end_ms < lines[1].end_ms
    stop(client, sid)


def test_end_to_end_default_off_keeps_one_line_flagged_as_mixed(harness, tmp_path):
    client, devices, repo, clk, sid = _offline_speaker_session(harness, tmp_path, WordEngine(), split=False)
    play(devices, [((A, 3.0), (B, 3.0))], clk=clk)
    play(devices, [((0, 1.5),)], clk=clk)
    lines = wait_for(lambda: remote(repo, sid) or None, timeout=10)
    wait_for(lambda: remote(repo, sid)[0].speaker_key.startswith("remote"), timeout=10)
    lines = remote(repo, sid)
    assert len(lines) == 1 and lines[0].text == TEXT and lines[0].speaker_change is True
    stop(client, sid)


def test_end_to_end_inconsistent_words_fall_back_to_the_whole_phrase(harness, tmp_path):
    eng = WordEngine(words=WORDS[:5])                                  # word list does not cover the text
    client, devices, repo, clk, sid = _offline_speaker_session(harness, tmp_path, eng, split=True)
    play(devices, [((A, 3.0), (B, 3.0))], clk=clk)
    play(devices, [((0, 1.5),)], clk=clk)
    wait_for(lambda: remote(repo, sid) or None, timeout=10)
    wait_for(lambda: remote(repo, sid)[0].speaker_key.startswith("remote"), timeout=10)
    lines = remote(repo, sid)
    assert len(lines) == 1 and lines[0].text == TEXT and lines[0].speaker_change is True
    stop(client, sid)


def test_end_to_end_a_late_label_still_splits_the_stored_line_in_place(harness, tmp_path):
    client, devices, repo, clk, sid = _offline_speaker_session(harness, tmp_path, WordEngine(), split=True, delay_s=0.3)
    play(devices, [((A, 3.0), (B, 3.0))], clk=clk)
    play(devices, [((0, 1.5),)], clk=clk)
    first = wait_for(lambda: remote(repo, sid) or None, timeout=10)
    assert first, "the caption must not wait for the speaker label"
    lines = wait_for(lambda: (lambda x: x if len(x) >= 2 else None)(remote(repo, sid)), timeout=20)
    assert lines, "the late label did not split the line"
    lines = sorted(lines, key=lambda s: s.start_ms)
    assert " ".join(s.text for s in lines) == TEXT and lines[0].id == first[0].id      # the original line keeps its id
    assert lines[0].speaker_key != lines[1].speaker_key
    stop(client, sid)


# ------------------------------------------------------------------ stop-time correction of split phrases
def _labelled_split():
    sp = _speakers()
    end = _feed(sp, [(A, 3.0), (B, 3.0), (A, 3.0), (B, 3.0)])         # context so both voices are well established
    res = sp.request_label("s1", 0, 6000).result(timeout=5)
    assert res.split is not None
    return sp, res


def test_correction_labels_both_parts_of_an_applied_split_without_a_mixed_flag():
    sp, res = _labelled_split()
    sp.register_split("s1", "s2")
    sp.close()
    out = sp.correct(set())
    assert set(out) == {"s1", "s2"}
    assert out["s1"].key == res.split.first_key and out["s2"].key == res.split.second_key and out["s1"].key != out["s2"].key
    assert not out["s1"].speaker_change and not out["s2"].speaker_change


def test_correction_never_changes_a_user_assigned_part_and_unapplied_splits_behave_as_before():
    sp, _ = _labelled_split()
    sp.register_split("s1", "s2")
    sp.close()
    assert set(sp.correct({"s2"})) == {"s1"}                         # the user's assignment of the second part is final
    sp2, _ = _labelled_split()                                         # the split was not applied (words disagreed)
    sp2.close()
    out = sp2.correct(set())
    assert set(out) == {"s1"} and out["s1"].speaker_change is True    # whole phrase keeps its mixed marker


def test_end_to_end_stop_keeps_both_split_lines_with_their_own_speakers(harness, tmp_path):
    client, devices, repo, clk, sid = _offline_speaker_session(harness, tmp_path, WordEngine(), split=True)
    play(devices, [((A, 3.0), (B, 3.0))], clk=clk)
    play(devices, [((0, 1.5),)], clk=clk)
    lines = wait_for(lambda: (lambda x: x if len(x) >= 2 else None)(remote(repo, sid)), timeout=10)
    before = sorted(lines, key=lambda s: s.start_ms)
    stop(client, sid)
    after = sorted(remote(repo, sid), key=lambda s: s.start_ms)
    assert [(s.id, s.text, s.start_ms, s.end_ms) for s in after] == [(s.id, s.text, s.start_ms, s.end_ms) for s in before]
    assert after[0].speaker_key != after[1].speaker_key and all(s.speaker_key.startswith("remote-") for s in after)
    assert not any(s.speaker_change for s in after)
