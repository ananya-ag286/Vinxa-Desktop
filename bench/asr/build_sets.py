"""Build the Phase 2 test sets from audio that is already on disk (public, openly licensed; see bench/diarization/README.md).
Only reference TEXT for LibriSpeech is fetched (a few hundred KB from the dataset viewer API); no audio and no models.
Everything is passed through Vinxa's production LevelNormalizer first, because that is what any engine receives in the app.
Sets are written to bench/data/asr_sets (git-ignored).

    bench\\asr\\.venv\\Scripts\\python.exe bench\\asr\\build_sets.py
"""
from __future__ import annotations
import json
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DATA, ROOT, SETS, SR, load_wav, save_wav  # noqa: E402

sys.path.insert(0, str(ROOT / "backend"))
from app.audio.dsp import LevelNormalizer  # noqa: E402  (read-only import of the production normaliser; numpy only)
from scenarios import degrade, pink  # noqa: E402

ROWS = "https://datasets-server.huggingface.co/rows?dataset=openslr/librispeech_asr&config=clean&split=test&offset={o}&length=100"


def production_gain(x: np.ndarray) -> np.ndarray:
    norm, pcm = LevelNormalizer(), np.round(x * 32768)
    y = np.empty_like(pcm)
    for i in range(0, len(pcm), 1600):
        y[i:i + 1600] = norm.process(pcm[i:i + 1600])
    return (np.clip(y, -32768, 32767) / 32768).astype(np.float32)


def librispeech_texts() -> dict[str, str]:
    cache = DATA / "librispeech_test" / "texts.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    out, offset, total = {}, 0, None
    while total is None or offset < total:
        for attempt in range(4):
            try:
                page = json.load(urllib.request.urlopen(ROWS.format(o=offset), timeout=120))
                break
            except Exception:  # noqa: BLE001 - network retry
                time.sleep(3 * (attempt + 1))
        else:
            raise RuntimeError("could not fetch LibriSpeech reference text")
        total = page["num_rows_total"]
        out.update({r["row"]["id"]: r["row"]["text"] for r in page["rows"]})
        offset += 100
    cache.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


