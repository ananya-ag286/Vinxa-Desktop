"""Download and management of the local speaker model (Phase 1.2 Step B).

One approved model: 3D-Speaker CAM++ zh/en, ONNX export from the sherpa-onnx project. The file is
fetched only after the user confirms (the UI shows the exact size, source and licence first), in a
background thread, into a temporary ``.part`` file next to the final location. It is promoted with an
atomic rename only after its size and SHA-256 match the expected values; any other outcome (cancel,
network error, wrong size, wrong checksum) removes the temporary file. A model that is already
installed and verifies is reused without any network access. No credentials are involved and nothing
is sent anywhere: the request is a plain public GET.
"""
from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import threading
from pathlib import Path
from typing import Callable, ContextManager, Iterator

from .engine import CAMPPLUS_FILE, CAMPPLUS_SHA256, CAMPPLUS_SIZE

log = logging.getLogger("vinxa.speakers.model")

MODEL_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
             + CAMPPLUS_FILE)
MODEL_NAME = "3D-Speaker CAM++ (English + Chinese speaker embedding)"
LICENCE = "Apache-2.0"
LICENCE_URL = "https://www.apache.org/licenses/LICENSE-2.0"
ATTRIBUTION = ("3D-Speaker CAM++ speaker model (Alibaba / ModelScope, iic/speech_campplus_sv_zh_en_16k-common_advanced, "
               "Apache-2.0), converted to ONNX by the sherpa-onnx project (k2-fsa, Apache-2.0). "
               "Run locally with sherpa-onnx (Apache-2.0).")
CHUNK = 1 << 16
HASH_CHUNK = 1 << 20

# fetch(url) -> context manager yielding (content_length or None, iterator of byte chunks)
Fetch = Callable[[str], ContextManager[tuple["int | None", Iterator[bytes]]]]


class ModelError(Exception):
    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


class _Cancelled(Exception):
    pass


