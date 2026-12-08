"""설정. MS_* 환경 변수로 바꿀 수 있다."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name: str, default: str) -> str:
    return os.environ.get(f"MS_{name}", default)


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", "data")))
    models_dir: Path = field(default_factory=lambda: Path(_env("MODELS_DIR", r"D:\models")))
    language: str = field(default_factory=lambda: _env("LANGUAGE", "ko"))

    # 음성 인식 장치: auto = 그래픽카드가 있으면 사용, 실패하면 CPU (cpu로 고정하려면 MS_DEVICE=cpu)
    # 이 PC 실측 large-v3-turbo: GTX 1050 RTF 0.13 (1시간 ≈ 8분) / CPU RTF 0.85 (1시간 ≈ 50분)
    stt_model: str = field(default_factory=lambda: _env("STT_MODEL", "large-v3-turbo"))
    device: str = field(default_factory=lambda: _env("DEVICE", "auto"))
    cpu_threads: int = field(default_factory=lambda: int(_env("CPU_THREADS", str(os.cpu_count() or 4))))

    # 화자 구분: sherpa-onnx (pyannote segmentation 3.0 + 화자 임베딩, ONNX, CPU, 토큰 불필요)
    diar_segmentation_model: str = field(
        default_factory=lambda: _env(
            "DIAR_SEGMENTATION", "diarization/sherpa-onnx-pyannote-segmentation-3-0/model.onnx"
        )
    )
    diar_embedding_model: str = field(
        default_factory=lambda: _env(
            "DIAR_EMBEDDING", "diarization/3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx"
        )
    )
    diar_threshold: float = field(default_factory=lambda: float(_env("DIAR_THRESHOLD", "0.5")))

    # 간략 요약: 로컬 Ollama. 8GB RAM에 맞는 소형 모델
    llm_model: str = field(default_factory=lambda: _env("LLM_MODEL", "qwen3:4b"))
    ollama_url: str = field(default_factory=lambda: _env("OLLAMA_URL", "http://127.0.0.1:11434"))

    # PDF 한글 글꼴
    font_regular: Path = field(default_factory=lambda: Path(_env("FONT", r"C:\Windows\Fonts\malgun.ttf")))
    font_bold: Path = field(default_factory=lambda: Path(_env("FONT_BOLD", r"C:\Windows\Fonts\malgunbd.ttf")))

    def model_path(self, rel: str) -> Path:
        p = Path(rel)
        return p if p.is_absolute() else self.models_dir / p

    @property
    def audio_dir(self) -> Path:
        return self.data_dir / "audio"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "meetings.db"
