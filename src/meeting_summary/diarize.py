"""화자 구분: 음성 인식이 찾은 발언(문장) 단위로 목소리 특징(임베딩)을 뽑아 비슷한 목소리끼리 묶는다.

예전 방식(pyannote 분할 + 자동 묶기)은 짧은 발언 사이에 긴 침묵이 있는 녹음에서
한 사람을 여러 명으로 나누거나(자동) 여러 사람을 한 명으로 합치는(인원 지정) 문제가 있었다.
발언 단위로 묶으면 문장 중간에서 화자가 바뀌는 일이 없고, 인원 수를 정확히 맞출 수 있다.
CPU, PyTorch·토큰 불필요 (sherpa-onnx 화자 임베딩 모델).
"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np

from .stt import SAMPLE_RATE, Segment

MIN_EMBED_S = 1.0  # 이보다 짧은 발언은 목소리 특징이 불안정 → 묶은 뒤 가장 비슷한 화자에 붙임
PAD_S = 0.15  # 발언 앞뒤로 조금 더 잘라서 목소리를 충분히 담는다


class Diarizer:
    def __init__(self, embedding_model: Path, threshold: float = 0.4):
        import sherpa_onnx

        if not Path(embedding_model).exists():
            raise FileNotFoundError(f"화자 구분 모델이 없습니다: {embedding_model}")
        self._ex = sherpa_onnx.SpeakerEmbeddingExtractor(
            sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=str(embedding_model), num_threads=max(1, os.cpu_count() or 2)
            )
        )
        self.threshold = threshold  # 자동 감지에서 '같은 사람'으로 볼 최소 유사도

    def embed(self, audio: np.ndarray, start: float, end: float) -> np.ndarray:
        a = int(max(0.0, start - PAD_S) * SAMPLE_RATE)
        b = int(min(len(audio) / SAMPLE_RATE, end + PAD_S) * SAMPLE_RATE)
        st = self._ex.create_stream()
        st.accept_waveform(SAMPLE_RATE, np.ascontiguousarray(audio[a:b], dtype=np.float32))
        st.input_finished()
        v = np.asarray(self._ex.compute(st), dtype=np.float32)
        return v / (np.linalg.norm(v) or 1.0)

    def diarize(self, audio: np.ndarray, segments: list[Segment], num_speakers: int | None = None) -> list[int]:
        """segments마다 화자 번호(0, 1, 2 … 처음 말한 순서)를 돌려준다."""
        if not segments:
            return []
        emb = np.stack([self.embed(audio, s.start, s.end) for s in segments])
        long_idx = [i for i, s in enumerate(segments) if s.end - s.start >= MIN_EMBED_S] or list(range(len(segments)))
        labels_long = cluster(emb[long_idx], num_speakers, self.threshold)

        # 화자별 평균 목소리 → 짧은 발언은 가장 비슷한 화자에게
        k = max(labels_long) + 1
        centroids = np.stack([emb[[long_idx[j] for j, l in enumerate(labels_long) if l == c]].mean(0) for c in range(k)])
        labels = [0] * len(segments)
        for j, i in enumerate(long_idx):
            labels[i] = labels_long[j]
        long_set = set(long_idx)
        for i in range(len(segments)):
            if i not in long_set:
                labels[i] = int(np.argmax(centroids @ emb[i]))
        return first_appearance_order(labels)


def cluster(emb: np.ndarray, num_speakers: int | None, threshold: float) -> list[int]:
    """평균 연결 군집화(코사인 유사도). 인원을 알면 그 수까지, 모르면 유사도가 threshold 밑으로 떨어질 때까지 합친다."""
    n = len(emb)
    if n == 0:
        return []
    target = min(num_speakers, n) if num_speakers else 1
    sim = emb @ emb.T
    clusters: list[list[int]] = [[i] for i in range(n)]
    # 군집 사이 평균 유사도 = 합계 / (크기 곱). 합계 행렬을 갱신해 O(n^2)씩 처리
    total = sim.copy()
    size = np.ones(n)
    alive = list(range(n))
    while len(alive) > target:
        best, pair = -2.0, None
        for x in range(len(alive)):
            a = alive[x]
            for y in range(x + 1, len(alive)):
                b = alive[y]
                s = total[a, b] / (size[a] * size[b])
                if s > best:
                    best, pair = s, (a, b)
        if not num_speakers and best < threshold:
            break
        a, b = pair
        total[a, :] += total[b, :]
        total[:, a] += total[:, b]
        size[a] += size[b]
        clusters[a] += clusters[b]
        alive.remove(b)
    labels = [0] * n
    for c, a in enumerate(alive):
        for i in clusters[a]:
            labels[i] = c
    return labels


def first_appearance_order(labels: list[int]) -> list[int]:
    ids: dict[int, int] = {}
    return [ids.setdefault(l, len(ids)) for l in labels]