def write_set(name: str, lang: str, items: list[dict], note: str) -> None:
    d = SETS / name
    d.mkdir(parents=True, exist_ok=True)
    (SETS / f"{name}.json").write_text(json.dumps({"name": name, "lang": lang, "note": note, "items": items}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{name}: {len(items)} items, {sum(i['dur'] for i in items) / 60:.1f} min  ({note})")


def make(name: str, lang: str, clips: list[tuple[str, Path, str]], kind: str, note: str, gain_db: float = 0.0, seed: int = 11) -> None:
    rng = np.random.default_rng(seed)
    babble = None
    items = []
    for cid, path, ref in clips:
        x = load_wav(path)
        if kind != "clean":
            x = degrade(x, kind, rng, babble)
        if gain_db:
            x = x * 10 ** (gain_db / 20)
        x = production_gain(x)
        wav = SETS / name / f"{cid}.wav"
        save_wav(wav, x)
        items.append({"id": cid, "wav": str(wav), "ref": ref, "dur": len(x) / SR})
    write_set(name, lang, items, note)


def main() -> None:
    rng = np.random.default_rng(7)
    # ---------------- English (LibriSpeech test-clean, CC-BY-4.0): read speech, many speakers
    texts = librispeech_texts()
    ls = json.loads((DATA / "librispeech_test" / "manifest.json").read_text())
    pool = [(spk, c) for spk, cl in ls.items() for c in cl if c["id"] in texts]
    rng.shuffle(pool)
    clean = [(c["id"], DATA / "librispeech_test" / c["path"], texts[c["id"]]) for _, c in pool if 3.6 <= c["dur"] <= 14][:40]
    short = [(c["id"] + "_s", DATA / "librispeech_test" / c["path"], texts[c["id"]]) for _, c in pool if 2.0 <= c["dur"] < 3.6][:30]
    make("en_clean", "en", clean, "clean", "LibriSpeech test-clean, 3.6-14 s read utterances")
    make("en_short", "en", short, "clean", "LibriSpeech utterances of 2.0-3.6 s")
    make("en_quiet", "en", clean[:20], "clean", "quiet speaker: -32 dB before the production normaliser", gain_db=-32)
    make("en_noise10", "en", clean[:20], "noise10", "pink noise at 10 dB SNR")
    make("en_voip", "en", clean[:20], "voip", "VoIP-like band limit, 3% packet loss, limiter")
    make("en_phone", "en", clean[:20], "phone", "narrowband 8 kHz mu-law telephone")
    # ---------------- Hindi (Common Voice 19 Hindi test, CC0): volunteers' own microphones
    sent = json.loads((DATA / "cv_hi" / "sentences.json").read_text(encoding="utf-8"))
    cv = json.loads((DATA / "cv_hi" / "manifest.json").read_text(encoding="utf-8"))
    allc = [c for v in cv.values() for c in v if c["id"] in sent]
    rng.shuffle(allc)
    cvc = lambda c, suffix="": (c["id"] + suffix, DATA / "cv_hi" / c["path"], sent[c["id"]])  # noqa: E731
    hclean = [cvc(c) for c in allc if not c.get("latin") and 2.5 <= c["dur"] <= 10][:60]
    hshort = [cvc(c, "_s") for c in allc if not c.get("latin") and c["dur"] < 2.5][:30]
    hmixed = [cvc(c) for c in allc if c.get("latin")]
    make("hi_clean", "hi", hclean, "clean", "Common Voice Hindi, 2.5-10 s read sentences")
    make("hi_short", "hi", hshort, "clean", "Common Voice Hindi clips under 2.5 s")
    make("hi_noise10", "hi", hclean[:20], "noise10", "pink noise at 10 dB SNR")
    make("hi_phone", "hi", hclean[:20], "phone", "narrowband 8 kHz mu-law telephone")
    make("hi_quiet", "hi", hclean[:20], "clean", "quiet speaker: -32 dB before the production normaliser", gain_db=-32)
    make("hi_mixed", "hi", hmixed, "clean", "Hindi sentences that contain English words in Latin script (NOT authentic Hinglish conversation)")
    # ---------------- Real meeting (AMI TS3003a, CC-BY-4.0): 4 people, overlap, headset mix, utterance-level reference text
    ami = json.loads((DATA / "ami" / "TS3003a.ihm.json").read_text(encoding="utf-8"))
    x = load_wav(DATA / "ami" / "TS3003a.wav")
    a, b = 480.0, 1080.0
    seg = [(s, e, spk, t) for s, e, spk, t in ami if a <= s < b]
    seg.sort()
    wav = SETS / "ami_10min" / "ami_10min.wav"
    save_wav(wav, production_gain(x[int(a * SR):int(b * SR)]))
    write_set("ami_10min", "en", [{"id": "ami_10min", "wav": str(wav), "ref": " ".join(t for _, _, _, t in seg), "dur": b - a,
                                   "utterances": [(s - a, e - a, spk, t) for s, e, spk, t in seg]}],
              "AMI TS3003a minutes 8-18, headset mix, 4 speakers, overlapping speech; reference = utterances ordered by start time")
    g = json.loads((DATA / "gnani_live" / "ami_TS3003a_1335_1438.json").read_text(encoding="utf-8"))
    gw = SETS / "ami_gnani_excerpt" / "ami_gnani_excerpt.wav"
    save_wav(gw, production_gain(load_wav(DATA / "gnani_live" / "ami_TS3003a_1335_1438.wav")))
    write_set("ami_gnani_excerpt", "en", [{"id": "ami_gnani_excerpt", "wav": str(gw), "ref": " ".join(w[3] for w in g["words"]),
                                           "dur": g["duration_s"], "utterances": [(w[0], w[1], w[2], w[3]) for w in g["words"]]}],
              "104 s AMI excerpt that was also sent to Gnani in Phase 1.2 (comparison point)")
    # ---------------- language identification: single-language clips and a stream that switches language between utterances
    en = [i for i in json.loads((SETS / "en_clean.json").read_text(encoding="utf-8"))["items"]][:30]
    hi = [i for i in json.loads((SETS / "hi_clean.json").read_text(encoding="utf-8"))["items"]][:30]
    parts, refs, t = [], [], 0.0
    order = [("en", en[:3]), ("hi", hi[:3]), ("en", en[3:6]), ("hi", hi[3:6]), ("en", en[6:9]), ("hi", hi[6:9])]
    for lang, group in order:
        for it in group:
            y = load_wav(it["wav"])
            refs.append({"lang": lang, "start": t, "end": t + len(y) / SR, "text": it["ref"]})
            parts += [y, np.zeros(int(0.8 * SR), dtype=np.float32)]
            t += len(y) / SR + 0.8
    sw = SETS / "langswitch" / "langswitch.wav"
    save_wav(sw, np.concatenate(parts))
    write_set("langswitch", "mixed", [{"id": "langswitch", "wav": str(sw), "ref": "", "dur": t, "refs": refs}],
              "English and Hindi utterances alternating in blocks of 3 (language switches BETWEEN utterances, not inside them)")
    # ---------------- silence / hallucination material
    noise_dir = SETS / "nonspeech"
    noise_dir.mkdir(parents=True, exist_ok=True)
    save_wav(noise_dir / "silence_10min.wav", np.zeros(600 * SR, dtype=np.float32))
    pk = pink(600 * SR, np.random.default_rng(3))
    pk = pk / np.sqrt(np.mean(pk ** 2)) * 10 ** (-50 / 20)
    save_wav(noise_dir / "pink_minus50dB_10min.wav", production_gain(pk.astype(np.float32)))
    es, _ = __import__("scenarios").load_ami("ES2004a")
    busy = np.zeros(int(es.duration * SR) + 1, dtype=bool)
    for s, e, _ in es.ref:
        busy[max(0, int((s - 0.5) * SR)):int((e + 0.5) * SR)] = True
    quiet, run = [], 0
    for i, v in enumerate(busy):
        if not v:
            run += 1
        elif run:
            if run >= int(1.5 * SR):
                quiet.append(es.audio[i - run:i])
            run = 0
    room = np.concatenate(quiet)[:600 * SR] if quiet else np.zeros(1, dtype=np.float32)
    save_wav(noise_dir / "ami_roomtone.wav", production_gain(room))
    print(f"nonspeech: silence 10 min, pink noise -50 dB 10 min, AMI room tone {len(room) / SR / 60:.1f} min (no speaker active, 0.5 s margin)")


if __name__ == "__main__":
    main()
