"""Paced real-time streaming benchmark for offline transcription (isolated; never imported by the app).

Models what Vinxa would do offline: two sources (microphone and computer audio) arrive in 100 ms chunks at real-time
cadence; a Silero VAD (sherpa-onnx, the dependency the speaker feature already uses) ends a phrase after 0.4 s (remote) or
0.6 s (microphone) of silence, at most 15 s; phrases are queued for one shared Whisper model (CPU INT8). Optionally a growing
phrase is re-transcribed every second to show interim captions, and the production CAM++ speaker service (backend/app/speakers,
imported read-only) labels the remote phrases at the same time.

    prepare:  bench_stream.py prepare --minutes 25
    run:      bench_stream.py run --model base --threads 4 --workers 1 --instances 1 --minutes 6 --interim 0 --speakers 1 --tag s_base

Network is blocked. The run stops itself if the machine is under severe memory pressure.
"""
from __future__ import annotations
import argparse
import json
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

os.environ["VINXA_BENCH_NORMAL_PRIORITY"] = "1"   # streaming runs at the app's normal priority: responsiveness is part of the test
sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DATA, MODELS, ROOT, SETS, SR, Monitor, StopExperiment, block_network, load_model, load_wav, network_attempts, release, save_wav, wer_cer, write_json  # noqa: E402

REMOTE_WAV, MIC_WAV, MIC_REFS = SETS / "stream_remote.wav", SETS / "stream_mic.wav", SETS / "stream_mic_refs.json"
CHUNK = 1600  # 100 ms, the capture cadence


# ------------------------------------------------------------------ sources
def prepare(minutes: float) -> None:
    sys.path.insert(0, str(ROOT / "backend"))
    from build_sets import production_gain
    import scenarios
    from scenarios import trim
    parts, total = [], 0.0
    for m in ("ES2004a", "TS3003a", "ES2011a", "IS1008a"):
        s, _ = scenarios.load_ami(m)
        parts.append(s.audio)
        total += s.duration
        if total >= minutes * 60:
            break
    save_wav(REMOTE_WAV, production_gain(np.concatenate(parts)[: int(minutes * 60 * SR)]))
    texts = json.loads((DATA / "librispeech_test" / "texts.json").read_text(encoding="utf-8"))
    man = json.loads((DATA / "librispeech_test" / "manifest.json").read_text())
    pool = [c for v in man.values() for c in v if c["id"] in texts and 3.0 <= c["dur"] <= 12]
    rng = np.random.default_rng(5)
    rng.shuffle(pool)
    out, refs, t, k = [np.zeros(int(2 * SR), dtype=np.float32)], [], 2.0, 0
    while t < minutes * 60 - 15 and k < len(pool):
        c = pool[k]; k += 1
        x = trim(load_wav(DATA / "librispeech_test" / c["path"]))
        gap = float(rng.uniform(3.0, 9.0))
        refs.append({"start": t, "end": t + len(x) / SR, "text": texts[c["id"]]})
        out += [x, np.zeros(int(gap * SR), dtype=np.float32)]
        t += len(x) / SR + gap
    audio = np.concatenate(out)[: int(minutes * 60 * SR)]
    save_wav(MIC_WAV, production_gain(audio))
    MIC_REFS.write_text(json.dumps(refs), encoding="utf-8")
    print(f"remote {REMOTE_WAV.stat().st_size / 1e6:.0f} MB, mic {len(refs)} utterances over {t / 60:.1f} min")


# ------------------------------------------------------------------ queue and workers
@dataclass
class Job:
    kind: str                       # final | interim
    stream: str
    audio: np.ndarray
    phrase: int
    end_wall: float                 # wall time of the last audio sample in this job
    phrase_start_wall: float
    enq: float = 0.0
    start_ms: int = 0
    end_ms: int = 0


