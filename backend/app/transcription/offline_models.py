"""Offline transcription model pack (Phase 2): Whisper base (faster-whisper, CPU INT8) and the Silero VAD.

A fixed list of files with sizes and SHA-256 checksums. Nothing is downloaded without the user's confirmation, files go
to a `.part` file that is promoted only after the size and checksum match, a verified pack is reused, a pack can also be
imported from a folder (verified, copied), and removal is refused while an offline recording uses it. Pure Python; the
heavy dependencies (faster-whisper, sherpa-onnx) are optional and checked separately by the provider.
"""
from __future__ import annotations
import hashlib
import os
import shutil
import threading
from pathlib import Path
from typing import Callable, Iterator

from ..errors import ApiError

REV = "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66"   # Systran/faster-whisper-base, MIT
HF = f"https://huggingface.co/Systran/faster-whisper-base/resolve/{REV}"
VAD_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"   # MIT (snakers4/silero-vad)
# (relative path, url, bytes, sha256)
FILES: list[tuple[str, str, int, str]] = [
    ("whisper-base/config.json", f"{HF}/config.json", 2309, "56a6d8110d311f19c8f0471e562832c7527f146b567275bfca59fcf7c184da9a"),
    ("whisper-base/model.bin", f"{HF}/model.bin", 145217532, "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9"),
    ("whisper-base/tokenizer.json", f"{HF}/tokenizer.json", 2203239, "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab"),
    ("whisper-base/vocabulary.txt", f"{HF}/vocabulary.txt", 459861, "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913"),
    ("silero_vad.onnx", VAD_URL, 643854, "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6"),
]
TOTAL_BYTES = sum(f[2] for f in FILES)
NAME = "Whisper base (multilingual, INT8) + Silero VAD"
LICENCE = "MIT"
ATTRIBUTION = ("OpenAI Whisper (MIT), converted to CTranslate2 by Systran (faster-whisper-base); Silero VAD (MIT, snakers4/silero-vad) "
               "as packaged by sherpa-onnx (k2-fsa).")
Fetch = Callable[[str], Iterator[bytes]]


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def httpx_fetch(url: str) -> Iterator[bytes]:
    import httpx
    with httpx.stream("GET", url, follow_redirects=True, timeout=httpx.Timeout(30.0, read=60.0)) as r:
        if r.url.scheme != "https":
            raise ApiError(502, "MODEL_DOWNLOAD_FAILED", "The download was redirected to an insecure address and was refused.")
        r.raise_for_status()
        yield from r.iter_bytes(1 << 17)


