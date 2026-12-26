"""Phase 2 benchmark: download the approved Systran faster-whisper models (Tier 1: tiny, base, small multilingual).
Pins the repository revision (commit SHA), verifies every file's size and the SHA-256 of model.bin against the
Hugging Face file metadata, and records what was actually downloaded. Models go to bench/models/whisper (git-ignored).

    bench\\asr\\.venv\\Scripts\\python.exe bench\\asr\\fetch_models.py
"""
from __future__ import annotations
import hashlib
import json
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "bench" / "models" / "whisper"
RESULTS = ROOT / "bench" / "results"
MODELS = {"tiny": "Systran/faster-whisper-tiny", "base": "Systran/faster-whisper-base", "small": "Systran/faster-whisper-small"}


def api(repo: str) -> dict:
    url = f"https://huggingface.co/api/models/{repo}?blobs=true"
    return json.load(urllib.request.urlopen(url, timeout=60))


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def main() -> None:
    from huggingface_hub import snapshot_download
    RESULTS.mkdir(parents=True, exist_ok=True)
    record = {}
    for name, repo in MODELS.items():
        meta = api(repo)
        revision = meta["sha"]
        dest = OUT / name
        t = time.perf_counter()
        snapshot_download(repo_id=repo, revision=revision, local_dir=str(dest))
        took = time.perf_counter() - t
        files = {}
        ok = True
        for s in meta["siblings"]:
            f = dest / s["rfilename"]
            if s["rfilename"].startswith(".") or not f.is_file():
                ok = ok and s["rfilename"].startswith(".")
                continue
            want = s.get("size")
            size_ok = want is None or f.stat().st_size == want
            sha_ok = None
            lfs = s.get("lfs")
            if lfs and lfs.get("sha256"):
                sha_ok = sha256(f) == lfs["sha256"]
            files[s["rfilename"]] = {"bytes": f.stat().st_size, "size_ok": size_ok, "sha256_ok": sha_ok}
            ok = ok and size_ok and sha_ok in (None, True)
        total = sum(v["bytes"] for v in files.values())
        record[name] = {"repo": repo, "revision": revision, "licence": [t for t in meta.get("tags", []) if t.startswith("license")],
                        "download_s": round(took, 1), "total_bytes": total, "files": files, "verified": ok}
        print(f"{name}: {total / 1e6:.1f} MB in {took:.0f} s, rev {revision[:10]}, verified={ok}")
        if not ok:
            sys.exit(f"{name}: verification failed")
    (RESULTS / "whisper_models.json").write_text(json.dumps(record, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