@contextlib.contextmanager
def httpx_fetch(url: str):
    """Streaming HTTPS GET with bounded redirects and timeouts. Redirects must stay on https."""
    import httpx  # noqa: PLC0415 - already a dependency of the backend

    timeout = httpx.Timeout(connect=10.0, read=30.0, write=10.0, pool=10.0)
    with httpx.Client(follow_redirects=True, max_redirects=5, timeout=timeout) as client:
        with client.stream("GET", url) as resp:
            resp.raise_for_status()
            if resp.url.scheme != "https":
                raise ModelError("MODEL_DOWNLOAD_FAILED", "The download was redirected to an insecure address.")
            length = resp.headers.get("content-length")
            yield (int(length) if length and length.isdigit() else None), resp.iter_bytes(CHUNK)


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(HASH_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


class ModelManager:
    def __init__(self, models_dir: Path, fetch: Fetch | None = None, in_use: Callable[[], bool] | None = None,
                 on_removed: Callable[[], None] | None = None, *, size: int = CAMPPLUS_SIZE,
                 sha256: str = CAMPPLUS_SHA256, url: str = MODEL_URL) -> None:
        self.dir = models_dir
        self.size, self.sha256, self.url = size, sha256, url
        self._fetch = fetch or httpx_fetch
        self._in_use = in_use or (lambda: False)
        self._on_removed = on_removed or (lambda: None)
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._state = "idle"           # idle | downloading | verifying | error
        self._downloaded = 0
        self._error: str | None = None
        self._cache: tuple[int, int, bool] | None = None  # (size, mtime_ns, verified)
        self._cleanup_stale()

    def bind(self, in_use: Callable[[], bool], on_removed: Callable[[], None]) -> None:
        """Connect the app: refuse removal while a recording uses the model; release the loaded engine first."""
        self._in_use, self._on_removed = in_use, on_removed

    # ------------------------------------------------------------------ paths and state
    @property
    def path(self) -> Path:
        return self.dir / CAMPPLUS_FILE

    @property
    def _part(self) -> Path:
        return self.dir / (CAMPPLUS_FILE + ".part")

    def _cleanup_stale(self) -> None:
        """A leftover .part from a crash or a killed app is never resumed or trusted."""
        with contextlib.suppress(OSError):
            if self._part.exists():
                self._part.unlink()

    def verified(self) -> bool:
        """True when the installed file has the expected size and SHA-256 (hash cached per size+mtime)."""
        try:
            st = self.path.stat()
        except OSError:
            return False
        if st.st_size != self.size:
            return False
        with self._lock:
            if self._cache and self._cache[:2] == (st.st_size, st.st_mtime_ns):
                return self._cache[2]
        try:
            ok = sha256_of(self.path) == self.sha256
        except OSError:
            return False
        with self._lock:
            self._cache = (st.st_size, st.st_mtime_ns, ok)
        return ok

    def in_use(self) -> bool:
        return bool(self._in_use())

    def status(self) -> dict:
        with self._lock:
            state, downloaded, error = self._state, self._downloaded, self._error
        installed = state != "downloading" and self.verified()
        if installed:
            shown = "ready"
        elif state in ("downloading", "verifying", "error"):
            shown = state
        else:
            shown = "not_installed"
        if shown == "ready":
            error = None
        return {
            "state": shown, "installed": shown == "ready", "downloaded_bytes": downloaded if shown in ("downloading", "verifying") else (self.size if shown == "ready" else 0),
            "size_bytes": self.size, "error": error, "name": MODEL_NAME, "source_url": self.url,
            "licence": LICENCE, "licence_url": LICENCE_URL, "attribution": ATTRIBUTION, "sha256": self.sha256,
            "runs_locally": True, "in_use": self.in_use(),
        }

    # ------------------------------------------------------------------ download
    def start_download(self) -> dict:
        """Start (or retry) the download. A verified model on disk is reused with no network access."""
        with self._lock:
            if self._state in ("downloading", "verifying"):
                return self.status()
            if self.verified():
                self._state, self._error = "idle", None
                return self.status()
            # Wrong size or checksum on disk: a damaged earlier copy. Never used; replaced.
            with contextlib.suppress(OSError):
                if self.path.exists() and not self._in_use():
                    self.path.unlink()
            self._cache = None
            self._cancel.clear()
            self._state, self._downloaded, self._error = "downloading", 0, None
            self._thread = threading.Thread(target=self._run, name="vinxa-speaker-model", daemon=True)
            self._thread.start()
        return self.status()

    def cancel(self) -> dict:
        with self._lock:
            if self._state == "downloading":
                self._cancel.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=5.0)
        return self.status()

    def wait(self, timeout: float = 30.0) -> None:
        t = self._thread
        if t is not None:
            t.join(timeout)

    def _set(self, **kw) -> None:
        with self._lock:
            for k, v in kw.items():
                setattr(self, "_" + k, v)

    def _run(self) -> None:
        part = self._part
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            with self._fetch(self.url) as (length, chunks):
                if length is not None and length != self.size:
                    raise ModelError("MODEL_DOWNLOAD_FAILED", "The download is not the expected file (wrong size).")
                done = 0
                with part.open("wb") as f:
                    for chunk in chunks:
                        if self._cancel.is_set():
                            raise _Cancelled
                        done += len(chunk)
                        if done > self.size:
                            raise ModelError("MODEL_DOWNLOAD_FAILED", "The download is larger than expected.")
                        f.write(chunk)
                        self._set(downloaded=done)
                    f.flush()
                    os.fsync(f.fileno())
            if self._cancel.is_set():
                raise _Cancelled
            self._set(state="verifying", downloaded=self.size)
            if part.stat().st_size != self.size or sha256_of(part) != self.sha256:
                raise ModelError("MODEL_VERIFY_FAILED", "The downloaded file failed verification and was removed. Try again.")
            os.replace(part, self.path)  # atomic promote: the final name only ever holds a verified file
            self._cache = None
            self._set(state="idle", error=None)
            log.info("speaker model installed and verified")
        except _Cancelled:
            self._set(state="idle", error=None, downloaded=0)
        except ModelError as exc:
            self._set(state="error", error=exc.message, downloaded=0)
        except Exception:
            log.warning("speaker model download failed")
            self._set(state="error", downloaded=0,
                      error="The download did not complete. Check your internet connection and try again.")
        finally:
            with contextlib.suppress(OSError):
                if part.exists():
                    part.unlink()

    # ------------------------------------------------------------------ removal
    def remove(self) -> dict:
        with self._lock:
            if self._state in ("downloading", "verifying"):
                raise ModelError("MODEL_BUSY", "A download is in progress. Cancel it first.")
            if self._in_use():
                raise ModelError("MODEL_IN_USE", "The speaker model is being used by the current recording. Stop the recording first.")
            self._on_removed()  # release the loaded engine before deleting the file
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                raise ModelError("MODEL_REMOVE_FAILED", "The model file could not be removed. Close other programs using it and try again.") from None
            self._cache = None
            self._state, self._error, self._downloaded = "idle", None, 0
        return self.status()
