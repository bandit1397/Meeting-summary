"""SQLite 저장소: 회의, 발언, 화자 이름, 요약."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS meetings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    audio_path TEXT NOT NULL,
    num_speakers INTEGER,            -- NULL = 자동 감지
    status TEXT NOT NULL DEFAULT 'queued',  -- queued|converting|transcribing|diarizing|summarizing|done|error
    progress REAL NOT NULL DEFAULT 0,
    duration_s REAL,
    error TEXT,
    summary_json TEXT,
    summary_error TEXT
);
CREATE TABLE IF NOT EXISTS utterances (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    meeting_id INTEGER NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    start_s REAL NOT NULL,
    end_s REAL NOT NULL,
    speaker INTEGER NOT NULL,
    text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS speakers (
    meeting_id INTEGER NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    idx INTEGER NOT NULL,
    name TEXT NOT NULL,
    PRIMARY KEY (meeting_id, idx)
);
CREATE INDEX IF NOT EXISTS ix_utt_meeting ON utterances(meeting_id, start_s);
"""

_MEETING_COLS = {"title", "status", "progress", "duration_s", "error", "summary_json", "summary_error"}


class DB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(str(path), check_same_thread=False)
        self._con.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._con.execute("PRAGMA foreign_keys = ON")
            self._con.executescript(SCHEMA)

    def _q(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            cur = self._con.execute(sql, args)
            rows = [dict(r) for r in cur.fetchall()]
            self._con.commit()
            return rows

    # 회의
    def create_meeting(self, title: str, audio_path: str, num_speakers: int | None) -> int:
        with self._lock:
            cur = self._con.execute(
                "INSERT INTO meetings (title, created_at, audio_path, num_speakers) VALUES (?, ?, ?, ?)",
                (title, datetime.now().isoformat(timespec="seconds"), audio_path, num_speakers),
            )
            self._con.commit()
            return int(cur.lastrowid)

    def set_audio_path(self, mid: int, path: str) -> None:
        self._q("UPDATE meetings SET audio_path = ? WHERE id = ?", (path, mid))

    def update_meeting(self, mid: int, **fields) -> None:
        bad = set(fields) - _MEETING_COLS
        if bad:
            raise ValueError(f"unknown columns: {bad}")
        if fields:
            sets = ", ".join(f"{k} = ?" for k in fields)
            self._q(f"UPDATE meetings SET {sets} WHERE id = ?", (*fields.values(), mid))

    def get_meeting(self, mid: int) -> dict | None:
        rows = self._q("SELECT * FROM meetings WHERE id = ?", (mid,))
        return rows[0] if rows else None

    def list_meetings(self) -> list[dict]:
        return self._q(
            "SELECT m.id, m.title, m.created_at, m.status, m.progress, m.duration_s,"
            " (SELECT COUNT(*) FROM speakers s WHERE s.meeting_id = m.id) AS speakers"
            " FROM meetings m ORDER BY m.id DESC"
        )

    def delete_meeting(self, mid: int) -> None:
        self._q("DELETE FROM meetings WHERE id = ?", (mid,))

    # 발언·화자
    def save_transcript(self, mid: int, utterances, names: list[str]) -> None:
        with self._lock:
            self._con.execute("DELETE FROM utterances WHERE meeting_id = ?", (mid,))
            self._con.execute("DELETE FROM speakers WHERE meeting_id = ?", (mid,))
            self._con.executemany(
                "INSERT INTO utterances (meeting_id, start_s, end_s, speaker, text) VALUES (?, ?, ?, ?, ?)",
                [(mid, u.start, u.end, u.speaker, u.text) for u in utterances],
            )
            self._con.executemany(
                "INSERT INTO speakers (meeting_id, idx, name) VALUES (?, ?, ?)",
                [(mid, i, n) for i, n in enumerate(names)],
            )
            self._con.commit()

    def utterances(self, mid: int) -> list[dict]:
        return self._q(
            "SELECT id, start_s, end_s, speaker, text FROM utterances WHERE meeting_id = ? ORDER BY start_s, id", (mid,)
        )

    def set_utterance_speaker(self, mid: int, uid: int, speaker: int, new_name: str) -> bool:
        """발언 하나의 화자를 바꾼다. speaker가 기존 화자 수와 같으면 새 화자(new_name)를 추가한다."""
        with self._lock:
            row = self._con.execute(
                "SELECT 1 FROM utterances WHERE id = ? AND meeting_id = ?", (uid, mid)
            ).fetchone()
            count = self._con.execute("SELECT COUNT(*) FROM speakers WHERE meeting_id = ?", (mid,)).fetchone()[0]
            if not row or not 0 <= speaker <= count:
                return False
            if speaker == count:
                self._con.execute(
                    "INSERT INTO speakers (meeting_id, idx, name) VALUES (?, ?, ?)", (mid, speaker, new_name)
                )
            self._con.execute("UPDATE utterances SET speaker = ? WHERE id = ?", (speaker, uid))
            self._con.commit()
            return True

    def speaker_names(self, mid: int) -> dict[int, str]:
        return {r["idx"]: r["name"] for r in self._q("SELECT idx, name FROM speakers WHERE meeting_id = ?", (mid,))}

    def rename_speakers(self, mid: int, names: dict[int, str]) -> None:
        """화자 이름을 바꾸고, 이미 만들어진 요약 속 이름도 함께 바꾼다."""
        old = self.speaker_names(mid)
        changes = {
            idx: new.strip()
            for idx, new in names.items()
            if idx in old and new.strip() and new.strip() != old[idx]
        }
        if not changes:
            return
        for idx, new in changes.items():
            self._q("UPDATE speakers SET name = ? WHERE meeting_id = ? AND idx = ?", (new, mid, idx))
        summary = self.summary(mid)
        if summary:
            # 두 단계로 바꿔서 A↔B 맞바꾸기에도 섞이지 않게 한다. 긴 이름부터 바꾼다.
            for idx in sorted(changes, key=lambda i: -len(old[i])):
                summary = replace_name(summary, old[idx], f"\x00{idx}\x00")
            for idx, new in changes.items():
                summary = replace_name(summary, f"\x00{idx}\x00", new)
            self.update_meeting(mid, summary_json=json.dumps(summary, ensure_ascii=False))

    def summary(self, mid: int) -> dict | None:
        m = self.get_meeting(mid)
        return json.loads(m["summary_json"]) if m and m["summary_json"] else None


def replace_name(obj, old: str, new: str):
    if isinstance(obj, str):
        return obj.replace(old, new)
    if isinstance(obj, list):
        return [replace_name(x, old, new) for x in obj]
    if isinstance(obj, dict):
        return {k: replace_name(v, old, new) for k, v in obj.items()}
    return obj