class JobQueue:
    """Finals first (FIFO, never dropped); one pending interim per stream (newest wins); stale interims are skipped."""

    def __init__(self) -> None:
        self.finals: list[Job] = []
        self.interims: dict[str, Job] = {}
        self.cv = threading.Condition()
        self.closed = False
        self.superseded = 0
        self.stale = 0
        self.max_depth = 0

    def put(self, j: Job) -> None:
        j.enq = time.perf_counter()
        with self.cv:
            if j.kind == "final":
                self.finals.append(j)
            else:
                if j.stream in self.interims:
                    self.superseded += 1
                self.interims[j.stream] = j
            self.max_depth = max(self.max_depth, len(self.finals) + len(self.interims))
            self.cv.notify()

    def get(self) -> Job | None:
        with self.cv:
            while True:
                if self.finals:
                    return self.finals.pop(0)
                if self.interims:
                    s, j = max(self.interims.items(), key=lambda kv: kv[1].enq)
                    del self.interims[s]
                    if time.perf_counter() - j.enq > 3.0:
                        self.stale += 1
                        continue
                    return j
                if self.closed:
                    return None
                self.cv.wait(0.2)

    def depth(self) -> tuple[int, float, float]:
        with self.cv:
            jobs = self.finals + list(self.interims.values())
            now = time.perf_counter()
            return len(jobs), (max((now - j.enq for j in jobs), default=0.0)), sum(len(j.audio) / SR for j in self.finals)

    def close(self) -> None:
        with self.cv:
            self.closed = True
            self.cv.notify_all()


class Engine:
    """One or more loaded Whisper models; streams map to instances. Language is fixed or auto-detected per phrase."""

    def __init__(self, size: str, threads: int, workers: int, instances: int, lang: str | None) -> None:
        self.models = [load_model(size, threads, workers) for _ in range(instances)]
        self.lang = lang

    def model_for(self, stream: str):
        return self.models[0] if len(self.models) == 1 else self.models[0 if stream == "remote" else 1]

    def run(self, stream: str, audio: np.ndarray) -> tuple[str, str]:
        segs, info = self.model_for(stream).transcribe(audio, language=self.lang, beam_size=1, best_of=1, temperature=0.0,
                                                       condition_on_previous_text=False, without_timestamps=True,
                                                       no_speech_threshold=0.6, vad_filter=False)
        return " ".join(s.text.strip() for s in segs).strip(), info.language


# ------------------------------------------------------------------ one audio source
class Source:
    def __init__(self, name: str, audio: np.ndarray, silence: float, queue: JobQueue, rec: "Recorder", interim_s: float | None, speakers=None):
        import sherpa_onnx
        self.name, self.audio, self.q, self.rec, self.interim_s, self.speakers = name, audio, queue, rec, interim_s, speakers
        cfg = sherpa_onnx.VadModelConfig()
        cfg.silero_vad.model = str(MODELS / "silero_vad.onnx")
        cfg.silero_vad.threshold, cfg.silero_vad.min_silence_duration = 0.6, silence
        cfg.silero_vad.min_speech_duration, cfg.silero_vad.max_speech_duration, cfg.silero_vad.window_size = 0.25, 15.0, 512
        cfg.sample_rate = SR
        self.vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=60)
        self.phrase = 0
        self.late: list[float] = []

    def run(self, t0: float) -> None:
        in_speech, onset, last_interim = False, 0, 0.0
        pcm_all = None
        n = len(self.audio)
        for i in range(0, n, CHUNK):
            due = t0 + i / SR
            wait = due - time.perf_counter()
            if wait > 0:
                time.sleep(wait)
            self.late.append(max(0.0, time.perf_counter() - due))
            chunk = np.ascontiguousarray(self.audio[i:i + CHUNK])
            if self.speakers is not None:
                self.speakers.feed(np.round(chunk * 32768).astype("<i2").tobytes(), int((time.perf_counter() - t0) * 1000))
            self.vad.accept_waveform(chunk)
            now_s = (i + len(chunk)) / SR
            speaking = self.vad.is_speech_detected()
            if speaking and not in_speech:
                in_speech, onset, last_interim = True, max(0, i + len(chunk) - int(0.4 * SR)), now_s
            elif not speaking and in_speech and self.vad.empty():
                pass
            if in_speech and self.interim_s and now_s - last_interim >= self.interim_s and (i + len(chunk) - onset) / SR >= 1.0:
                last_interim = now_s
                lo = max(onset, i + len(chunk) - int(10 * SR))
                self.q.put(Job("interim", self.name, self.audio[lo:i + len(chunk)].copy(), self.phrase, t0 + now_s, t0 + onset / SR))
            while not self.vad.empty():
                seg = self.vad.front
                s, e = seg.start, seg.start + len(seg.samples)
                samples = np.array(seg.samples, dtype=np.float32)   # copy before pop(): the segment is freed by pop
                self.vad.pop()
                self.rec.endpoint(self.name, self.phrase, t0 + e / SR, time.perf_counter())
                self.q.put(Job("final", self.name, samples, self.phrase, t0 + e / SR, t0 + s / SR,
                               start_ms=int(s / SR * 1000), end_ms=int(e / SR * 1000)))
                self.phrase += 1
                in_speech = self.vad.is_speech_detected()
        self.vad.flush()
        while not self.vad.empty():
            seg = self.vad.front
            s, e = seg.start, seg.start + len(seg.samples)
            samples = np.array(seg.samples, dtype=np.float32)
            self.vad.pop()
            self.q.put(Job("final", self.name, samples, self.phrase, t0 + e / SR, t0 + s / SR,
                           start_ms=int(s / SR * 1000), end_ms=int(e / SR * 1000)))
            self.phrase += 1


