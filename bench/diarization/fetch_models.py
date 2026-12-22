"""Download the benchmark models into bench/models and verify their SHA-256.

Sources are the official sherpa-onnx GitHub releases. Expected hashes come from the GitHub
release digest or the Hugging Face LFS object id of the same file (checked 2026-12-21).
"""
from __future__ import annotations

import hashlib
import sys
import tarfile
import urllib.request
from pathlib import Path

MODELS_DIR = Path(__file__).resolve().parents[1] / "models"
GH = "https://github.com/k2-fsa/sherpa-onnx/releases/download"

MODELS = [
    # (file name, url, sha256, licence, upstream)
    ("nemo_en_titanet_small.onnx", f"{GH}/speaker-recongition-models/nemo_en_titanet_small.onnx",
     "ad4a1802485d8b34c722d2a9d04249662f2ece5d28a7a039063ca22f515a789e",
     "Apache-2.0 (NeMo Toolkit licence, per NGC model card nvidia/nemo/titanet_small 1.19.0)",
     "NVIDIA NeMo TitaNet-S"),
    ("3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx",
     f"{GH}/speaker-recongition-models/3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx",
     "53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b",
     "Apache-2.0 (ModelScope iic/speech_campplus_sv_zh_en_16k-common_advanced)",
     "Alibaba 3D-Speaker CAM++ zh/en"),
    ("sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
     f"{GH}/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2",
     None,  # archive: the extracted model.onnx is verified instead
     "MIT (pyannote/segmentation-3.0)", "pyannote segmentation-3.0"),
    ("silero_vad.onnx", f"{GH}/asr-models/silero_vad.onnx",
     "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6",
     "MIT (snakers4/silero-vad)", "Silero VAD"),
]
SEGMENTATION_ONNX_SHA256 = "220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    total = 0
    for name, url, expected, licence, upstream in MODELS:
        dest = MODELS_DIR / name
        if not dest.exists():
            print(f"downloading {name}")
            tmp = dest.with_suffix(dest.suffix + ".part")
            urllib.request.urlretrieve(url, tmp)
            tmp.replace(dest)
        size = dest.stat().st_size
        total += size
        if expected:
            actual = sha256(dest)
            if actual != expected:
                dest.unlink()
                print(f"FAIL {name}: sha256 {actual} != {expected}")
                return 1
        print(f"OK   {name} {size / 1e6:.2f} MB  {licence}  [{upstream}]")
    archive = MODELS_DIR / "sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"
    seg = MODELS_DIR / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"
    if not seg.exists():
        with tarfile.open(archive) as tar:
            tar.extractall(MODELS_DIR, filter="data")
    if sha256(seg) != SEGMENTATION_ONNX_SHA256:
        print("FAIL segmentation model.onnx sha256 mismatch")
        return 1
    print(f"OK   {seg.relative_to(MODELS_DIR)} sha256 verified")
    print(f"total download {total / 1e6:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
