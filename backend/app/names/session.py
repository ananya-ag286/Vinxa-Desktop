"""Session-scoped meeting-name analysis: consent-gated reader lifecycle, bounded evidence buffers, periodic evaluation.

Everything here is RAM-only and belongs to ONE recording session. Raw observations (names and caption text) live in a bounded
inbox until the engine has digested them; the engine itself keeps only per-turn aggregates and drops raw text after
`retain_ms`. The only thing that is ever persisted is the list of aggregated suggestions (speaker key, candidate name, counts)
through the `persist` callback. Stopping, revoking, window closure, failure and shutdown all end in `engine.clear()`.

The class never starts a reader by itself: the orchestrator creates it only for a session whose consent receipt carries the
separate name-analysis consent and a user-chosen window.
"""
from __future__ import annotations
import asyncio
import logging
import threading
from collections import deque
from typing import Callable

from .engine import EvalResult, NameEngine, Policy, Turn
from .reader import MAX_NAME_CHARS, MAX_TEXT_CHARS, MeetingReader, Observation, ReaderError, ReaderEventKind, WindowRef

log = logging.getLogger("vinxa.names")

EVAL_EVERY_MS = 5_000
INBOX_MAX = 500
STALE_MS = 20_000            # an observation stamped further in the past than this is dropped
FUTURE_MS = 2_000
READER_CLOSE_TIMEOUT_S = 2.0

# States: starting, active, suspended (paused / window changed / content protected), stopped (user), revoked (user, evidence
# discarded), window_closed, failed.
LIVE_STATES = ("starting", "active", "suspended")