class Recorder:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.finals: list[dict] = []
        self.interims: list[dict] = []
        self.endpoints: dict[tuple[str, int], float] = {}

    def endpoint(self, stream: str, phrase: int, audio_end_wall: float, now: float) -> None:
        with self.lock:
            self.endpoints[(stream, phrase)] = now - audio_end_wall   # time the VAD needed after the last speech sample

    def add(self, row: dict) -> None:
        with self.lock:
            (self.finals if row["kind"] == "final" else self.interims).append(row)


def pct(a, q):
    return float(np.percentile(a, q)) if len(a) else None


def stats(a):
    return {"n": len(a), "p50": pct(a, 50), "p90": pct(a, 90), "p99": pct(a, 99), "max": float(max(a)) if len(a) else None}


# ------------------------------------------------------------------ run
def run(args) -> None:
    block_network()
    remote_path = REMOTE_WAV if args.remote == "long" else SETS / "ami_10min" / "ami_10min.wav"   # ami10: TS3003a minutes 8-18, dense 4-person talk
    remote = load_wav(remote_path)[: int(args.minutes * 60 * SR)]
    mic = load_wav(MIC_WAV)[: int(args.minutes * 60 * SR)]
    refs = [r for r in json.loads(MIC_REFS.read_text()) if r["end"] <= args.minutes * 60]
    streams = {"remote": (remote, 0.4)} | ({"mic": (mic, 0.6)} if args.streams == 2 else {})
    result = {"args": vars(args)}
    with Monitor(interval=1.0, min_available_mb=args.min_available_mb) as mon:
        t = time.perf_counter()
        engine = Engine(args.model, args.threads, args.workers, args.instances, None if args.lang == "auto" else args.lang)
        result["model_load_s"] = time.perf_counter() - t
        rss_loaded = mon.proc.memory_info().rss
        # warm-up: first call allocates buffers; the app would pay this once per session
        t = time.perf_counter()
        engine.run("remote", remote[: 3 * SR])
        if args.instances > 1:
            engine.run("mic", remote[: 3 * SR])
        result["warmup_first_call_s"] = time.perf_counter() - t
        q, rec = JobQueue(), Recorder()
        speakers = None
        if args.speakers:
            sys.path.insert(0, str(ROOT / "backend"))
            from app.speakers import SpeakerService
            svc = SpeakerService(MODELS / "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx", True)
            t = time.perf_counter()
            svc.engine()
            result["campp_load_s"] = time.perf_counter() - t
            speakers = svc.create_session()
        label_futs: list = []
        stop = threading.Event()
        decode_busy = [0.0]

        def worker() -> None:
            while True:
                j = q.get()
                if j is None:
                    return
                ts = time.perf_counter()
                text, lang = engine.run(j.stream, j.audio)
                td = time.perf_counter()
                with rec.lock:
                    decode_busy[0] += td - ts
                rec.add({"kind": j.kind, "stream": j.stream, "phrase": j.phrase, "text": text, "lang": lang, "audio_s": len(j.audio) / SR,
                         "latency_s": td - j.end_wall, "queue_s": ts - j.enq, "decode_s": td - ts, "first_wall": j.phrase_start_wall,
                         "emit_wall": td, "endpoint_s": rec.endpoints.get((j.stream, j.phrase), 0.0)})
                if j.kind == "final" and j.stream == "remote" and speakers is not None and text:
                    label_futs.append(speakers.request_label(f"p{j.phrase}", j.start_ms, j.end_ms))

        n_workers = max(1, args.workers if args.instances == 1 else args.instances)
        threads = [threading.Thread(target=worker, daemon=True) for _ in range(n_workers)]
        qlog: list[tuple[float, int, float, float]] = []

        def sampler() -> None:
            while not stop.wait(0.5):
                d, age, backlog_s = q.depth()
                qlog.append((time.perf_counter() - t0, d, age, backlog_s))

        t0 = time.perf_counter() + 1.0
        sources = [Source(n, a, s, q, rec, args.interim_s if args.interim else None, speakers if n == "remote" else None)
                   for n, (a, s) in streams.items()]
        feeders = [threading.Thread(target=src.run, args=(t0,), daemon=True) for src in sources]
        for th in threads + feeders + [threading.Thread(target=sampler, daemon=True)]:
            th.start()
        try:
            while any(f.is_alive() for f in feeders):
                time.sleep(1.0)
                mon.check()
            end_audio = time.perf_counter()
            drain_deadline = end_audio + 90
            while q.depth()[0] and time.perf_counter() < drain_deadline:
                time.sleep(0.2)
            result["drain_after_end_s"] = time.perf_counter() - end_audio
            result["undrained_jobs"] = q.depth()[0]
        except StopExperiment as e:
            result["stopped_by_guard"] = str(e)
        finally:
            stop.set()
            q.close()
            for th in threads:
                th.join(timeout=15)
        wall = time.perf_counter() - t0
        if speakers is not None:
            for f in label_futs:
                try:
                    f.result(timeout=10)
                except Exception:  # noqa: BLE001
                    pass
            st = speakers.stats
            result["speakers"] = {"label_wait_ms_p50": pct(st.label_ms, 50), "label_wait_ms_p95": pct(st.label_ms, 95), "labels": len(st.label_ms),
                                  "labels_dropped": st.labels_dropped, "windows": st.windows, "windows_dropped": st.windows_dropped,
                                  "speakers_found": len({f.result().key for f in label_futs if f.done() and not f.exception()})}
            speakers.close(); speakers.release()
        result["resources"] = mon.summary()
        result["rss_added_by_model_mb"] = (rss_loaded - mon.rss0) / 1e6
    # ---------------- analysis
    fin, inter = rec.finals, rec.interims
    res = result
    res["wall_s"] = wall
    res["decode_utilisation"] = decode_busy[0] / (args.minutes * 60) / max(1, n_workers)
    res["decode_busy_s"] = decode_busy[0]
    res["final_latency_after_phrase_end_s"] = stats([f["latency_s"] for f in fin])
    res["final_endpoint_wait_s"] = stats([f["endpoint_s"] for f in fin])
    res["final_queue_wait_s"] = stats([f["queue_s"] for f in fin])
    res["final_decode_s"] = stats([f["decode_s"] for f in fin])
    res["final_rtf_per_call"] = stats([f["decode_s"] / f["audio_s"] for f in fin if f["audio_s"] > 0])
    res["phrases"] = {s: sum(1 for f in fin if f["stream"] == s) for s in streams}
    res["empty_finals"] = sum(1 for f in fin if not f["text"])
    if inter:
        res["interim_latency_s"] = stats([i["latency_s"] for i in inter])
        first = {}
        for i in sorted(inter, key=lambda r: r["emit_wall"]):
            first.setdefault((i["stream"], i["phrase"]), i["emit_wall"] - i["first_wall"])
        res["time_to_first_interim_from_speech_start_s"] = stats(list(first.values()))
        by: dict[tuple[str, int], list[str]] = {}
        for i in sorted(inter, key=lambda r: r["emit_wall"]):
            by.setdefault((i["stream"], i["phrase"]), []).append(i["text"])
        stab = []
        for seq in by.values():
            for a, b in zip(seq, seq[1:]):
                x, y = a.split(), b.split()
                k = 0
                while k < min(len(x), len(y)) and x[k] == y[k]:
                    k += 1
                if x:
                    stab.append(k / len(x))
        res["interim_prefix_stability"] = {"pairs": len(stab), "mean_words_kept": float(np.mean(stab)) if stab else None}
    ql = np.array(qlog) if qlog else np.zeros((0, 4))
    if len(ql):
        h = len(ql) // 2
        slope = float(np.polyfit(ql[:, 0], ql[:, 3], 1)[0]) if len(ql) > 4 else 0.0
        res["queue"] = {"max_depth": q.max_depth, "max_oldest_job_age_s": float(ql[:, 2].max()), "max_backlog_audio_s": float(ql[:, 3].max()),
                        "backlog_audio_slope_s_per_s": slope, "first_half_mean_backlog_s": float(ql[:h, 3].mean()) if h else 0.0,
                        "second_half_mean_backlog_s": float(ql[h:, 3].mean()) if h else 0.0, "interims_superseded": q.superseded,
                        "interims_stale_skipped": q.stale}
    res["feeder_lateness_ms"] = {s.name: {"p99": 1000 * pct(s.late, 99), "max": 1000 * max(s.late)} for s in sources}
    res["feeder_late_gt_250ms"] = {s.name: int(sum(1 for v in s.late if v > 0.25)) for s in sources}
    if "mic" in streams:
        hyp = " ".join(f["text"] for f in sorted(fin, key=lambda r: r["emit_wall"]) if f["stream"] == "mic")
        res["mic_wer"] = wer_cer([" ".join(r["text"] for r in refs)], [hyp], "en")
    res["languages_detected"] = {l: sum(1 for f in fin if f["lang"] == l) for l in {f["lang"] for f in fin}}
    res["sample_finals"] = [{"stream": f["stream"], "text": f["text"][:120], "latency_s": round(f["latency_s"], 2)} for f in fin[:6]]
    res["network_attempts"] = network_attempts()
    p = write_json(f"{args.tag}.json", res)
    lat = res["final_latency_after_phrase_end_s"]
    print(f"{args.tag}: finals {len(fin)} latency p50 {lat['p50']:.2f}s p90 {lat['p90']:.2f}s max {lat['max']:.2f}s | util {res['decode_utilisation']:.2f} | "
          f"backlog max {res['queue']['max_backlog_audio_s']:.1f}s slope {res['queue']['backlog_audio_slope_s_per_s']:.3f} | "
          f"cpu {res['resources']['proc_cpu_pct_of_system_avg']:.0f}% rss+ {res['resources']['rss_added_peak_mb']:.0f} MB | tripped {res['resources']['tripped']}", flush=True)
    release(engine.models)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["prepare", "run"])
    ap.add_argument("--minutes", type=float, default=6)
    ap.add_argument("--model", default="base")
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--instances", type=int, default=1)
    ap.add_argument("--streams", type=int, default=2)
    ap.add_argument("--interim", type=int, default=0)
    ap.add_argument("--interim-s", type=float, default=1.0)
    ap.add_argument("--speakers", type=int, default=1)
    ap.add_argument("--lang", default="en")
    ap.add_argument("--remote", choices=["ami10", "long"], default="ami10")
    ap.add_argument("--min-available-mb", type=float, default=700)
    ap.add_argument("--tag", default="stream")
    a = ap.parse_args()
    prepare(a.minutes) if a.mode == "prepare" else run(a)


if __name__ == "__main__":
    main()
