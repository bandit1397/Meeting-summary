"""음성 → 텍스트 (faster-whisper).

그래픽카드(NVIDIA, CUDA)가 있으면 쓰고, 없거나 실패하면 CPU로 처리한다.
이 PC 실측 (61초 녹음, large-v3-turbo): GTX 1050 7.6초 / CPU 51초, 결과 텍스트 동일.
"""

from __future__ import annotations

import logging
import os
import site
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

log = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
_dll_dirs_added = False


def load_audio(path) -> np.ndarray:
    """어떤 녹음 파일(m4a, mp3, wav, flac, mp4 …)이든 16 kHz 모노 float32로 디코딩."""
    from faster_whisper.audio import decode_audio

    return decode_audio(str(path), sampling_rate=SAMPLE_RATE)


def add_cuda_dll_dirs() -> None:
    """윈도우: pip로 설치한 CUDA 라이브러리(nvidia-cublas-cu12, nvidia-cudnn-cu12)를 찾을 수 있게 한다."""
    global _dll_dirs_added
    if _dll_dirs_added or sys.platform != "win32":
        return
    for sp in site.getsitepackages():
        for bin_dir in Path(sp).glob("nvidia/*/bin"):
            os.add_dll_directory(str(bin_dir))
            os.environ["PATH"] = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
    _dll_dirs_added = True


def resolve_device(device: str) -> str:
    """auto → 그래픽카드가 보이면 cuda, 아니면 cpu."""
    if device != "auto":
        return device
    add_cuda_dll_dirs()
    try:
        import ctranslate2

        return "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
    except Exception:  # noqa: BLE001
        return "cpu"


def compute_type_for(device: str) -> str:
    # GTX 10xx(Pascal)는 float16이 느려서 int8을 쓴다. 최신 그래픽카드는 int8_float16.
    if device == "cuda":
        try:
            import ctranslate2

            if "int8_float16" in ctranslate2.get_supported_compute_types("cuda"):
                return "int8_float16"
        except Exception:  # noqa: BLE001
            pass
    return "int8"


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
    def __init__(self, model: str, device: str = "auto", cpu_threads: int = 4):
        self.model_name = model
        self.cpu_threads = cpu_threads
        self.device = resolve_device(device)
        try:
            self._load(self.device)
        except Exception as e:  # noqa: BLE001 — 그래픽카드 문제(메모리 부족, 드라이버)면 CPU로
            if self.device == "cpu":
                raise
            log.warning("그래픽카드로 모델을 올리지 못해 CPU로 처리합니다: %s", e)
            self.device = "cpu"
            self._load("cpu")
        log.info("음성 인식: %s on %s (%s)", model, self.device, self.compute_type)

    def _load(self, device: str) -> None:
        from faster_whisper import WhisperModel

        self.compute_type = compute_type_for(device)
        self._model = WhisperModel(
            self.model_name, device=device, compute_type=self.compute_type, cpu_threads=self.cpu_threads
        )

    def transcribe(
        self,
        audio: np.ndarray,
        language: str = "ko",
        on_progress: Callable[[float], None] | None = None,
    ) -> list[Segment]:
        try:
            return self._transcribe(audio, language, on_progress)
        except Exception as e:  # noqa: BLE001
            if self.device == "cpu":
                raise
            log.warning("그래픽카드 처리 중 오류가 나서 CPU로 다시 처리합니다: %s", e)
            self._model = None
            self.device = "cpu"
            self._load("cpu")
            return self._transcribe(audio, language, on_progress)

    def _transcribe(self, audio, language, on_progress) -> list[Segment]:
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
