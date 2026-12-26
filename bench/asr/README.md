# Offline transcription benchmark (Phase 2 research, benchmark stage only)

Isolated measurements of local speech recognition with [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (CTranslate2, CPU INT8).
It never touches the Vinxa app, its backend environment or its audio capture, uses no microphone, no Gnani and no notes provider, and blocks all
network access while it measures (the guard counts connection attempts; the result files record 0).

## Setup (separate environment, nothing from the app is changed)
```powershell
py -3.14 -m venv bench\asr\.venv
bench\asr\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r bench\asr\requirements-lock.txt
bench\asr\.venv\Scripts\python.exe bench\asr\fetch_models.py     # Systran tiny/base/small, ~712 MB, revision-pinned, size + SHA-256 verified
bench\asr\.venv\Scripts\python.exe bench\asr\build_sets.py       # test sets from audio already in bench\data (see bench\diarization\README.md)
bench\asr\.venv\Scripts\python.exe bench\asr\bench_batch.py accuracy --models tiny base small --beam 1 --tag acc_b1
bench\asr\.venv\Scripts\python.exe bench\asr\bench_stream.py prepare --minutes 25
bench\asr\.venv\Scripts\python.exe bench\asr\bench_stream.py run --model base --threads 4 --minutes 6 --speakers 1 --tag s1
bench\asr\.venv\Scripts\python.exe bench\asr\bench_attrib.py --model base --tag attrib_base
bench\asr\.venv\Scripts\python.exe bench\asr\report.py; bench\asr\.venv\Scripts\python.exe bench\asr\report_stream.py
```
Models, test audio and results are git-ignored (`bench/models`, `bench/data`, `bench/results`) and must never be committed.

## Files
| File | Purpose |
|---|---|
| `common.py` | network guard, resource monitor with a memory-pressure stop, text normalisation, WER/CER |
| `fetch_models.py` | pinned, verified model download |
| `build_sets.py` | English, Hindi, Hindi with English words, quiet, noisy, phone, short, AMI meeting, language-switch and non-speech sets |
| `bench_batch.py` | accuracy and speed (`accuracy`), language identification (`langid`), thread scaling (`threads`), hallucination on non-speech (`halluc`) |
| `bench_stream.py` | paced real-time two-stream benchmark (VAD endpointing, shared model, optional interim captions, concurrent production CAM++ service) |
| `bench_attrib.py` | phrase-level versus word-timestamp speaker attribution on mixed-speaker phrases |
| `notes_probe.py` | rule-based decisions / action items and extractive summary feasibility probe (no model) |
| `report.py`, `report_stream.py` | tables |

## Third-party material (downloaded at run time, not redistributed)
| Item | Source | Licence |
|---|---|---|
| faster-whisper 1.2.1, CTranslate2 4.9.4, PyAV 19.1.0, onnxruntime 1.32.0, tokenizers, huggingface-hub, jiwer, psutil, sherpa-onnx | PyPI | MIT / BSD-3-Clause / Apache-2.0 |
| Systran faster-whisper tiny, base, small (multilingual, converted from OpenAI Whisper) | Hugging Face `Systran/faster-whisper-*` | MIT |
| Test audio | LibriSpeech (CC-BY-4.0), Common Voice Hindi (CC0), AMI Meeting Corpus (CC-BY-4.0) | as listed in `bench/diarization/README.md` |
