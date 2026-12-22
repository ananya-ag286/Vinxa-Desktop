# Speaker separation benchmark (Phase 1.2, benchmark stage only)

Offline benchmark of local, CPU-only speaker labelling with [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx). It does not touch the Vinxa app, its backend environment or its audio capture. It uses only public, openly licensed recordings. It never records a microphone and never uses meeting audio.

## Setup (isolated environment)

```powershell
py -3.14 -m venv bench\.venv
bench\.venv\Scripts\python.exe -m pip install sherpa-onnx==2.0.4 numpy soundfile psutil
cd bench\diarization
..\.venv\Scripts\python.exe fetch_models.py   # ~76 MB, SHA-256 verified, into bench\models (git-ignored)
..\.venv\Scripts\python.exe fetch_data.py     # public test audio into bench\data (git-ignored)
..\.venv\Scripts\python.exe run_accuracy.py   # tune on dev data, score test data -> bench\results
..\.venv\Scripts\python.exe run_perf.py load campplus_zh_en
..\.venv\Scripts\python.exe run_perf.py paced_v2 campplus_zh_en 10
..\.venv\Scripts\python.exe report.py
```

Models, data and results are git-ignored and must never be committed.

## Files

| File | Purpose |
|---|---|
| `fetch_models.py` | Downloads the models from the official sherpa-onnx GitHub releases and verifies SHA-256 |
| `fetch_data.py` | Downloads public test audio |
| `audio.py` | Loading, resampling, pitch estimate |
| `scenarios.py` | Builds multi-speaker conversations with reference turns; VoIP, phone, noise and babble degradations |
| `segment.py` | Phrase boundaries: reference turns, or Silero VAD with Vinxa's Gnani settings |
| `labeler.py` | Candidate labelling algorithm: live online assignment + stop-time re-clustering (v1 phrase, v2 window) |
| `metrics.py` | Attribution accuracy, DER, speaker count, false speakers, merges, unknown/missed speech |
| `run_accuracy.py` | Tuning on dev data and evaluation on test data |
| `run_perf.py` | Load time, latency, real-time paced CPU/memory, stop-time clustering |
| `report.py`, `compare.py` | Tables |
| `gnani_material.py` | Stage 2: fixed test clips for the live Gnani experiment (AMI excerpt with reference words, Hindi Common Voice conversation) |
| `gnani_live.py` | Stage 2, **runs in the backend venv**: streams the clips through the real Vinxa Gnani adapter with an in-memory `x-min-silence-ms` override; hard 570 s budget guard with a ledger. Uses paid Gnani credits, owner approval required |
| `gnani_analyze.py`, `gnani_diag.py` | Stage 2: phrase boundaries, mixed phrases, ceilings, attribution, latency, WER/CER, readability; coverage by speech level |
| `run_v3.py`, `run_v3b.py` | Stage 2: calibrated v3 labeller (confidence margin, provisional speakers, refine-style stop correction), tuned on dev data only |
| `run_calibration.py` | Stage 2: precision/coverage trade-off of an Unknown Speaker confidence gate, threshold chosen on dev |
| `run_segmentation.py` | Stage 2: pyannote segmentation-3.0 for mixed-phrase, overlap and cleaner-unit detection |
| `perf_v3.py` | Stage 2: CPU of the v3 labelling logic |

Stage 2 also downloads the Common Voice Hindi **dev** split (speaker-disjoint from test, tuning only) and AMI IHM reference words for TS3003a (via the Hugging Face dataset viewer, CC-BY-4.0).

## Models (third-party, downloaded at run time, not redistributed)

| Model | Source | Licence |
|---|---|---|
| 3D-Speaker CAM++ zh/en `3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx` | sherpa-onnx release `speaker-recongition-models`; original ModelScope `iic/speech_campplus_sv_zh_en_16k-common_advanced` | Apache-2.0 |
| NVIDIA NeMo TitaNet-S `nemo_en_titanet_small.onnx` | sherpa-onnx release `speaker-recongition-models`; original NGC `nvidia/nemo/titanet_small` 1.19.0 | NeMo Toolkit licence (Apache-2.0) per the NGC model card |
| pyannote segmentation-3.0 (ONNX) | sherpa-onnx release `speaker-segmentation-models` | MIT (CNRS) |
| Silero VAD `silero_vad.onnx` | sherpa-onnx release `asr-models`; original snakers4/silero-vad | MIT |

## Test audio (public, not the owner's)

| Data | Licence | Use |
|---|---|---|
| LibriSpeech test-clean / dev-clean (V. Panayotov et al., 2015), via `openslr/librispeech_asr` | CC-BY-4.0 | English read speech; dev-clean for tuning only |
| Mozilla Common Voice 19.0 Hindi test split, mirror `fsicoli/common_voice_19_0` | CC0-1.0 | Hindi read speech on volunteers' own microphones; speakers identified only by an anonymous per-dataset index |
| AMI Meeting Corpus (J. Carletta et al., 2005) ES2004a, TS3003a (test) and IS1008a, ES2011a (dev, tuning only), Mix-Headset | CC-BY-4.0 | Real 4-person meetings |
| AMI reference RTTM/UEM from `pyannote/AMI-diarization-setup` (only_words) | Apache-2.0 | Reference annotations |
