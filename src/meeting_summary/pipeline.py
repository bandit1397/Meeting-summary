"""녹음 파일 처리: 변환 → 음성 인식 → 화자 구분 → 간략 요약.

작업은 백그라운드 스레드 하나에서 한 번에 하나씩 처리한다. 메모리가 8GB라서
각 단계의 모델을 쓰고 나면 바로 내려서 다음 단계가 쓸 수 있게 한다.
"""

from __future__ import annotations

import gc
import json
import logging
import queue
import threading
import traceback

from .align import assign_speakers, default_name, fmt_time
from .config import Settings
from .db import DB
from .summarize import Summarizer, SummaryUnavailable

log = logging.getLogger(__name__)

# 단계별 진행률 구간
P_CONVERT, P_STT, P_DIAR = 0.03, 0.70, 0.85


def transcript_lines(db: DB, mid: int) -> list[str]:
    names = db.speaker_names(mid)
    return [
        f"[{fmt_time(u['start_s'])}] {names.get(u['speaker'], default_name(u['speaker']))}: {u['text']}"
        for u in db.utterances(mid)
    ]


class Processor:
    def __init__(self, settings: Settings, db: DB):
        self.s = settings
        self.db = db
        self.summarizer = Summarizer(settings.llm_model, settings.ollama_url)
        self._jobs: queue.Queue[tuple[str, int]] = queue.Queue()
        threading.Thread(target=self._run, name="processor", daemon=True).start()

    def submit(self, mid: int) -> None:
        self._jobs.put(("process", mid))

    def submit_summary(self, mid: int) -> None:
        self.db.update_meeting(mid, status="summarizing", progress=P_DIAR, summary_error=None)
        self._jobs.put(("summarize", mid))

    def requeue_unfinished(self) -> None:
        """프로그램이 중간에 꺼졌던 작업을 다시 시작한다."""
        for m in self.db.list_meetings():
            if m["status"] in ("queued", "converting", "transcribing", "diarizing"):
                self.db.update_meeting(m["id"], status="queued", progress=0)
                self.submit(m["id"])
            elif m["status"] == "summarizing":
                self.submit_summary(m["id"])

    def _run(self) -> None:
        while True:
            kind, mid = self._jobs.get()
            try:
                if kind == "process":
                    self.process(mid)
                else:
                    self.summarize(mid)
            except Exception as e:  # noqa: BLE001 — 한 작업 실패가 작업자 스레드를 죽이지 않게
                log.error("%s %s 실패: %s", kind, mid, traceback.format_exc())
                self.db.update_meeting(mid, status="error", error=str(e))
            finally:
                gc.collect()

    def process(self, mid: int) -> None:
        m = self.db.get_meeting(mid)
        if not m:
            return
        from .stt import SAMPLE_RATE, WhisperSTT, load_audio

        # 1) 변환
        self.db.update_meeting(mid, status="converting", progress=0, error=None, summary_error=None)
        audio = load_audio(m["audio_path"])
        duration = len(audio) / SAMPLE_RATE
        self.db.update_meeting(mid, status="transcribing", progress=P_CONVERT, duration_s=duration)

        # 2) 음성 → 텍스트 (앞선 요약 모델이 그래픽카드 메모리를 쓰고 있으면 먼저 내린다)
        self.summarizer.unload()
        stt = WhisperSTT(self.s.stt_model, device=self.s.device, cpu_threads=self.s.cpu_threads)
        segments = stt.transcribe(
            audio,
            language=self.s.language,
            on_progress=lambda p: self.db.update_meeting(mid, progress=round(P_CONVERT + p * (P_STT - P_CONVERT), 3)),
        )
        del stt
        gc.collect()

        # 3) 화자 구분
        self.db.update_meeting(mid, status="diarizing", progress=P_STT)
        num = m["num_speakers"]
        turns = []
        if num != 1:
            from .diarize import Diarizer

            diar = Diarizer(
                self.s.model_path(self.s.diar_segmentation_model),
                self.s.model_path(self.s.diar_embedding_model),
                self.s.diar_threshold,
            )
            turns = diar.diarize(audio, num_speakers=num)
            del diar
        del audio
        gc.collect()

        utterances = assign_speakers(segments, turns)
        count = max((u.speaker for u in utterances), default=-1) + 1
        self.db.save_transcript(mid, utterances, [default_name(i) for i in range(count)])

        # 4) 간략 요약
        self.db.update_meeting(mid, status="summarizing", progress=P_DIAR)
        self.summarize(mid)

    def summarize(self, mid: int) -> None:
        lines = transcript_lines(self.db, mid)
        try:
            summary = self.summarizer.summarize(
                lines,
                on_progress=lambda p: self.db.update_meeting(mid, progress=round(P_DIAR + p * (1 - P_DIAR), 3)),
            )
            self.db.update_meeting(
                mid, status="done", progress=1.0, summary_json=json.dumps(summary, ensure_ascii=False), summary_error=None
            )
        except SummaryUnavailable as e:
            log.warning("요약 건너뜀: %s", e)
            self.db.update_meeting(mid, status="done", progress=1.0, summary_error=str(e))
