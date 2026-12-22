"""Build the fixed test material for the live Gnani phrase-boundary experiment (bench venv).

Two clips, identical for every silence setting:
- ami_TS3003a_<a>_<b>.wav: a ~100 s excerpt of AMI test meeting TS3003a (real 4-person meeting,
  CC-BY-4.0) cut at silences, with reference turns (pyannote RTTM) and reference words (AMI IHM
  transcripts via the Hugging Face dataset viewer, CC-BY-4.0).
- hi_cv_3spk.wav: a ~60 s Hindi conversation of 3 Common Voice 19.0 speakers (CC0-1.0), normal
  gaps 0.3-1.2 s, with each clip's reference sentence.
Writes bench/data/gnani_live/<name>.wav and <name>.json. Audio peak-normalised to -6 dBFS
(similar to Vinxa's system-source level normaliser).
"""
from __future__ import annotations

import csv
import io
import json
import urllib.parse
from pathlib import Path

import numpy as np

from audio import SR, load, peak_normalize, save
from fetch_data import CV, get
from scenarios import load_ami, trim

DATA = Path(__file__).resolve().parents[1] / "data"
OUT = DATA / "gnani_live"
FILTER = ("https://datasets-server.huggingface.co/filter?dataset=edinburghcstr/ami&config=ihm&split=test"
          "&where={w}&offset={o}&length=100")


def ami_words(meeting: str) -> list[tuple[float, float, str, str]]:
    cache = DATA / "ami" / f"{meeting}.ihm.json"
    if cache.exists():
        return [tuple(x) for x in json.loads(cache.read_text(encoding="utf-8"))]
    rows, o, total = [], 0, None
    w = urllib.parse.quote(f"\"meeting_id\"='{meeting}'")
    while total is None or o < total:
        page = json.loads(get(FILTER.format(w=w, o=o)))
        total = page["num_rows_total"]
        for it in page["rows"]:
            r = it["row"]
            rows.append((float(r["begin_time"]), float(r["end_time"]), r["speaker_id"], r["text"]))
        o += 100
    rows.sort()
    cache.write_text(json.dumps(rows), encoding="utf-8")
    return rows


def ami_excerpt(meeting: str, length: float = 100.0) -> dict:
    sess, uem = load_ami(meeting)
    ref = sorted(sess.ref)
    # candidate cut points: times inside no reference turn
    def free(t):
        return all(not (s < t < e) for s, e, _ in ref)
    best = None
    for start in np.arange(uem[0] + 60, sess.duration - length - 60, 5.0):
        if not free(start):
            continue
        end = start + length
        while end < start + length + 15 and not free(end):
            end += 0.25
        if not free(end):
            continue
        inside = [r for r in ref if r[0] >= start and r[1] <= end]
        changes = sum(1 for a, b in zip(inside, inside[1:]) if a[2] != b[2])
        spk = len({r[2] for r in inside})
        score = changes + 10 * spk
        if best is None or score > best[0]:
            best = (score, start, end)
    _, a, b = best
    x = sess.audio[int((a - 0.5) * SR):int((b + 0.5) * SR)]
    turns = [(s - a + 0.5, e - a + 0.5, spk) for s, e, spk in ref if s >= a and e <= b]
    words = [(s - a + 0.5, e - a + 0.5, spk, t) for s, e, spk, t in ami_words(meeting)
             if (s + e) / 2 >= a and (s + e) / 2 <= b]
    return {"name": f"ami_{meeting}_{int(a)}_{int(b)}", "audio": x, "turns": turns, "words": words,
            "language": "en", "source": f"AMI {meeting} {a:.2f}-{b:.2f} s (Mix-Headset)"}


def hindi_conversation(length: float = 60.0, seed: int = 11) -> dict:
    root = DATA / "cv_hi"
    manifest = json.loads((root / "manifest.json").read_text())
    sent_cache = root / "sentences.json"
    if sent_cache.exists():
        sentences = json.loads(sent_cache.read_text(encoding="utf-8"))
    else:
        tsv = get(f"{CV}/transcript/hi/test.tsv").decode("utf-8")
        sentences = {Path(r["path"]).stem: r["sentence"]
                     for r in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE)}
        sent_cache.write_text(json.dumps(sentences, ensure_ascii=False), encoding="utf-8")
    rng = np.random.default_rng(seed)
    # speakers not used for tuning and with enough clips; 2 male + 1 unstated/female when possible
    spk = sorted(s for s, c in manifest.items() if len(c) >= 15)
    chosen = list(rng.choice(spk, 3, replace=False))
    queues = {s: [c for c in manifest[s]] for s in chosen}
    for s in chosen:
        rng.shuffle(queues[s])
    pos, prev, segs, turns, words = 0.5, None, [], [], []
    while pos < length:
        s = rng.choice([c for c in chosen if c != prev and queues[c]])
        clip = queues[s].pop()
        x = trim(load(root / clip["path"]))
        if len(x) < int(1.0 * SR):
            continue
        x = x / max(np.sqrt(np.mean(x ** 2)), 1e-6) * 10 ** (-26 / 20)
        segs.append((pos, x)); turns.append((pos, pos + len(x) / SR, s))
        words.append((pos, pos + len(x) / SR, s, sentences.get(clip["id"], "")))
        pos += len(x) / SR + float(rng.uniform(0.3, 1.2)); prev = s
    y = np.zeros(int((pos + 0.5) * SR), dtype=np.float32)
    for p, x in segs:
        y[int(p * SR):int(p * SR) + len(x)] += x
    return {"name": "hi_cv_3spk", "audio": y, "turns": turns, "words": words, "language": "hi",
            "source": "Common Voice 19.0 hi test, 3 speakers, gaps 0.3-1.2 s"}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for item in (ami_excerpt("TS3003a"), hindi_conversation()):
        x = peak_normalize(item.pop("audio"), -6.0)
        save(OUT / f"{item['name']}.wav", x)
        item["duration_s"] = len(x) / SR
        (OUT / f"{item['name']}.json").write_text(json.dumps(item, ensure_ascii=False, indent=1), encoding="utf-8")
        t = item["turns"]
        print(f"{item['name']}: {item['duration_s']:.1f} s, {len(t)} turns, {len({x[2] for x in t})} speakers, "
              f"{sum(1 for a, b in zip(t, t[1:]) if a[2] != b[2])} speaker changes, "
              f"gaps < 0.6 s: {sum(1 for a, b in zip(t, t[1:]) if b[0] - a[1] < 0.6)}; {item['source']}")


if __name__ == "__main__":
    main()
