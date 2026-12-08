"""웹 서버 (FastAPI): 휴대폰·PC 브라우저에서 쓰는 화면과 API."""

from __future__ import annotations

import re
import shutil
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .align import default_name
from .config import Settings
from .db import DB
from .pdf import build_pdf, speaker_color
from .pipeline import Processor

WEB = Path(__file__).parent / "web"
AUDIO_EXT = {".m4a", ".mp3", ".wav", ".flac", ".aac", ".ogg", ".opus", ".amr", ".3gp", ".mp4", ".webm", ".wma"}


class Rename(BaseModel):
    names: dict[int, str]


class SetSpeaker(BaseModel):
    speaker: int


class EditText(BaseModel):
    text: str


class Insert(BaseModel):
    speaker: int
    text: str


class Split(BaseModel):
    at: int  # 나눌 글자 위치 (띄어쓰기 자리)


def safe_filename(text: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", text).strip("_") or "회의"


def create_app(settings: Settings | None = None, start_worker: bool = True) -> FastAPI:
    s = settings or Settings()
    s.audio_dir.mkdir(parents=True, exist_ok=True)
    db = DB(s.db_path)
    proc = Processor(s, db) if start_worker else None
    if proc:
        proc.requeue_unfinished()

    app = FastAPI(title="AI 회의록")
    app.state.db = db
    app.state.processor = proc
    app.mount("/static", StaticFiles(directory=WEB), name="static")

    def meeting_or_404(mid: int) -> dict:
        m = db.get_meeting(mid)
        if not m:
            raise HTTPException(404, "회의를 찾을 수 없습니다")
        return m

    @app.get("/")
    def index():
        return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/api/status")
    def status():
        summarizer = proc.summarizer if proc else None
        from .stt import resolve_device

        return {
            "stt_model": s.stt_model,
            "stt_device": resolve_device(s.device),
            "llm_model": s.llm_model,
            "summary_ready": bool(summarizer and summarizer.available()),
        }

    @app.get("/api/meetings")
    def list_meetings():
        return db.list_meetings()

    @app.post("/api/meetings")
    def upload(file: UploadFile = File(...), title: str = Form(""), num_speakers: int = Form(0)):
        ext = Path(file.filename or "").suffix.lower()
        if ext not in AUDIO_EXT:
            raise HTTPException(400, "녹음 파일 형식이 아닙니다 (M4A·MP3·WAV·FLAC 등)")
        title = title.strip() or f"{datetime.now():%m월 %d일} 회의"
        num = num_speakers if 1 <= num_speakers <= 10 else None
        mid = db.create_meeting(title, "", num)
        path = s.audio_dir / f"{mid}{ext}"
        with path.open("wb") as out:
            shutil.copyfileobj(file.file, out, length=1024 * 1024)
        db.set_audio_path(mid, str(path))
        if proc:
            proc.submit(mid)
        return {"id": mid}

    @app.get("/api/meetings/{mid}")
    def get_meeting(mid: int):
        m = meeting_or_404(mid)
        names = db.speaker_names(mid)
        utterances = db.utterances(mid)
        counts = {i: 0 for i in names}
        for u in utterances:
            counts[u["speaker"]] = counts.get(u["speaker"], 0) + 1
        return {
            "id": m["id"],
            "title": m["title"],
            "created_at": m["created_at"],
            "status": m["status"],
            "progress": m["progress"],
            "duration_s": m["duration_s"],
            "error": m["error"],
            "summary_error": m["summary_error"],
            "summary": db.summary(mid),
            "speakers": [
                {"idx": i, "name": n, "label": default_name(i), "color": speaker_color(i), "count": counts[i]}
                for i, n in sorted(names.items())
            ],
            "utterances": utterances,
        }

    @app.put("/api/meetings/{mid}/speakers")
    def rename(mid: int, body: Rename):
        meeting_or_404(mid)
        db.rename_speakers(mid, body.names)
        return {"ok": True}

    @app.put("/api/meetings/{mid}/utterances/{uid}")
    def set_speaker(mid: int, uid: int, body: SetSpeaker):
        editable(mid)
        if body.speaker >= 26:
            raise HTTPException(400, "화자는 26명까지입니다")
        if not db.set_utterance_speaker(mid, uid, body.speaker, default_name(body.speaker)):
            raise HTTPException(404, "발언이나 화자를 찾을 수 없습니다")
        return {"ok": True}

    def editable(mid: int) -> None:
        if meeting_or_404(mid)["status"] != "done":
            raise HTTPException(409, "회의록이 완성된 뒤에 고칠 수 있습니다")

    @app.put("/api/meetings/{mid}/utterances/{uid}/text")
    def edit_text(mid: int, uid: int, body: EditText):
        editable(mid)
        if not db.set_utterance_text(mid, uid, body.text[:5000]):
            raise HTTPException(400, "내용이 비어 있거나 발언을 찾을 수 없습니다")
        return {"ok": True}

    @app.post("/api/meetings/{mid}/utterances/{uid}/insert")
    def insert(mid: int, uid: int, body: Insert):
        editable(mid)
        if body.speaker >= 26:
            raise HTTPException(400, "화자는 26명까지입니다")
        if not db.insert_after(mid, uid, body.speaker, body.text[:5000], default_name(body.speaker)):
            raise HTTPException(400, "내용이 비어 있거나 발언·화자를 찾을 수 없습니다")
        return {"ok": True}

    @app.delete("/api/meetings/{mid}/utterances/{uid}")
    def delete_utterance(mid: int, uid: int):
        editable(mid)
        if not db.delete_utterance(mid, uid):
            raise HTTPException(404, "발언을 찾을 수 없습니다")
        return {"ok": True}

    @app.post("/api/meetings/{mid}/utterances/{uid}/split")
    def split(mid: int, uid: int, body: Split):
        editable(mid)
        if not db.split_utterance(mid, uid, body.at):
            raise HTTPException(400, "이 자리에서는 나눌 수 없습니다")
        return {"ok": True}

    @app.post("/api/meetings/{mid}/utterances/{uid}/merge")
    def merge(mid: int, uid: int):
        editable(mid)
        if not db.merge_with_previous(mid, uid):
            raise HTTPException(400, "바로 위 말풍선과 화자가 같을 때만 합칠 수 있습니다")
        return {"ok": True}

    @app.post("/api/meetings/{mid}/summarize")
    def resummarize(mid: int):
        m = meeting_or_404(mid)
        if m["status"] not in ("done", "error") or not db.utterances(mid):
            raise HTTPException(409, "녹취록이 완성된 뒤에 요약할 수 있습니다")
        if proc:
            proc.submit_summary(mid)
        return {"ok": True}

    @app.delete("/api/meetings/{mid}")
    def delete(mid: int):
        m = meeting_or_404(mid)
        if m["status"] not in ("done", "error"):
            raise HTTPException(409, "처리 중인 회의는 지울 수 없습니다")
        db.delete_meeting(mid)
        Path(m["audio_path"]).unlink(missing_ok=True)
        return {"ok": True}

    @app.get("/api/meetings/{mid}/pdf")
    def pdf(mid: int, summary: bool = True, decisions: bool = True, transcript: bool = True):
        m = meeting_or_404(mid)
        if m["status"] != "done":
            raise HTTPException(409, "회의록이 아직 완성되지 않았습니다")
        data = build_pdf(
            m, db.utterances(mid), db.speaker_names(mid), db.summary(mid), s.font_regular, s.font_bold,
            include_summary=summary, include_decisions=decisions, include_transcript=transcript,
        )
        name = f"회의록_{safe_filename(m['title'])}_{m['created_at'][:10].replace('-', '')}.pdf"
        return Response(
            data,
            media_type="application/pdf",
            headers={"Content-Disposition": f"attachment; filename=\"meeting.pdf\"; filename*=UTF-8''{quote(name)}"},
        )

    return app
