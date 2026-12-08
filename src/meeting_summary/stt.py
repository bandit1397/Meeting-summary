"""음성 → 텍스트 (faster-whisper, CPU int8)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

import numpy as np

SAMPLE_RATE = 16_000


def load_audio(path) -> np.ndarray:
    """어떤 녹음 파일(m4a, mp3, wav, flac, mp4 …)이든 16 kHz 모노 float32로 디코딩."""
    from faster_whisper.audio import decode_audio

    return decode_audio(str(path), sampling_rate=SAMPLE_RATE)


@dataclass
class Word:
    start: float
    end: float
    text: str


@dataclass
class Segment:
    start: float
    end: float
    text: str
    words: list[Word] = field(default_factory=list)


class WhisperSTT:
    def __init__(self, model: str, device: str = "cpu", cpu_threads: int = 4):
        from faster_whisper import WhisperModel

        self.model_name = model
        self._model = WhisperModel(model, device=device, compute_type="int8", cpu_threads=cpu_threads)

    def transcribe(
        self,
        audio: np.ndarray,
        language: str = "ko",
        on_progress: Callable[[float], None] | None = None,
    ) -> list[Segment]:
        duration = len(audio) / SAMPLE_RATE
        segments, _ = self._model.transcribe(
            audio,
            language=language,
            vad_filter=True,
            condition_on_previous_text=False,  # 반복·환각 방지
            word_timestamps=True,  # 화자 바뀌는 지점을 단어 단위로 자르기 위해
            beam_size=5,
        )
        out: list[Segment] = []
        for s in segments:  # 제너레이터: 반복하면서 실제로 디코딩됨
            words = [Word(w.start, w.end, w.word) for w in (s.words or [])]
            out.append(Segment(s.start, s.end, s.text.strip(), words))
            if on_progress and duration:
                on_progress(min(s.end / duration, 1.0))
        return out
