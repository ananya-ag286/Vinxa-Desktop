"""Download openly licensed human speech for the speaker benchmark into bench/data.

Sources (all human speech, none of it the owner's):
- LibriSpeech test-clean and dev-clean (CC-BY-4.0, openslr/librispeech_asr via the Hugging Face
  dataset viewer API, per-utterance speaker_id). English read speech.
- Mozilla Common Voice 19.0 Hindi test split (CC0-1.0, mirror fsicoli/common_voice_19_0,
  per-clip anonymous client_id). Hindi read speech recorded on volunteers' own microphones.
- AMI Meeting Corpus ES2004a and TS3003a Mix-Headset (CC-BY-4.0, University of Edinburgh mirror)
  with reference RTTM/UEM from pyannote/AMI-diarization-setup (Apache-2.0). Real 4-person meetings
  with natural turn-taking and overlap. Dev meetings IS1008a and ES2011a are used only for tuning.
"""
from __future__ import annotations

import csv
import io
import json
import sys
import tarfile
import time
import urllib.request
from collections import defaultdict
from pathlib import Path

from audio import load, save

DATA = Path(__file__).resolve().parents[1] / "data"
ROWS = "https://datasets-server.huggingface.co/rows?dataset=openslr/librispeech_asr&config=clean&split={split}&offset={o}&length=100"
CV = "https://huggingface.co/datasets/fsicoli/common_voice_19_0/resolve/main"
AMI = "https://groups.inf.ed.ac.uk/ami/AMICorpusMirror/amicorpus/{m}/audio/{m}.Mix-Headset.wav"
AMI_REF = "https://raw.githubusercontent.com/pyannote/AMI-diarization-setup/main/only_words/{kind}/{split}/{m}.{ext}"
AMI_UEM = "https://raw.githubusercontent.com/pyannote/AMI-diarization-setup/main/uems/{split}/{m}.uem"


def get(url: str, retries: int = 4) -> bytes:
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(url, timeout=120) as r:
                return r.read()
        except Exception:  # noqa: BLE001 - network retry
            if attempt == retries - 1:
                raise
            time.sleep(3 * (attempt + 1))
    raise RuntimeError("unreachable")


def librispeech(split: str, per_speaker: int, out: Path) -> None:
    manifest = out / "manifest.json"
    if manifest.exists():
        print(f"librispeech {split}: present")
        return
    out.mkdir(parents=True, exist_ok=True)
    picked: dict[int, list] = defaultdict(list)
    offset, total = 0, None
    while total is None or offset < total:
        page = json.loads(get(ROWS.format(split=split, o=offset)))
        total = page["num_rows_total"]
        for item in page["rows"]:
            row = item["row"]
            spk = int(row["speaker_id"])
            if len(picked[spk]) >= per_speaker:
                continue
            dest = out / f"{row['id']}.wav"
            x = load(io.BytesIO(get(row["audio"][0]["src"])))
            if len(x) < 2 * 16000:  # keep turns of at least 2 s as source material
                continue
            save(dest, x)
            picked[spk].append({"id": row["id"], "path": dest.name, "dur": len(x) / 16000})
        offset += 100
        print(f"librispeech {split}: {offset}/{total} rows scanned, {sum(map(len, picked.values()))} clips")
    manifest.write_text(json.dumps({str(k): v for k, v in picked.items()}, indent=1))


def common_voice_hi(out: Path, min_clips: int = 15, per_speaker: int = 25, split: str = "test") -> None:
    manifest = out / "manifest.json"
    if manifest.exists():
        print(f"common voice hi {split}: present")
        return
    out.mkdir(parents=True, exist_ok=True)
    tsv = get(f"{CV}/transcript/hi/{split}.tsv").decode("utf-8")
    rows = list(csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE))
    by_spk: dict[str, list] = defaultdict(list)
    for r in rows:
        by_spk[r["client_id"]].append(r)
    keep = {c: rs[:per_speaker] for c, rs in by_spk.items() if len(rs) >= min_clips}
    wanted = {r["path"]: (c, r) for c, rs in keep.items() for r in rs}
    print(f"common voice hi: {len(keep)} speakers with >= {min_clips} clips; downloading test tar")
    tar_bytes = get(f"{CV}/audio/hi/{split}/hi_{split}_0.tar")
    picked: dict[str, list] = defaultdict(list)
    ids = {c: f"cv{i:02d}" for i, c in enumerate(sorted(keep))}
    with tarfile.open(fileobj=io.BytesIO(tar_bytes)) as tar:
        for member in tar.getmembers():
            name = Path(member.name).name
            if name not in wanted:
                continue
            client, r = wanted[name]
            x = load(io.BytesIO(tar.extractfile(member).read()))
            if len(x) < 1.5 * 16000:
                continue
            dest = out / f"{ids[client]}_{Path(name).stem}.wav"
            save(dest, x)
            picked[ids[client]].append({"id": Path(name).stem, "path": dest.name, "dur": len(x) / 16000,
                                        "gender": r.get("gender", ""), "latin": any(ch.isascii() and ch.isalpha() for ch in r["sentence"])})
    manifest.write_text(json.dumps(picked, indent=1))
    print(f"common voice hi: {sum(map(len, picked.values()))} clips from {len(picked)} speakers (client ids not stored)")


def ami(meetings: list[str], out: Path, split: str = "test") -> None:
    out.mkdir(parents=True, exist_ok=True)
    for m in meetings:
        wav = out / f"{m}.wav"
        if not wav.exists():
            print(f"ami {m}: downloading")
            x = load(io.BytesIO(get(AMI.format(m=m))))
            save(wav, x)
        for url, ext in ((AMI_REF.format(kind="rttms", split=split, m=m, ext="rttm"), "rttm"), (AMI_UEM.format(split=split, m=m), "uem")):
            dest = out / f"{m}.{ext}"
            if not dest.exists():
                dest.write_bytes(get(url))
        print(f"ami {m}: ready")


def main() -> int:
    librispeech("test", 14, DATA / "librispeech_test")
    librispeech("validation", 6, DATA / "librispeech_dev")
    common_voice_hi(DATA / "cv_hi")
    common_voice_hi(DATA / "cv_hi_dev", min_clips=10, split="dev")  # tuning only, speaker-disjoint from test
    ami(["ES2004a", "TS3003a"], DATA / "ami")
    ami(["IS1008a", "ES2011a"], DATA / "ami", split="dev")  # tuning only, never scored
    return 0


if __name__ == "__main__":
    sys.exit(main())
