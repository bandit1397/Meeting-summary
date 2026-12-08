"""음성 인식 결과와 화자 구분 결과를 합쳐 '누가 언제 무엇을 말했는지'로 만든다."""

from __future__ import annotations

from dataclasses import dataclass

from .diarize import Turn
from .stt import Segment, Word


@dataclass
class Utterance:
    start: float
    end: float
    speaker: int
    text: str


def speaker_at(start: float, end: float, turns: list[Turn]) -> int:
    """[start, end]와 가장 많이 겹치는 화자. 겹치는 구간이 없으면 가장 가까운 화자."""
    if not turns:
        return 0
    best, best_overlap = None, 0.0
    for t in turns:
        overlap = min(end, t.end) - max(start, t.start)
        if overlap > best_overlap:
            best, best_overlap = t.speaker, overlap
    if best is not None:
        return best
    mid = (start + end) / 2
    return min(turns, key=lambda t: min(abs(mid - t.start), abs(mid - t.end))).speaker


def assign_speakers(
    segments: list[Segment], turns: list[Turn], merge_gap: float = 1.0, max_len: float = 30.0
) -> list[Utterance]:
    """단어마다 화자를 붙이고, 화자가 바뀌는 곳에서 자르고, 같은 화자의 연속 발언은 합친다.
    한 사람이 오래 말해도 읽기 좋게 max_len초 정도에서 문장 단위로 나눈다."""
    pieces: list[Utterance] = []
    for seg in segments:
        current: Utterance | None = None
        for w in seg.words or [Word(seg.start, seg.end, seg.text)]:
            spk = speaker_at(w.start, w.end, turns)
            if current and current.speaker == spk:
                current.end = w.end
                current.text += w.text
            else:
                if current:
                    pieces.append(current)
                current = Utterance(w.start, w.end, spk, w.text)
        if current:
            pieces.append(current)

    merged: list[Utterance] = []
    for u in pieces:
        u.text = u.text.strip()
        if not u.text:
            continue
        if (
            merged
            and merged[-1].speaker == u.speaker
            and u.start - merged[-1].end <= merge_gap
            and u.end - merged[-1].start <= max_len
        ):
            merged[-1].end = u.end
            merged[-1].text = f"{merged[-1].text} {u.text}"
        else:
            merged.append(u)
    return merged


def default_name(index: int) -> str:
    """0 → 화자 A, 1 → 화자 B … 26 이상은 화자 27 형식."""
    return f"화자 {chr(ord('A') + index)}" if index < 26 else f"화자 {index + 1}"


def fmt_time(sec: float) -> str:
    sec = int(sec)
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def fmt_duration(sec: float) -> str:
    sec = int(round(sec))
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    if h:
        return f"{h}시간 {m}분"
    return f"{m}분 {s}초" if m else f"{s}초"