class NameAnalysis:
    def __init__(self, *, session_id: str, reader: MeetingReader, window: WindowRef, now_ms: Callable[[], int],
                 emit: Callable[[str, dict], None], load_turns: Callable[[], list[Turn]],
                 load_context: Callable[[], tuple[dict[str, str], set[tuple[str, str]]]],
                 persist: Callable[[list[dict]], None], policy: Policy | None = None, eval_every_ms: int = EVAL_EVERY_MS) -> None:
        self.session_id = session_id
        self.reader, self.window = reader, window
        self._now, self._emit = now_ms, emit
        self._load_turns, self._load_context, self._persist = load_turns, load_context, persist
        self.engine = NameEngine(policy)
        self.eval_every_ms = eval_every_ms
        self.state = "starting"
        self.message = ""
        self.dropped = 0
        self._paused = False
        self._suspend_reason: str | None = None
        self._inbox: deque[Observation] = deque(maxlen=INBOX_MAX)
        self._lock = asyncio.Lock()
        self._thread_lock = threading.Lock()
        self._last_eval = -10**9
        self._last_sig: tuple | None = None
        self._count = 0
        self._seq = 0
        self._wiped = False          # evidence discarded: nothing may be evaluated or persisted any more
        self._withdrawn = 0          # suggestions that were offered and later withdrawn because new evidence disagreed
        self._held = 0               # names with evidence that are deliberately not suggested (duplicate or unverifiable)
        self._context_generation = 0
        self._revoking = False
        self._overflow = False
        self._closing_failed = False
        self._rev = 0                # changes whenever the set of suggestions changes; the UI sends it back so a stale one cannot be accepted
        self._sink = _Sink(self)

    # ------------------------------------------------------------------ status
    def status(self) -> dict:
        return {"state": self.state, "reader": self.reader.capabilities.reader_id, "window_title": self.window.title,
                "message": self.message, "suggestions": self._count, "dropped": self.dropped,
                "withdrawn": self._withdrawn, "withheld": self._held,
                "reading": self.state == "active" and not self._paused and not self._revoking}

    def _set(self, state: str, message: str = "") -> None:
        self.state, self.message = state, message
        self._emit("names.status", self.status())

    @property
    def live(self) -> bool:
        return self.state in LIVE_STATES

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> bool:
        """Open the reader on the chosen window. A failure never affects the recording: it only ends the analysis."""
        self._set("starting")
        try:
            async with asyncio.timeout(6):
                await self.reader.open(self.window, self._sink)
        except ReaderError as exc:
            message = "The selected window is protected." if exc.code == "CONTENT_PROTECTED" else "The meeting window could not be read."
            await self._end("failed", message)
            return False
        except Exception:  # noqa: BLE001 - a third-party reader must never break recording
            log.warning("name reader failed to start")
            await self._end("failed", "The meeting window could not be read.")
            return False
        if self._wiped or self.state != "starting":
            await self._close_reader()
            return False
        self._set("active")
        return True

    async def pause(self) -> None:
        if not self.live or self._paused or self._wiped:
            return
        self._paused = True
        try:
            async with asyncio.timeout(READER_CLOSE_TIMEOUT_S):
                await self.reader.pause()
        except Exception:
            await self._end("failed", "Name analysis could not pause safely.")
            return
        self._emit("names.status", self.status())

    async def resume(self) -> None:
        if not self.live or not self._paused or self._wiped:
            return
        try:
            async with asyncio.timeout(6):
                await self.reader.resume()
        except Exception:
            await self._end("failed", "The selected window could not be verified again.")
            return
        if self.live and not self._wiped:
            self._paused = False
            self._suspend_reason = None
            self._set("active")

    async def halt(self) -> None:
        """Stop reading (the user stopped, or the recording is ending). Evidence is kept for the final evaluation."""
        if self.state in LIVE_STATES:
            self._set("stopped", "Name analysis stopped.")
        await self._close_reader()

    async def finalize(self, labels_changed: bool = False) -> None:
        """Last evaluation with the final speaker labels, then forget everything. If the analysis ended earlier (window closed,
        failure) its suggestions were made for the live labels: when stop-time correction changed any label they are stale and dropped."""
        if labels_changed and self._count:
            self._count, self._last_sig = 0, None
            self._rev += 1
            self._persist([])
            self._emit("speaker.suggestions", {"count": 0})
        if self.engine is not None:
            try:
                await self._evaluate()
            except Exception:  # noqa: BLE001
                log.warning("final name evaluation failed")
        self._wipe()

    async def stop(self) -> None:
        """User control: stop reading now. Aggregated suggestions so far stay for review; raw evidence is discarded."""
        await self.halt()
        await self.finalize()

    async def revoke(self) -> None:
        """User control: withdraw consent. Stops reading, discards ALL evidence and every suggestion not yet accepted."""
        # Invalidate synchronously before close yields to a concurrent accept or evaluation.
        self._revoking = True
        self._interrupt()
        self._wipe()
        try:
            self._persist([])
        except Exception:
            self._set("failed", "Could not clear suggestions. Retry withdrawing consent.")
            raise
        finally:
            await self._close_reader()
        self._count = 0
        self._last_sig = None
        if self._closing_failed:
            self._set("failed", "Suggestions cleared. Reader shutdown could not be confirmed.")
        else:
            self._set("revoked", "Consent withdrawn. Nothing was kept.")
        self._emit("speaker.suggestions", {"count": 0})

    async def discard(self) -> None:
        """Recording failed or the app is closing: stop reading and drop the raw evidence without a final evaluation."""
        await self._close_reader()
        if self.state in LIVE_STATES:
            self._set("stopped", "Name analysis ended with the recording.")
        self._wipe()

    async def _end(self, state: str, message: str) -> None:
        """The reader ended (window closed, failure): keep what was learned so far as suggestions, drop the raw evidence."""
        await self._close_reader()
        if state != "failed" or self._count:
            try:
                await self._evaluate()
            except Exception:  # noqa: BLE001
                log.warning("name evaluation at reader end failed")
        self._wipe()
        if not self._revoking and not self._closing_failed:
            self._set(state, message)

    def _interrupt(self) -> None:
        try:
            self.reader.interrupt()
        except Exception:
            self._closing_failed = True
            log.warning("name reader termination signal failed")

    async def _close_reader(self) -> None:
        self._interrupt()
        try:
            async with asyncio.timeout(READER_CLOSE_TIMEOUT_S):
                await self.reader.close()
        except Exception:  # noqa: BLE001 - closing must always finish
            self._closing_failed = True
            self._set("failed", "Could not confirm reader shutdown.")
            log.warning("name reader did not close cleanly")

    def _wipe(self) -> None:
        self._wiped = True
        self._inbox.clear()
        # Never wait on the event loop for an in-flight comparison. That worker clears on exit.
        if self._thread_lock.acquire(blocking=False):
            try:
                self.engine.clear()
            finally:
                self._thread_lock.release()
        else:
            asyncio.create_task(asyncio.to_thread(self._clear_after_evaluation))

    def _clear_after_evaluation(self) -> None:
        with self._thread_lock:
            self.engine.clear()

    # ------------------------------------------------------------------ input (called by the reader)
    def _observe(self, obs: Observation) -> None:
        if self._overflow or self._wiped or self.state != "active" or self._paused or self._suspend_reason is not None:
            self.dropped += 1
            return
        if not isinstance(obs, Observation) or not isinstance(obs.name, str) or len(obs.name) > MAX_NAME_CHARS:
            self.dropped += 1
            return
        caps = self.reader.capabilities
        if not caps.reports_duplicates:
            obs.duplicates = None
        if not caps.provides_participant_ids:
            obs.participant_id = None
        if obs.text is not None:
            obs.text = obs.text[:MAX_TEXT_CHARS]
        now = self._now()
        if obs.t_ms is None:
            obs.t_ms = now
        elif now - obs.t_ms > STALE_MS or obs.t_ms - now > FUTURE_MS:
            self.dropped += 1                      # stale or from the future: never mixed into the evidence
            return
        if len(self._inbox) >= INBOX_MAX:
            # Losing a namesake observation can invalidate all uniqueness claims.
            self._fail_overflow()
            return
        self._seq += 1
        obs.seq = self._seq
        self._inbox.append(obs)

    def _fail_overflow(self) -> None:
        self.dropped += 1
        self._overflow = True
        self._interrupt()
        self._set("failed", "Name evidence overflow. Analysis stopped.")
        asyncio.create_task(self._discard_overflow())

    async def _discard_overflow(self) -> None:
        self._wipe()
        try:
            self._persist([])
            self._count = 0
            self._emit("speaker.suggestions", {"count": 0})
        except Exception:
            log.warning("could not clear overflowed name evidence")
        await self._close_reader()

    def _event(self, kind: ReaderEventKind, message: str = "") -> None:
        if not self.live or self._revoking or self._wiped:
            return
        # Only send fixed, local messages. Never relay accessibility exceptions.
        if kind == "overflow":
            self._fail_overflow()
        elif kind == "window_closed":
            asyncio.ensure_future(self._end("window_closed", "The meeting window was closed."))
        elif kind == "failed":
            asyncio.ensure_future(self._end("failed", "The meeting window could not be read."))
        elif kind in ("window_changed", "inaccessible"):
            self._suspend_reason = kind
            self.dropped += len(self._inbox)
            self._inbox.clear()                    # what was read just before the switch may belong to another window
            self._set("suspended", "The window changed." if kind == "window_changed" else "The window is hidden or protected.")
        elif kind == "window_restored" and self._suspend_reason is not None:
            self._suspend_reason = None
            self._set("active")

    # ------------------------------------------------------------------ evaluation
    def speaker_context_changed(self) -> None:
        """Discard in-flight results computed before a rename or undo."""
        self._context_generation += 1
        self._last_sig = None

    async def ready_for_action(self) -> bool:
        """Process queued evidence. Fail closed if more arrived during evaluation or consent was withdrawn."""
        if self.live and (self._paused or self.state == "suspended"):
            return False
        if self.live and (self._inbox or self._lock.locked()):
            await self._evaluate()
        return not (self._revoking or self._overflow or self._closing_failed or self._inbox or self._lock.locked()
                    or (self.live and (self._paused or self.state == "suspended")))

    async def maybe_evaluate(self) -> None:
        if not self.live or self._now() - self._last_eval < self.eval_every_ms:
            return
        await self._evaluate()

    async def _evaluate(self) -> None:
        if self._wiped:
            return
        async with self._lock:
            if self._wiped:
                return
            self._last_eval = self._now()
            batch = list(self._inbox)
            self._inbox.clear()
            generation = self._context_generation
            result = await asyncio.to_thread(self._run_engine, batch, self._last_eval)
        if result is None or self._overflow or self._wiped or generation != self._context_generation:
            return
        self._withdrawn += len(result.withdrawn)
        held = len({h.name for h in result.held if h.reason == "duplicate_unverified"})
        held_changed, self._held = held != self._held, held
        rows = _rows(result, self._rev + 1)
        sig = tuple(sorted((r["speaker_key"], r["name_key"], r["name"], r["status"],
                            tuple(r["evidence"].get("names", ()))) for r in rows))
        changed = sig != self._last_sig
        if changed:
            # Publish one generation per changed set, including empty withdrawals.
            # A held-count update alone must not mint a revision that can be reused.
            self._persist(rows)
            self._rev += 1
            self._last_sig = sig
            self._count = len(rows)
        if changed or held_changed:
            self._emit("speaker.suggestions", {"count": len(rows)})
            self._emit("names.status", self.status())

    def _run_engine(self, batch: list[Observation], now: int) -> EvalResult | None:
        with self._thread_lock:
            for ob in batch:
                if self._wiped:
                    return None
                self.engine.observe(ob)
            if self._wiped:
                return None
            confirmed, dismissed = self._load_context()
            return self.engine.evaluate(now, self._load_turns(), confirmed, dismissed)


class _Sink:
    """What the reader sees: two methods and nothing else."""

    def __init__(self, owner: NameAnalysis) -> None:
        self._o = owner

    def observe(self, obs: Observation) -> None:
        self._o._observe(obs)

    def event(self, kind: ReaderEventKind, message: str = "") -> None:
        self._o._event(kind, message)


def _rows(res: EvalResult, revision: int = 0) -> list[dict]:
    rows = [{"speaker_key": s.speaker_key, "name_key": s.name_key, "name": s.name, "status": "suggested",
             "evidence": {"tier": s.tier, "confidence": s.confidence, "units": s.units, "seconds": s.mass_s, "groups": s.groups,
                          "purity": s.purity, "reverse_purity": s.reverse_purity, "kinds": list(s.kinds), "confusable": s.confusable,
                          "revision": revision}}
            for s in res.suggestions]
    rows += [{"speaker_key": c.speaker_key, "name_key": "~conflict", "name": "", "status": "conflict", "evidence": {"names": c.names, "revision": revision}}
             for c in res.conflicts]
    return rows
