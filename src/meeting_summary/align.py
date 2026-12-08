"""음성 인식 결과와 화자 구분 결과를 합쳐 '누가 언제 무엇을 말했는지'로 만든다."""

from __future__ import annotations

from dataclasses import dataclass, field

from .stt import Segment


@dataclass
class Utterance:
    start: float
    end: float
    speaker: int
    text: str
    words: list[tuple[float, float, str]] = field(default_factory=list)  # 말풍선 나누기 때 시간 계산용


def split_at_pauses(segments: list[Segment], pause: float = 0.6) -> list[Segment]:
    """음성 인식 구간을 단어 사이 쉼(pause초 이상)에서 나눈다.
    한 구간 안에서 화자가 바뀌는 경우(빠른 주고받기)는 대개 쉼이 있기 때문이다."""
    out: list[Segment] = []
    for seg in segments:
        if not seg.words:
            out.append(seg)
            continue
        cur = [seg.words[0]]
        for w in seg.words[1:]:
            if w.start - cur[-1].end >= pause:
                out.append(Segment(cur[0].start, cur[-1].end, "".join(x.text for x in cur).strip(), cur))
                cur = [w]
            else:
                cur.append(w)
        out.append(Segment(cur[0].start, cur[-1].end, "".join(x.text for x in cur).strip(), cur))
    return [s for s in out if s.text]


def assign_speakers(
    units: list[Segment], labels: list[int], merge_gap: float = 1.0, max_len: float = 30.0
) -> list[Utterance]:
    """발언 단위마다 화자를 붙이고, 같은 화자가 이어서 말한 것은 합친다.
    한 사람이 오래 말해도 읽기 좋게 max_len초 정도에서 문장 단위로 나눈다."""
    pieces = [
        Utterance(u.start, u.end, labels[i] if labels else 0, u.text, [(w.start, w.end, w.text) for w in u.words])
        for i, u in enumerate(units)
    ]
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
            merged[-1].words += u.words
        else:
            merged.append(u)
    return merged


def split_time(start: float, end: float, text: str, at: int, words: list) -> float:
    """text의 at번째 글자에서 나눌 때 두 번째 부분이 시작하는 시각.
    단어 시간이 있으면 그 단어의 시작 시각, 없으면 글자 수 비율로 어림한다."""
    before = len(text[:at].replace(" ", ""))
    if words:
        seen = 0
        for w_start, _w_end, w_text in words:
            if seen >= before:
                return min(max(w_start, start), end)
            seen += len(w_text.replace(" ", ""))
    total = len(text.replace(" ", "")) or 1
    return start + (end - start) * before / total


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
