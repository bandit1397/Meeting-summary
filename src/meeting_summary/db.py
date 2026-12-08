"""SQLite 저장소: 회의, 발언, 화자 이름, 요약."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

from .align import split_time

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
    text TEXT NOT NULL,
    words TEXT,  -- [[시작, 끝, 단어], ...] JSON (말풍선 나누기용)
    seq REAL     -- 화면에 보이는 순서 (나누기·끼워 넣기 때 사이 값)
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
            cols = {r[1] for r in self._con.execute("PRAGMA table_info(utterances)")}
            if "words" not in cols:  # 이전 버전 DB
                self._con.execute("ALTER TABLE utterances ADD COLUMN words TEXT")
            if "seq" not in cols:
                self._con.execute("ALTER TABLE utterances ADD COLUMN seq REAL")
                self._con.execute(
                    "UPDATE utterances SET seq = (SELECT COUNT(*) FROM utterances u2"
                    " WHERE u2.meeting_id = utterances.meeting_id AND"
                    " (u2.start_s < utterances.start_s OR (u2.start_s = utterances.start_s AND u2.id < utterances.id)))"
                )
            self._con.commit()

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
                "INSERT INTO utterances (meeting_id, start_s, end_s, speaker, text, words, seq) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(mid, u.start, u.end, u.speaker, u.text, _words_json(u), i) for i, u in enumerate(utterances)],
            )
            self._con.executemany(
                "INSERT INTO speakers (meeting_id, idx, name) VALUES (?, ?, ?)",
                [(mid, i, n) for i, n in enumerate(names)],
            )
            self._con.commit()

    def utterances(self, mid: int) -> list[dict]:
        return self._q(
            "SELECT id, start_s, end_s, speaker, text FROM utterances WHERE meeting_id = ? ORDER BY seq, id", (mid,)
        )

    # 녹취록 고치기 (호출하는 쪽에서 self._lock을 잡는다)
    def _rows(self, mid: int) -> list[sqlite3.Row]:
        return self._con.execute(
            "SELECT * FROM utterances WHERE meeting_id = ? ORDER BY seq, id", (mid,)
        ).fetchall()

    @staticmethod
    def _find(rows, uid: int) -> int | None:
        return next((i for i, r in enumerate(rows) if r["id"] == uid), None)

    @staticmethod
    def _seq_after(rows, pos: int) -> float:
        """rows[pos] 바로 뒤에 들어갈 순서 값."""
        cur = rows[pos]["seq"]
        return (cur + rows[pos + 1]["seq"]) / 2 if pos + 1 < len(rows) else cur + 1

    def _ensure_speaker(self, mid: int, speaker: int, new_name: str) -> bool:
        """speaker가 기존 화자이면 그대로, 화자 수와 같으면 새 화자를 추가한다."""
        count = self._con.execute("SELECT COUNT(*) FROM speakers WHERE meeting_id = ?", (mid,)).fetchone()[0]
        if not 0 <= speaker <= count:
            return False
        if speaker == count:
            self._con.execute("INSERT INTO speakers (meeting_id, idx, name) VALUES (?, ?, ?)", (mid, speaker, new_name))
        return True

    def _insert(self, mid: int, start: float, end: float, speaker: int, text: str, words, seq: float) -> None:
        self._con.execute(
            "INSERT INTO utterances (meeting_id, start_s, end_s, speaker, text, words, seq) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (mid, start, end, speaker, text, words, seq),
        )

    def set_utterance_speaker(self, mid: int, uid: int, speaker: int, new_name: str) -> bool:
        """발언 하나의 화자를 바꾼다. speaker가 기존 화자 수와 같으면 새 화자(new_name)를 추가한다."""
        with self._lock:
            if self._find(self._rows(mid), uid) is None or not self._ensure_speaker(mid, speaker, new_name):
                return False
            self._con.execute("UPDATE utterances SET speaker = ? WHERE id = ?", (speaker, uid))
            self._con.commit()
            return True

    def set_utterance_text(self, mid: int, uid: int, text: str) -> bool:
        """발언 내용을 고친다. 글자가 바뀌면 단어 시간은 더 맞지 않으므로 버린다."""
        text = " ".join(text.split())
        with self._lock:
            rows = self._rows(mid)
            pos = self._find(rows, uid)
            if pos is None or not text:
                return False
            row = rows[pos]
            same = text.replace(" ", "") == row["text"].replace(" ", "")
            self._con.execute(
                "UPDATE utterances SET text = ?, words = ? WHERE id = ?", (text, row["words"] if same else None, uid)
            )
            self._con.commit()
            return True

    def insert_after(self, mid: int, uid: int, speaker: int, text: str, new_name: str) -> bool:
        """발언 uid 바로 아래에 새 발언을 끼워 넣는다 (녹음에서 빠진 말 등)."""
        text = " ".join(text.split())
        with self._lock:
            rows = self._rows(mid)
            pos = self._find(rows, uid)
            if pos is None or not text or not self._ensure_speaker(mid, speaker, new_name):
                return False
            cur = rows[pos]
            nxt = rows[pos + 1]["start_s"] if pos + 1 < len(rows) else cur["end_s"]
            start = min(cur["end_s"], max(nxt, cur["start_s"]))
            self._insert(mid, start, max(start, nxt), speaker, text, None, self._seq_after(rows, pos))
            self._con.commit()
            return True

    def split_utterance(self, mid: int, uid: int, at: int) -> bool:
        """발언 하나를 text의 at번째 글자(띄어쓰기 자리)에서 둘로 나눈다. 둘 다 같은 화자로 시작한다."""
        with self._lock:
            rows = self._rows(mid)
            pos = self._find(rows, uid)
            if pos is None:
                return False
            row = rows[pos]
            text = row["text"]
            first, second = text[:at].strip(), text[at:].strip()
            if not (0 < at < len(text)) or not first or not second or text[at - 1] != " " and text[at] != " ":
                return False
            words = json.loads(row["words"]) if row["words"] else []
            t = split_time(row["start_s"], row["end_s"], text, at, words)
            n = len(first.replace(" ", ""))
            w1, w2, seen = [], [], 0
            for w in words:
                (w1 if seen < n else w2).append(w)
                seen += len(w[2].replace(" ", ""))
            self._con.execute(
                "UPDATE utterances SET end_s = ?, text = ?, words = ? WHERE id = ?",
                (t, first, json.dumps(w1, ensure_ascii=False) if words else None, uid),
            )
            self._insert(mid, t, row["end_s"], row["speaker"], second,
                         json.dumps(w2, ensure_ascii=False) if words else None, self._seq_after(rows, pos))
            self._con.commit()
            return True

    def delete_utterance(self, mid: int, uid: int) -> bool:
        with self._lock:
            cur = self._con.execute("DELETE FROM utterances WHERE id = ? AND meeting_id = ?", (uid, mid))
            self._con.commit()
            return cur.rowcount > 0

    def merge_with_previous(self, mid: int, uid: int) -> bool:
        """발언을 바로 앞 발언에 합친다 (같은 화자일 때만)."""
        with self._lock:
            rows = self._rows(mid)
            pos = self._find(rows, uid)
            if not pos:  # 없거나 첫 발언
                return False
            prev, cur = rows[pos - 1], rows[pos]
            if prev["speaker"] != cur["speaker"]:
                return False
            words = json.loads(prev["words"]) + json.loads(cur["words"]) if prev["words"] and cur["words"] else None
            self._con.execute(
                "UPDATE utterances SET end_s = ?, text = ?, words = ? WHERE id = ?",
                (max(prev["end_s"], cur["end_s"]), f"{prev['text']} {cur['text']}",
                 json.dumps(words, ensure_ascii=False) if words is not None else None, prev["id"]),
            )
            self._con.execute("DELETE FROM utterances WHERE id = ?", (uid,))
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


def _words_json(u) -> str | None:
    words = getattr(u, "words", None)
    return json.dumps([list(w) for w in words], ensure_ascii=False) if words else None


def replace_name(obj, old: str, new: str):
    if isinstance(obj, str):
        return obj.replace(old, new)
    if isinstance(obj, list):
        return [replace_name(x, old, new) for x in obj]
    if isinstance(obj, dict):
        return {k: replace_name(v, old, new) for k, v in obj.items()}
    return obj
