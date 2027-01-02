"""SQLite repository: sessions, segments, notes, settings and the FTS5 search index.

All SQL is parameterized. User search text is tokenized and quoted so FTS operators are never
interpreted. A single connection is shared behind a lock (one writer, short transactions).
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from ..errors import ApiError
from ..notes.render import render_notes, rewrite_key
from ..models import Notes, Segment, Session, SessionSpeaker, SpeakerSummary

SNIPPET_START = "\u0002"
SNIPPET_END = "\u0003"
MAX_QUERY_CHARS = 200
MAX_QUERY_TOKENS = 12

MIGRATIONS: list[str] = [
    # v1
    """
    CREATE TABLE sessions (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        mode TEXT NOT NULL,
        language TEXT NOT NULL,
        created_at TEXT NOT NULL,
        ended_at TEXT,
        elapsed_ms INTEGER NOT NULL DEFAULT 0,
        active_duration_ms INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL,
        notes_status TEXT NOT NULL,
        notes_error TEXT,
        partial_reason TEXT,
        consent_version TEXT NOT NULL,
        consent_at TEXT NOT NULL,
        mic_device_id TEXT NOT NULL,
        mic_name TEXT NOT NULL,
        system_device_id TEXT NOT NULL,
        system_name TEXT NOT NULL,
        stt_provider TEXT NOT NULL,
        notes_provider TEXT
    );
    CREATE TABLE segments (
        id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
        source TEXT NOT NULL,
        speaker TEXT NOT NULL,
        stream_epoch INTEGER NOT NULL,
        start_ms INTEGER NOT NULL,
        end_ms INTEGER NOT NULL,
        text TEXT NOT NULL,
        confidence REAL,
        language_detected TEXT,
        result_key TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE(session_id, result_key)
    );
    CREATE INDEX idx_segments_session_time ON segments(session_id, start_ms, id);
    CREATE TABLE notes (
        session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
        schema_version INTEGER NOT NULL,
        provider TEXT NOT NULL,
        model TEXT NOT NULL,
        generated_at TEXT NOT NULL,
        summary_json TEXT NOT NULL,
        decisions_json TEXT NOT NULL,
        action_items_json TEXT NOT NULL
    );
    CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE VIRTUAL TABLE session_search USING fts5(
        session_id UNINDEXED, title, transcript, notes, tokenize = 'unicode61 remove_diacritics 2'
    );
    """,
    # v2 (Phase 1.2 Step A): experimental speaker separation. Additive and backward compatible: existing
    # rows get NULL / 0 defaults and keep their You/Remote labels. No audio and no voice data is stored:
    # only the speaker key, the label text and user-entered names.
    """
    ALTER TABLE sessions ADD COLUMN speaker_separation INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE segments ADD COLUMN speaker_key TEXT;
    ALTER TABLE segments ADD COLUMN speaker_change INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE segments ADD COLUMN speaker_locked INTEGER NOT NULL DEFAULT 0;
    CREATE TABLE session_speakers (
        session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
        speaker_key TEXT NOT NULL,
        label TEXT NOT NULL,
        display_name TEXT,
        name_confirmed INTEGER NOT NULL DEFAULT 0,
        color_index INTEGER NOT NULL,
        first_ms INTEGER NOT NULL,
        PRIMARY KEY (session_id, speaker_key)
    );
    """,
    # v3 (Phase 1.2 Steps B/C): feature-specific consent metadata and an undo log for the user's speaker
    # corrections. The log stores only speaker keys, label/name text and segment ids, never audio or voice data.
    """
    ALTER TABLE sessions ADD COLUMN speaker_consent_version TEXT;
    ALTER TABLE sessions ADD COLUMN speaker_consent_at TEXT;
    CREATE TABLE speaker_edits (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
        summary TEXT NOT NULL,
        payload TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE INDEX idx_speaker_edits_session ON speaker_edits(session_id, id);
    """,
    # v4 (Phase 1.2 Steps D/E): speaker-aware notes extras and dismissed name suggestions. Suggestions themselves are
    # derived from the transcript when requested; only the user's "dismiss" decisions are stored (no voice data).
    """
    ALTER TABLE notes ADD COLUMN extra_json TEXT;
    CREATE TABLE speaker_suggestion_dismissals (
        session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
        segment_id TEXT NOT NULL,
        name_key TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (session_id, segment_id, name_key)
    );
    """,
    # v5 (Phase 3.1): optional meeting-name analysis. Only the user's separate consent and the aggregated suggestions
    # (speaker key, candidate name, counts) are stored: never screenshots, caption text or window contents.
    """
    ALTER TABLE sessions ADD COLUMN name_analysis INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE sessions ADD COLUMN names_consent_version TEXT;
    ALTER TABLE sessions ADD COLUMN names_consent_at TEXT;
    CREATE TABLE name_suggestions (
        session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
        speaker_key TEXT NOT NULL,
        name_key TEXT NOT NULL,
        name TEXT NOT NULL,
        status TEXT NOT NULL,
        evidence_json TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (session_id, speaker_key, name_key)
    );
    """,
]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def build_fts_query(raw: str) -> str | None:
    """Convert free text to a safe FTS5 query: quoted literal tokens, prefix-matched, AND-ed."""
    tokens = re.findall(r"\w+", raw[:MAX_QUERY_CHARS], flags=re.UNICODE)[:MAX_QUERY_TOKENS]
    if not tokens:
        return None
    return " ".join('"' + t.replace('"', '""') + '"*' for t in tokens)


class Repository:
    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.path = db_path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA secure_delete = ON")
        self._conn.execute("PRAGMA journal_mode = DELETE")
        self._migrate()

    # ---- infrastructure ----
    def _migrate(self) -> None:
        with self._lock:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
            )
            done = {r[0] for r in self._conn.execute("SELECT version FROM schema_migrations")}
            for version, script in enumerate(MIGRATIONS, start=1):
                if version in done:
                    continue
                self._conn.execute("BEGIN")
                try:
                    for statement in [s for s in script.split(";") if s.strip()]:
                        self._conn.execute(statement)
                    self._conn.execute(
                        "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)", (version, utc_now())
                    )
                    self._conn.execute("COMMIT")
                except Exception:
                    self._conn.execute("ROLLBACK")
                    raise
            # Remove deleted index content from FTS b-trees immediately (SQLite >= 3.42).
            try:
                self._conn.execute("INSERT INTO session_search(session_search, rank) VALUES ('secure-delete', 1)")
            except sqlite3.OperationalError:
                pass

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _tx(self, statements: Iterable[tuple[str, tuple[Any, ...]]]) -> None:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                for sql, params in statements:
                    self._conn.execute(sql, params)
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    # ---- sessions ----
    def create_session(self, *, title: str, mode: str, language: str, consent_version: str, consent_at: str,
                       mic_device_id: str, mic_name: str, system_device_id: str, system_name: str,
                       stt_provider: str, notes_provider: str | None, speaker_separation: bool = False,
                       speaker_consent_version: str | None = None, speaker_consent_at: str | None = None,
                       name_analysis: bool = False, names_consent_version: str | None = None,
                       names_consent_at: str | None = None) -> str:
        session_id = str(uuid.uuid4())
        self._tx([(
            """INSERT INTO sessions (id, title, mode, language, created_at, status, notes_status,
                   consent_version, consent_at, mic_device_id, mic_name, system_device_id, system_name,
                   stt_provider, notes_provider, speaker_separation, speaker_consent_version, speaker_consent_at,
                   name_analysis, names_consent_version, names_consent_at)
               VALUES (?, ?, ?, ?, ?, 'recording', 'pending', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (session_id, title, mode, language, utc_now(), consent_version, consent_at, mic_device_id,
             mic_name, system_device_id, system_name, stt_provider, notes_provider, int(speaker_separation),
             speaker_consent_version, speaker_consent_at, int(name_analysis), names_consent_version, names_consent_at),
        )])
        return session_id

    _UPDATABLE = {"title", "ended_at", "elapsed_ms", "active_duration_ms", "status", "notes_status",
                  "notes_error", "partial_reason", "notes_provider", "mic_device_id", "mic_name",
                  "system_device_id", "system_name"}

    def update_session(self, session_id: str, **fields: Any) -> None:
        unknown = set(fields) - self._UPDATABLE
        if unknown:
            raise ValueError(f"not updatable: {sorted(unknown)}")
        if not fields:
            return
        assignments = ", ".join(f"{name} = ?" for name in fields)
        self._tx([(f"UPDATE sessions SET {assignments} WHERE id = ?", (*fields.values(), session_id))])

    def _row_to_session(self, row: sqlite3.Row) -> Session:
        return Session(
            id=row["id"], title=row["title"], mode=row["mode"], language=row["language"],
            created_at=row["created_at"], ended_at=row["ended_at"], elapsed_ms=row["elapsed_ms"],
            active_duration_ms=row["active_duration_ms"], status=row["status"],
            notes_status=row["notes_status"], notes_error=row["notes_error"],
            partial_reason=row["partial_reason"], mic_name=row["mic_name"], system_name=row["system_name"],
            stt_provider=row["stt_provider"], notes_provider=row["notes_provider"],
            segment_count=row["segment_count"], speaker_separation=bool(row["speaker_separation"]),
            speaker_consent_version=row["speaker_consent_version"], name_analysis=bool(row["name_analysis"]),
        )

    _SESSION_SELECT = """SELECT s.*, (SELECT COUNT(*) FROM segments g WHERE g.session_id = s.id) AS segment_count
                         FROM sessions s"""

    def get_session(self, session_id: str) -> Session | None:
        with self._lock:
            row = self._conn.execute(f"{self._SESSION_SELECT} WHERE s.id = ?", (session_id,)).fetchone()
        return self._row_to_session(row) if row else None

    def list_sessions(self, q: str | None, limit: int, offset: int) -> tuple[list[tuple[Session, str | None]], int]:
        saved = "s.status NOT IN ('recording', 'paused')"
        with self._lock:
            fts = build_fts_query(q) if q else None
            if q and fts is None:
                return [], 0
            if fts is None:
                total = self._conn.execute(f"SELECT COUNT(*) FROM sessions s WHERE {saved}").fetchone()[0]
                rows = self._conn.execute(
                    f"{self._SESSION_SELECT} WHERE {saved} ORDER BY s.created_at DESC LIMIT ? OFFSET ?",
                    (limit, offset),
                ).fetchall()
                return [(self._row_to_session(r), None) for r in rows], total
            total = self._conn.execute(
                f"""SELECT COUNT(*) FROM session_search f JOIN sessions s ON s.id = f.session_id
                    WHERE session_search MATCH ? AND {saved}""", (fts,)
            ).fetchone()[0]
            rows = self._conn.execute(
                f"""SELECT s.*, (SELECT COUNT(*) FROM segments g WHERE g.session_id = s.id) AS segment_count,
                           snippet(session_search, -1, ?, ?, '…', 14) AS snip
                    FROM session_search f JOIN sessions s ON s.id = f.session_id
                    WHERE session_search MATCH ? AND {saved}
                    ORDER BY bm25(session_search, 0.0, 5.0, 1.0, 2.0), s.created_at DESC
                    LIMIT ? OFFSET ?""",
                (SNIPPET_START, SNIPPET_END, fts, limit, offset),
            ).fetchall()
        return [(self._row_to_session(r), r["snip"]) for r in rows], total

    def sessions_with_status(self, statuses: tuple[str, ...]) -> list[Session]:
        marks = ",".join("?" * len(statuses))
        with self._lock:
            rows = self._conn.execute(f"{self._SESSION_SELECT} WHERE s.status IN ({marks})", statuses).fetchall()
        return [self._row_to_session(r) for r in rows]

    def sessions_with_notes_status(self, statuses: tuple[str, ...]) -> list[Session]:
        marks = ",".join("?" * len(statuses))
        with self._lock:
            rows = self._conn.execute(
                f"{self._SESSION_SELECT} WHERE s.notes_status IN ({marks})", statuses
            ).fetchall()
        return [self._row_to_session(r) for r in rows]

    # ---- segments ----
    def insert_segment(self, segment: Segment, result_key: str) -> bool:
        """Idempotent insert. Returns False when the same provider result was already stored."""
        with self._lock:
            cur = self._conn.execute(
                """INSERT OR IGNORE INTO segments (id, session_id, source, speaker, stream_epoch, start_ms,
                       end_ms, text, confidence, language_detected, result_key, created_at, speaker_key,
                       speaker_change, speaker_locked)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (segment.id, segment.session_id, segment.source, segment.speaker, segment.stream_epoch,
                 segment.start_ms, segment.end_ms, segment.text, segment.confidence, segment.language_detected,
                 result_key, utc_now(), segment.speaker_key, int(segment.speaker_change), int(segment.speaker_locked)),
            )
            return cur.rowcount == 1

    def split_segment(self, session_id: str, segment_id: str, original_text: str, first_text: str, first_speaker_key: str,
                      first_label: str, second: Segment, second_result_key: str) -> bool:
        """Experimental word-level attribution: cut a stored remote line into two. One transaction; only when the line still
        has its original text and the user has not assigned its speaker. The two texts together are the original words."""
        first_display = self.speaker_display(session_id, first_speaker_key, first_label)
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                return self._split_locked(session_id, segment_id, original_text, first_text, first_speaker_key, first_display, second,
                                          second_result_key)
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def _split_locked(self, session_id, segment_id, original_text, first_text, first_speaker_key, first_display, second, second_result_key) -> bool:
        if True:
            cur = self._conn.execute(
                """UPDATE segments SET text = ?, end_ms = ?, speaker_key = ?, speaker = ?, speaker_change = 0
                   WHERE session_id = ? AND id = ? AND source = 'system' AND speaker_locked = 0 AND text = ?""",
                (first_text, second.start_ms, first_speaker_key, first_display, session_id, segment_id, original_text))
            if cur.rowcount != 1:
                self._conn.execute("ROLLBACK")
                return False
            self._conn.execute(
                """INSERT OR IGNORE INTO segments (id, session_id, source, speaker, stream_epoch, start_ms,
                       end_ms, text, confidence, language_detected, result_key, created_at, speaker_key,
                       speaker_change, speaker_locked)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0)""",
                (second.id, session_id, second.source, second.speaker, second.stream_epoch, second.start_ms, second.end_ms,
                 second.text, second.confidence, second.language_detected, second_result_key, utc_now(), second.speaker_key))
            self._conn.execute("COMMIT")
            return True

    # ---- session speakers (experimental speaker separation; no voice data) ----
    def ensure_speaker(self, session_id: str, speaker_key: str, label: str, first_ms: int) -> None:
        with self._lock:
            n = self._conn.execute("SELECT COUNT(*) FROM session_speakers WHERE session_id = ?",
                                   (session_id,)).fetchone()[0]
            self._conn.execute(
                """INSERT OR IGNORE INTO session_speakers (session_id, speaker_key, label, color_index, first_ms)
                   VALUES (?, ?, ?, ?, ?)""", (session_id, speaker_key, label, n, first_ms))

    def list_speakers(self, session_id: str) -> list[SessionSpeaker]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM session_speakers WHERE session_id = ? ORDER BY first_ms, speaker_key",
                                      (session_id,)).fetchall()
        return [SessionSpeaker(speaker_key=r["speaker_key"], label=r["label"], display_name=r["display_name"],
                               name_confirmed=bool(r["name_confirmed"]), color_index=r["color_index"],
                               first_ms=r["first_ms"]) for r in rows]

    def speaker_display(self, session_id: str, speaker_key: str, label: str) -> str:
        """Text shown for a key: the user's confirmed name if any, else the automatic label."""
        with self._lock:
            r = self._conn.execute("""SELECT display_name, name_confirmed FROM session_speakers
                                      WHERE session_id = ? AND speaker_key = ?""", (session_id, speaker_key)).fetchone()
        return r["display_name"] if (r and r["name_confirmed"] and r["display_name"]) else label

    def set_speaker_name(self, session_id: str, speaker_key: str, display_name: str | None) -> None:
        """User-confirmed name for a session speaker (used by Step C UI and tests)."""
        name = (display_name or "").strip()[:60] or None
        self._tx([
            ("UPDATE session_speakers SET display_name = ?, name_confirmed = ? WHERE session_id = ? AND speaker_key = ?",
             (name, int(name is not None), session_id, speaker_key)),
            ("""UPDATE segments SET speaker = COALESCE(?, (SELECT label FROM session_speakers
                       WHERE session_id = ? AND speaker_key = ?)) WHERE session_id = ? AND speaker_key = ?""",
             (name, session_id, speaker_key, session_id, speaker_key)),
        ])

    def assign_segment_speaker(self, session_id: str, segment_id: str, speaker_key: str, label: str,
                               speaker_change: bool, locked: bool = False) -> bool:
        """Set a remote segment's speaker. Never touches user-locked segments unless `locked` (a user action)."""
        text = self.speaker_display(session_id, speaker_key, label)
        lock_clause = "" if locked else " AND speaker_locked = 0"
        with self._lock:
            cur = self._conn.execute(
                f"""UPDATE segments SET speaker_key = ?, speaker = ?, speaker_change = ?, speaker_locked = ?
                    WHERE session_id = ? AND id = ? AND source = 'system'{lock_clause}""",
                (speaker_key, text, int(speaker_change), int(locked), session_id, segment_id))
            return cur.rowcount == 1

    def locked_segment_ids(self, session_id: str) -> set[str]:
        with self._lock:
            rows = self._conn.execute("SELECT id FROM segments WHERE session_id = ? AND speaker_locked = 1",
                                      (session_id,)).fetchall()
        return {r["id"] for r in rows}

    # ---- speaker management (Step C): rename / merge / reassign with a persistent undo log ----
    EDIT_LOG_LIMIT = 50
    _REMOTE_KEY = re.compile(r"^remote-(\d{1,3})$")
    _RESERVED_NAMES = {"you", "unknown speaker", "unknown", "remote"}

    @staticmethod
    def _clean_name(name: str | None) -> str | None:
        if name is None:
            return None
        cleaned = "".join(ch for ch in name if ch.isprintable())
        cleaned = " ".join(cleaned.split())
        if len(cleaned) > 60:
            raise ApiError(422, "INVALID_REQUEST", "Speaker names can have at most 60 characters.")
        return cleaned or None

    def _require_remote_key(self, key: str) -> None:
        if not self._REMOTE_KEY.match(key):
            raise ApiError(409, "SPEAKER_NOT_EDITABLE", "This speaker cannot be changed. Use a numbered remote speaker.")

    def _speaker_rows(self, session_id: str) -> list[sqlite3.Row]:
        return self._conn.execute("SELECT * FROM session_speakers WHERE session_id = ? ORDER BY first_ms, speaker_key",
                                  (session_id,)).fetchall()

    def _snapshot(self, session_id: str, segment_ids: list[str]) -> dict:
        """What undo needs: every speaker row and the changed segments' speaker fields (no audio, no voice data)."""
        segs = []
        for i in range(0, len(segment_ids), 400):
            chunk = segment_ids[i:i + 400]
            marks = ",".join("?" * len(chunk))
            for r in self._conn.execute(
                    f"""SELECT id, speaker_key, speaker, speaker_change, speaker_locked FROM segments
                        WHERE session_id = ? AND id IN ({marks})""", (session_id, *chunk)):
                segs.append({"id": r["id"], "speaker_key": r["speaker_key"], "speaker": r["speaker"],
                             "speaker_change": r["speaker_change"], "speaker_locked": r["speaker_locked"]})
        return {"speakers": [dict(r) for r in self._speaker_rows(session_id)], "segments": segs}

    def _log_statements(self, session_id: str, summary: str, snapshot: dict) -> list[tuple[str, tuple[Any, ...]]]:
        return [
            ("INSERT INTO speaker_edits (session_id, summary, payload, created_at) VALUES (?, ?, ?, ?)",
             (session_id, summary, json.dumps(snapshot, ensure_ascii=False), utc_now())),
            ("""DELETE FROM speaker_edits WHERE session_id = ? AND id NOT IN
                   (SELECT id FROM speaker_edits WHERE session_id = ? ORDER BY id DESC LIMIT ?)""",
             (session_id, session_id, self.EDIT_LOG_LIMIT)),
        ]

    def speaker_summaries(self, session_id: str) -> list[SpeakerSummary]:
        with self._lock:
            rows = self._speaker_rows(session_id)
            agg = {r["speaker_key"]: (r["c"], r["ms"]) for r in self._conn.execute(
                """SELECT speaker_key, COUNT(*) AS c, COALESCE(SUM(end_ms - start_ms), 0) AS ms FROM segments
                   WHERE session_id = ? AND source = 'system' AND speaker_key IS NOT NULL GROUP BY speaker_key""",
                (session_id,))}
        out = [SpeakerSummary(speaker_key=r["speaker_key"], label=r["label"], display_name=r["display_name"],
                              name_confirmed=bool(r["name_confirmed"]), color_index=r["color_index"], first_ms=r["first_ms"],
                              segment_count=agg.get(r["speaker_key"], (0, 0))[0], speech_ms=agg.get(r["speaker_key"], (0, 0))[1])
               for r in rows]
        known = {s.speaker_key for s in out}
        for key, label in (("unknown", "Unknown Speaker"), ("remote", "Remote"), ("pending", "Remote")):
            if key in agg and key not in known:
                out.append(SpeakerSummary(speaker_key=key, label=label, segment_count=agg[key][0], speech_ms=agg[key][1],
                                          editable=False))
        return out

    def last_speaker_edit(self, session_id: str) -> str | None:
        with self._lock:
            r = self._conn.execute("SELECT summary FROM speaker_edits WHERE session_id = ? ORDER BY id DESC LIMIT 1",
                                   (session_id,)).fetchone()
        return r["summary"] if r else None

    def _segment_ids_for_keys(self, session_id: str, keys: list[str]) -> list[str]:
        marks = ",".join("?" * len(keys))
        return [r["id"] for r in self._conn.execute(
            f"SELECT id FROM segments WHERE session_id = ? AND speaker_key IN ({marks})", (session_id, *keys))]

    def rename_speaker(self, session_id: str, key: str, name: str | None) -> str:
        """Set (or clear, with None/empty) the user's name for a remote speaker. Returns the edit summary."""
        self._require_remote_key(key)
        clean = self._clean_name(name)
        with self._lock:
            rows = {r["speaker_key"]: r for r in self._speaker_rows(session_id)}
            row = rows.get(key)
            if row is None:
                raise ApiError(404, "SPEAKER_NOT_FOUND", "That speaker is not in this session.")
            if clean:
                taken = set(self._RESERVED_NAMES)
                for k, r in rows.items():
                    if k != key:
                        taken.add(r["label"].casefold())
                        if r["display_name"]:
                            taken.add(r["display_name"].casefold())
                if clean.casefold() in taken:
                    raise ApiError(409, "SPEAKER_NAME_IN_USE", "Another speaker already has that name.")
            seg_ids = self._segment_ids_for_keys(session_id, [key])
            snap = self._snapshot(session_id, seg_ids)
            shown = clean or row["label"]
            summary = f"Renamed {row['display_name'] or row['label']} to {shown}" if clean else f"Removed the name of {row['display_name'] or row['label']}"
            self._tx([
                ("UPDATE session_speakers SET display_name = ?, name_confirmed = ? WHERE session_id = ? AND speaker_key = ?",
                 (clean, int(clean is not None), session_id, key)),
                ("UPDATE segments SET speaker = ? WHERE session_id = ? AND speaker_key = ?", (shown, session_id, key)),
                # Undoing a confirmation must never resurrect the original actionable card.
                ("DELETE FROM name_suggestions WHERE session_id = ? AND speaker_key = ?", (session_id, key)),
                *self._log_statements(session_id, summary, snap),
            ])
        return summary

    def merge_speakers(self, session_id: str, source: str, target: str) -> str:
        """Move every line of `source` to `target` and remove `source`. A name only the source had carries over."""
        self._require_remote_key(source)
        self._require_remote_key(target)
        if source == target:
            raise ApiError(422, "INVALID_REQUEST", "Choose two different speakers to merge.")
        with self._lock:
            rows = {r["speaker_key"]: r for r in self._speaker_rows(session_id)}
            if source not in rows or target not in rows:
                raise ApiError(404, "SPEAKER_NOT_FOUND", "That speaker is not in this session.")
            src, tgt = rows[source], rows[target]
            name = tgt["display_name"] if tgt["name_confirmed"] else (src["display_name"] if src["name_confirmed"] else None)
            shown = name or tgt["label"]
            snap = self._snapshot(session_id, self._segment_ids_for_keys(session_id, [source, target]))
            summary = f"Merged {src['display_name'] or src['label']} into {tgt['display_name'] or tgt['label']}"
            self._tx([
                ("UPDATE segments SET speaker_key = ?, speaker = ?, speaker_locked = 1 WHERE session_id = ? AND speaker_key = ?",
                 (target, shown, session_id, source)),
                ("UPDATE segments SET speaker = ? WHERE session_id = ? AND speaker_key = ?", (shown, session_id, target)),
                ("UPDATE session_speakers SET display_name = ?, name_confirmed = ? WHERE session_id = ? AND speaker_key = ?",
                 (name, int(name is not None), session_id, target)),
                ("DELETE FROM session_speakers WHERE session_id = ? AND speaker_key = ?", (session_id, source)),
                *self._log_statements(session_id, summary, snap),
            ])
        # Notes keep pointing at the same person: references to the removed speaker move to the target. Because
        # the assignments changed after the notes were written, they are flagged for review.
        self.delete_name_suggestions(session_id)   # clusters changed by hand: meeting-window evidence for the old clusters is stale
        self.rewrite_notes_speaker(session_id, source, target)
        self.mark_notes_review(session_id, "Speakers were merged after these notes were written. Check owners and attributions.")
        return summary

    def reassign_segment(self, session_id: str, segment_id: str, to_key: str) -> str:
        """Give one remote phrase to an existing speaker, to Unknown Speaker or to a brand-new speaker.
        The phrase becomes user-locked, so automatic labelling never changes it."""
        if to_key not in ("unknown", "new"):
            self._require_remote_key(to_key)
        with self._lock:
            seg = self._conn.execute("SELECT id, source, speaker_key, start_ms FROM segments WHERE session_id = ? AND id = ?",
                                     (session_id, segment_id)).fetchone()
            if seg is None:
                raise ApiError(404, "SEGMENT_NOT_FOUND", "That line is not in this session.")
            if seg["source"] != "system":
                raise ApiError(409, "SPEAKER_NOT_EDITABLE", "Only remote lines can be assigned to a remote speaker.")
            rows = {r["speaker_key"]: r for r in self._speaker_rows(session_id)}
            statements: list[tuple[str, tuple[Any, ...]]] = []
            if to_key == "unknown":
                label = text = "Unknown Speaker"
            elif to_key == "new":
                used = [int(m.group(1)) for k in rows if (m := self._REMOTE_KEY.match(k))]
                used += [int(m.group(1)) for (k,) in self._conn.execute(
                    "SELECT DISTINCT speaker_key FROM segments WHERE session_id = ? AND speaker_key IS NOT NULL", (session_id,))
                    if (m := self._REMOTE_KEY.match(k))]
                n = max(used, default=0) + 1
                to_key, label = f"remote-{n}", f"Remote {n}"
                text = label
                statements.append(("""INSERT INTO session_speakers (session_id, speaker_key, label, color_index, first_ms)
                                      VALUES (?, ?, ?, ?, ?)""", (session_id, to_key, label, len(rows), seg["start_ms"])))
            else:
                if to_key not in rows:
                    raise ApiError(404, "SPEAKER_NOT_FOUND", "That speaker is not in this session.")
                label = rows[to_key]["label"]
                text = rows[to_key]["display_name"] if rows[to_key]["name_confirmed"] and rows[to_key]["display_name"] else label
            snap = self._snapshot(session_id, [segment_id])
            old = seg["speaker_key"]
            summary = f"Assigned a line to {text}"
            statements.append(("""UPDATE segments SET speaker_key = ?, speaker = ?, speaker_change = 0, speaker_locked = 1
                                  WHERE session_id = ? AND id = ?""", (to_key, text, session_id, segment_id)))
            # A numbered speaker left with no lines and no user-given name disappears (undo restores it).
            if old in rows and old != to_key and not rows[old]["name_confirmed"]:
                left = self._conn.execute("SELECT COUNT(*) FROM segments WHERE session_id = ? AND speaker_key = ? AND id != ?",
                                          (session_id, old, segment_id)).fetchone()[0]
                if left == 0:
                    statements.append(("DELETE FROM session_speakers WHERE session_id = ? AND speaker_key = ?", (session_id, old)))
            self._tx([*statements, *self._log_statements(session_id, summary, snap)])
        self.delete_name_suggestions(session_id)   # clusters changed by hand: meeting-window evidence for the old clusters is stale
        self.mark_notes_review(session_id, "A line was given to a different speaker after these notes were written. Check owners and attributions.")
        return summary

    def undo_speaker_edit(self, session_id: str) -> str:
        """Revert the most recent speaker correction of this session. Survives application restarts."""
        with self._lock:
            edit = self._conn.execute("SELECT id, summary, payload FROM speaker_edits WHERE session_id = ? ORDER BY id DESC LIMIT 1",
                                      (session_id,)).fetchone()
            if edit is None:
                raise ApiError(404, "NOTHING_TO_UNDO", "There is no speaker change to undo.")
            snap = json.loads(edit["payload"])
            statements: list[tuple[str, tuple[Any, ...]]] = [("DELETE FROM session_speakers WHERE session_id = ?", (session_id,))]
            for r in snap["speakers"]:
                statements.append(("""INSERT INTO session_speakers (session_id, speaker_key, label, display_name, name_confirmed,
                                          color_index, first_ms) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                                   (session_id, r["speaker_key"], r["label"], r["display_name"], r["name_confirmed"],
                                    r["color_index"], r["first_ms"])))
            for s in snap["segments"]:
                statements.append(("""UPDATE segments SET speaker_key = ?, speaker = ?, speaker_change = ?, speaker_locked = ?
                                      WHERE session_id = ? AND id = ?""",
                                   (s["speaker_key"], s["speaker"], s["speaker_change"], s["speaker_locked"], session_id, s["id"])))
            statements.append(("DELETE FROM speaker_edits WHERE id = ?", (edit["id"],)))
            self._tx(statements)
        if not edit["summary"].startswith(("Renamed ", "Removed the name")):  # renames never change who said what
            self.delete_name_suggestions(session_id)
            self.mark_notes_review(session_id, "A speaker change was undone after these notes were written. Check owners and attributions.")
        return edit["summary"]

    def undo_speaker_rename(self, session_id: str) -> str:
        """Undo the latest speaker RENAME while the session is still recording. Unlike the saved-session undo this never
        recreates or deletes speaker rows or reverts line assignments (speakers keep appearing while recording): it only puts
        the previous name back on the speakers that were renamed and refreshes the text of their lines."""
        with self._lock:
            edit = self._conn.execute("SELECT id, summary, payload FROM speaker_edits WHERE session_id = ? ORDER BY id DESC LIMIT 1",
                                      (session_id,)).fetchone()
            if edit is None:
                raise ApiError(404, "NOTHING_TO_UNDO", "There is no speaker change to undo.")
            if not edit["summary"].startswith(("Renamed ", "Removed the name")):
                raise ApiError(409, "UNDO_AFTER_RECORDING", "Only a name change can be undone while recording. Stop the recording first.")
            snap = json.loads(edit["payload"])
            current = {r["speaker_key"]: r for r in self._speaker_rows(session_id)}
            statements: list[tuple[str, tuple[Any, ...]]] = []
            for r in snap["speakers"]:
                cur = current.get(r["speaker_key"])
                if cur is None or (cur["display_name"], cur["name_confirmed"]) == (r["display_name"], r["name_confirmed"]):
                    continue
                shown = r["display_name"] if r["name_confirmed"] and r["display_name"] else cur["label"]
                statements.append(("UPDATE session_speakers SET display_name = ?, name_confirmed = ? WHERE session_id = ? AND speaker_key = ?",
                                   (r["display_name"], r["name_confirmed"], session_id, r["speaker_key"])))
                statements.append(("UPDATE segments SET speaker = ? WHERE session_id = ? AND speaker_key = ?",
                                   (shown, session_id, r["speaker_key"])))
            statements.append(("DELETE FROM speaker_edits WHERE id = ?", (edit["id"],)))
            self._tx(statements)
        return edit["summary"]

    def prune_speakers(self, session_id: str) -> None:
        """Drop speaker rows no segment uses any more, unless the user named them."""
        self._tx([("""DELETE FROM session_speakers WHERE session_id = ? AND name_confirmed = 0 AND speaker_key NOT IN
                      (SELECT DISTINCT speaker_key FROM segments WHERE session_id = ? AND speaker_key IS NOT NULL)""",
                   (session_id, session_id))])

    def list_segments(self, session_id: str, limit: int | None = None, offset: int = 0) -> tuple[list[Segment], int]:
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) FROM segments WHERE session_id = ?", (session_id,)).fetchone()[0]
            sql = "SELECT * FROM segments WHERE session_id = ? ORDER BY start_ms, id"
            params: tuple[Any, ...] = (session_id,)
            if limit is not None:
                sql += " LIMIT ? OFFSET ?"
                params = (session_id, limit, offset)
            rows = self._conn.execute(sql, params).fetchall()
        return [Segment(id=r["id"], session_id=r["session_id"], source=r["source"], speaker=r["speaker"],
                        stream_epoch=r["stream_epoch"], start_ms=r["start_ms"], end_ms=r["end_ms"],
                        text=r["text"], confidence=r["confidence"],
                        language_detected=r["language_detected"], speaker_key=r["speaker_key"],
                        speaker_change=bool(r["speaker_change"]), speaker_locked=bool(r["speaker_locked"]))
                for r in rows], total

    # ---- notes ----
    def save_notes(self, session_id: str, notes: Notes) -> None:
        dump = lambda items: json.dumps([i.model_dump() for i in items], ensure_ascii=False)  # noqa: E731
        extra = json.dumps({"speaker_aware": notes.speaker_aware, "review_reason": notes.review_reason,
                            "speaker_contributions": [c.model_dump() for c in notes.speaker_contributions]}, ensure_ascii=False)
        self._tx([(
            """INSERT INTO notes (session_id, schema_version, provider, model, generated_at, summary_json,
                   decisions_json, action_items_json, extra_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(session_id) DO UPDATE SET schema_version = excluded.schema_version,
                   provider = excluded.provider, model = excluded.model, generated_at = excluded.generated_at,
                   summary_json = excluded.summary_json, decisions_json = excluded.decisions_json,
                   action_items_json = excluded.action_items_json, extra_json = excluded.extra_json""",
            (session_id, notes.schema_version, notes.provider, notes.model, notes.generated_at,
             dump(notes.summary), dump(notes.decisions), dump(notes.action_items), extra),
        )])
    def get_notes(self, session_id: str) -> Notes | None:
        """The notes as stored (speaker tokens and keys, no display names). Use `get_notes_view` for display."""
        with self._lock:
            r = self._conn.execute("SELECT * FROM notes WHERE session_id = ?", (session_id,)).fetchone()
        if not r:
            return None
        extra = json.loads(r["extra_json"]) if r["extra_json"] else {}
        return Notes(schema_version=r["schema_version"], provider=r["provider"], model=r["model"],
                     generated_at=r["generated_at"], summary=json.loads(r["summary_json"]),
                     decisions=json.loads(r["decisions_json"]), action_items=json.loads(r["action_items_json"]),
                     speaker_aware=bool(extra.get("speaker_aware")), review_reason=extra.get("review_reason"),
                     speaker_contributions=extra.get("speaker_contributions", []))
    def speaker_labels(self, session_id: str) -> dict[str, str]:
        """Current display text for every speaker key of a session (confirmed names win)."""
        labels = {"you": "You", "unknown": "Unknown Speaker", "remote": "Remote"}
        for sp in self.list_speakers(session_id):
            labels[sp.speaker_key] = sp.display_name if (sp.name_confirmed and sp.display_name) else sp.label
        return labels
    def get_notes_view(self, session_id: str) -> Notes | None:
        """Notes with speaker references filled in with the current names (what the UI, search and exports show)."""
        notes = self.get_notes(session_id)
        return render_notes(notes, self.speaker_labels(session_id)) if notes else None
    def mark_notes_review(self, session_id: str, reason: str) -> bool:
        """Flag speaker-aware notes whose speaker assignments changed. Returns True if notes were flagged."""
        notes = self.get_notes(session_id)
        if notes is None or not notes.speaker_aware:
            return False
        self.save_notes(session_id, notes.model_copy(update={"review_reason": reason}))
        return True
    def rewrite_notes_speaker(self, session_id: str, old: str, new: str) -> None:
        notes = self.get_notes(session_id)
        if notes is not None and notes.speaker_aware:
            self.save_notes(session_id, rewrite_key(notes, old, new))
    # ---- dismissed name suggestions ----
    def dismissed_suggestions(self, session_id: str) -> set[tuple[str, str]]:
        with self._lock:
            rows = self._conn.execute("SELECT segment_id, name_key FROM speaker_suggestion_dismissals WHERE session_id = ?",
                                      (session_id,)).fetchall()
        return {(r["segment_id"], r["name_key"]) for r in rows}
    def dismiss_suggestion(self, session_id: str, segment_id: str, name_key: str) -> None:
        self._tx([("INSERT OR IGNORE INTO speaker_suggestion_dismissals (session_id, segment_id, name_key, created_at) VALUES (?, ?, ?, ?)",
                   (session_id, segment_id, name_key, utc_now()))])    # ---- meeting-name suggestions (Phase 3.1): aggregates only ----
    def replace_name_suggestions(self, session_id: str, rows: list[dict]) -> None:
        """Make `rows` the current meeting-window suggestions of the session. Each row: speaker_key, name_key, name, status,
        evidence (a small dict of counts). Nothing else about the meeting window is ever stored."""
        now = utc_now()
        statements: list[tuple[str, tuple[Any, ...]]] = [("DELETE FROM name_suggestions WHERE session_id = ?", (session_id,))]
        for r in rows:
            statements.append(("""INSERT OR REPLACE INTO name_suggestions (session_id, speaker_key, name_key, name, status, evidence_json, updated_at)
                                  VALUES (?, ?, ?, ?, ?, ?, ?)""",
                               (session_id, r["speaker_key"], r["name_key"], r["name"], r["status"], json.dumps(r["evidence"]), now)))
        self._tx(statements)

    def list_name_suggestions(self, session_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM name_suggestions WHERE session_id = ? ORDER BY speaker_key, name_key", (session_id,)).fetchall()
        return [{"speaker_key": r["speaker_key"], "name_key": r["name_key"], "name": r["name"], "status": r["status"],
                 "evidence": json.loads(r["evidence_json"])} for r in rows]

    def delete_name_suggestions(self, session_id: str) -> None:
        self._tx([("DELETE FROM name_suggestions WHERE session_id = ?", (session_id,))])

    # ---- search index ----
    def rebuild_search(self, session_id: str) -> None:
        session = self.get_session(session_id)
        if session is None:
            return
        segments, _ = self.list_segments(session_id)
        transcript = "\n".join(f"{s.speaker}: {s.text}" for s in segments)
        notes = self.get_notes_view(session_id)
        notes_text = ""
        if notes:
            parts = [s.text for s in notes.summary] + [d.text for d in notes.decisions]
            parts += [c.text for c in notes.speaker_contributions]
            parts += [" ".join(filter(None, [a.task, a.owner, a.due_date_text])) for a in notes.action_items]
            notes_text = "\n".join(parts)
        self._tx([
            ("DELETE FROM session_search WHERE session_id = ?", (session_id,)),
            ("INSERT INTO session_search (session_id, title, transcript, notes) VALUES (?, ?, ?, ?)",
             (session_id, session.title, transcript, notes_text)),
        ])

    # ---- deletion ----
    def delete_session(self, session_id: str) -> bool:
        with self._lock:
            exists = self._conn.execute("SELECT 1 FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if not exists:
                return False
            self._tx([
                ("DELETE FROM session_search WHERE session_id = ?", (session_id,)),
                ("DELETE FROM notes WHERE session_id = ?", (session_id,)),
                ("DELETE FROM speaker_edits WHERE session_id = ?", (session_id,)),
                ("DELETE FROM speaker_suggestion_dismissals WHERE session_id = ?", (session_id,)),
                ("DELETE FROM session_speakers WHERE session_id = ?", (session_id,)),
                ("DELETE FROM segments WHERE session_id = ?", (session_id,)),
                ("DELETE FROM sessions WHERE id = ?", (session_id,)),
            ])
            # Merge FTS segments so no stale index pages keep deleted tokens, then release free pages.
            self._conn.execute("INSERT INTO session_search(session_search) VALUES ('optimize')")
            self._conn.execute("VACUUM")
            return True

    def raw_contains(self, needle: str) -> bool:
        """Test helper: scan the database file bytes for a string (used by deletion tests)."""
        with self._lock:
            data = self.path.read_bytes()
        return needle.encode("utf-8") in data

    # ---- settings ----
    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
        return {r["key"]: json.loads(r["value"]) for r in rows}

    def set_settings(self, values: dict[str, Any]) -> None:
        self._tx([("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                   (k, json.dumps(v))) for k, v in values.items()])