class OfflineModels:
    def __init__(self, models_dir: Path, fetch: Fetch = httpx_fetch, files: list[tuple[str, str, int, str]] | None = None) -> None:
        self.dir = Path(models_dir)
        self.fetch = fetch
        self.files = files or FILES            # tests pass tiny files; production always uses the pinned list
        self.size = sum(f[2] for f in self.files)
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._state, self._done, self._error = "not_installed", 0, None
        self._verified_cache: dict[str, tuple[int, float]] = {}
        self._in_use: Callable[[], bool] = lambda: False
        for p in self.dir.rglob("*.part") if self.dir.exists() else []:   # leftovers of an interrupted download
            p.unlink(missing_ok=True)

    def bind(self, in_use: Callable[[], bool]) -> None:
        self._in_use = in_use

    @property
    def whisper_dir(self) -> Path:
        return self.dir / "whisper-base"

    @property
    def vad_path(self) -> Path:
        return self.dir / "silero_vad.onnx"

    # ---------------------------------------------------------------- verification
    def _file_ok(self, rel: str, size: int, sha: str, full: bool) -> bool:
        p = self.dir / rel
        try:
            st = p.stat()
        except OSError:
            return False
        if st.st_size != size:
            return False
        if not full and self._verified_cache.get(rel) == (st.st_size, st.st_mtime):
            return True
        if sha256_of(p) != sha:
            return False
        self._verified_cache[rel] = (st.st_size, st.st_mtime)
        return True

    def verified(self) -> bool:
        with self._lock:
            return all(self._file_ok(rel, size, sha, False) for rel, _, size, sha in self.files)

    def status(self) -> dict:
        with self._lock:
            installed = self.state_installed()
            state = "ready" if installed and self._state not in ("downloading", "verifying") else self._state
            if installed and state == "not_installed":
                state = "ready"
            return {"state": state, "installed": installed, "downloaded_bytes": self.size if installed else self._done,
                    "size_bytes": self.size, "error": self._error, "name": NAME, "source_url": HF, "licence": LICENCE,
                    "licence_url": "https://opensource.org/license/mit", "attribution": ATTRIBUTION, "sha256": "per-file (see pack)",
                    "runs_locally": True, "in_use": self._in_use()}

    def state_installed(self) -> bool:
        # only pays the checksum cost once per file (cached by size + modification time)
        return self._state not in ("downloading", "verifying") and self.verified()

    # ---------------------------------------------------------------- download
    def start_download(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            if self.verified():
                self._state, self._error = "ready", None
                return
            self._cancel.clear()
            self._state, self._done, self._error = "downloading", 0, None
            self._thread = threading.Thread(target=self._download, name="offline-model-download", daemon=True)
            self._thread.start()

    def _download(self) -> None:
        try:
            for rel, url, size, sha in self.files:
                if self._cancel.is_set():
                    raise InterruptedError
                dest, part = self.dir / rel, self.dir / (rel + ".part")
                if self._file_ok(rel, size, sha, True):
                    self._done += size
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                h, n = hashlib.sha256(), 0
                with part.open("wb") as f:
                    for block in self.fetch(url):
                        if self._cancel.is_set():
                            raise InterruptedError
                        f.write(block)
                        h.update(block)
                        n += len(block)
                        self._done += len(block)
                        if n > size:
                            raise ValueError("size")
                self._state = "verifying"
                if n != size or h.hexdigest() != sha:
                    raise ValueError("checksum")
                os.replace(part, dest)
                self._state = "downloading"
            with self._lock:
                self._state, self._error = "ready", None
        except InterruptedError:
            self._fail("The download was cancelled.", "not_installed")
        except Exception as exc:  # noqa: BLE001 - reported to the user, partial files removed
            msg = ("A downloaded file failed its size or checksum check and was removed." if isinstance(exc, ValueError)
                   else "The download failed. Check the connection and try again.")
            self._fail(msg, "error")

    def _fail(self, message: str, state: str) -> None:
        with self._lock:
            for p in self.dir.rglob("*.part"):
                p.unlink(missing_ok=True)
            self._state, self._error, self._done = state, message if state == "error" else None, 0

    def cancel(self) -> None:
        self._cancel.set()
        t = self._thread
        if t and t.is_alive():
            t.join(timeout=5)

    def wait(self, timeout: float = 30.0) -> None:
        t = self._thread
        if t:
            t.join(timeout)

    # ---------------------------------------------------------------- import / remove
    def import_from(self, folder: str) -> None:
        """Copy a pack from a folder after checking every file's size and SHA-256 (the folder is never modified)."""
        src = Path(folder)
        if not src.is_dir():
            raise ApiError(400, "IMPORT_NOT_FOUND", "That folder does not exist.")
        found: list[tuple[Path, str]] = []
        for rel, _, size, sha in self.files:
            for cand in (src / rel, src / Path(rel).name):
                if cand.is_file():
                    if cand.stat().st_size != size or sha256_of(cand) != sha:
                        raise ApiError(422, "IMPORT_INVALID", f"{Path(rel).name} does not match the expected file (size or checksum).")
                    found.append((cand, rel))
                    break
            else:
                raise ApiError(422, "IMPORT_INCOMPLETE", f"{Path(rel).name} is missing from that folder.")
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise ApiError(409, "MODEL_BUSY", "A download is in progress.")
            for cand, rel in found:
                dest = self.dir / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                part = dest.with_name(dest.name + ".part")
                shutil.copyfile(cand, part)
                os.replace(part, dest)
            self._verified_cache.clear()
            self._state, self._error = "ready", None

    def remove(self) -> None:
        with self._lock:
            if self._in_use():
                raise ApiError(409, "MODEL_IN_USE", "The offline model is in use by the current recording.")
            if self._thread and self._thread.is_alive():
                raise ApiError(409, "MODEL_BUSY", "A download is in progress. Cancel it first.")
            shutil.rmtree(self.dir, ignore_errors=True)
            self._verified_cache.clear()
            self._state, self._error, self._done = "not_installed", None, 0
