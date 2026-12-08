"""화자 구분 (sherpa-onnx: pyannote segmentation 3.0 + 화자 임베딩). CPU, PyTorch·토큰 불필요."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np


@dataclass
class Turn:
    start: float
    end: float
    speaker: int  # 0, 1, 2 … 처음 말한 순서


class Diarizer:
    def __init__(self, segmentation_model: Path, embedding_model: Path, threshold: float = 0.5):
        import sherpa_onnx

        missing = [str(p) for p in (segmentation_model, embedding_model) if not Path(p).exists()]
        if missing:
            raise FileNotFoundError("화자 구분 모델이 없습니다: " + ", ".join(missing))
        self._so = sherpa_onnx
        self._seg = str(segmentation_model)
        self._emb = str(embedding_model)
        self.threshold = threshold
        self._threads = max(1, os.cpu_count() or 2)

    def diarize(self, audio: np.ndarray, num_speakers: int | None = None) -> list[Turn]:
        so = self._so
        config = so.OfflineSpeakerDiarizationConfig(
            segmentation=so.OfflineSpeakerSegmentationModelConfig(
                pyannote=so.OfflineSpeakerSegmentationPyannoteModelConfig(model=self._seg),
                num_threads=self._threads,
            ),
            embedding=so.SpeakerEmbeddingExtractorConfig(model=self._emb, num_threads=self._threads),
            clustering=so.FastClusteringConfig(
                num_clusters=num_speakers if num_speakers else -1,
                threshold=self.threshold,
            ),
            min_duration_on=0.3,
            min_duration_off=0.5,
        )
        if not config.validate():
            raise RuntimeError("화자 구분 설정 오류")
        result = so.OfflineSpeakerDiarization(config).process(np.asarray(audio, dtype=np.float32))
        turns = [(r.start, r.end, r.speaker) for r in result.sort_by_start_time()]
        if not num_speakers:
            turns = drop_minor_speakers(turns)
        return relabel(turns)


def drop_minor_speakers(turns: list[tuple[float, float, int]], min_total: float = 2.0) -> list[tuple[float, float, int]]:
    """자동 감지에서 짧은 잡음이 가짜 화자가 되는 경우, 그 구간을 이웃 화자에게 넘긴다."""
    totals: dict[int, float] = {}
    for s, e, spk in turns:
        totals[spk] = totals.get(spk, 0.0) + (e - s)
    minor = {spk for spk, t in totals.items() if t < min_total}
    if not minor or len(minor) == len(totals):
        return turns
    out = list(turns)
    for i, (s, e, spk) in enumerate(out):
        if spk in minor:
            prev = next((out[j][2] for j in range(i - 1, -1, -1) if out[j][2] not in minor), None)
            nxt = next((out[j][2] for j in range(i + 1, len(out)) if out[j][2] not in minor), None)
            out[i] = (s, e, prev if prev is not None else nxt)
    return out


def relabel(turns: list[tuple[float, float, int]]) -> list[Turn]:
    """처음 말한 순서대로 0, 1, 2 … 로 번호를 다시 매긴다."""
    ids: dict[int, int] = {}
    return [Turn(s, e, ids.setdefault(spk, len(ids))) for s, e, spk in turns]
