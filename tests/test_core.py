import json

from fastapi.testclient import TestClient

import numpy as np

from meeting_summary.align import (
    Utterance,
    assign_speakers,
    default_name,
    fmt_duration,
    fmt_time,
    split_at_pauses,
)
from meeting_summary.config import Settings
from meeting_summary.db import DB
from meeting_summary.diarize import cluster, first_appearance_order
from meeting_summary.pdf import build_pdf
from meeting_summary.server import create_app
from meeting_summary.stt import Segment, Word
from meeting_summary.summarize import chunk_lines, clean


def test_split_at_pauses_and_assign():
    seg = Segment(0, 4, "안녕하세요 반갑습니다", [Word(0, 1, " 안녕하세요"), Word(2, 3, " 반갑습니다")])
    seg2 = Segment(3.2, 4, "네", [Word(3.2, 4, " 네")])
    units = split_at_pauses([seg, seg2])
    assert [u.text for u in units] == ["안녕하세요", "반갑습니다", "네"]
    out = assign_speakers(units, [0, 1, 1])
    assert [(u.speaker, u.text) for u in out] == [(0, "안녕하세요"), (1, "반갑습니다 네")]


def _voices():
    rng = np.random.default_rng(0)
    centers = rng.normal(size=(3, 64))
    labels = [0, 1, 0, 2, 1, 2, 0, 2]
    emb = np.stack([centers[l] + 0.35 * rng.normal(size=64) for l in labels])
    return emb / np.linalg.norm(emb, axis=1, keepdims=True), labels


def test_cluster_with_known_and_auto_count():
    emb, truth = _voices()
    assert first_appearance_order(cluster(emb, 3, 0.4)) == truth
    assert first_appearance_order(cluster(emb, None, 0.4)) == truth  # 자동 감지도 3명
    assert len(set(cluster(emb, 2, 0.4))) == 2
    assert cluster(emb[:1], 3, 0.4) == [0]


def test_long_monologue_is_split():
    segs = [Segment(i * 10, i * 10 + 9, f"문장{i}") for i in range(6)]
    out = assign_speakers(segs, [])
    assert len(out) == 2 and out[0].text == "문장0 문장1 문장2"


def test_no_turns_means_single_speaker():
    out = assign_speakers([Segment(0, 1, "하나")], [])
    assert out[0].speaker == 0


def test_stt_falls_back_to_cpu_when_gpu_fails(monkeypatch):
    from meeting_summary import stt

    loaded = []

    def fake_load(self, device):
        if device == "cuda":
            raise RuntimeError("CUDA out of memory")
        loaded.append(device)
        self.compute_type = "int8"
        self._model = object()

    monkeypatch.setattr(stt.WhisperSTT, "_load", fake_load)
    m = stt.WhisperSTT("large-v3-turbo", device="cuda")
    assert m.device == "cpu" and loaded == ["cpu"]


def test_formatting():
    assert default_name(0) == "화자 A" and default_name(2) == "화자 C"
    assert fmt_time(75) == "01:15" and fmt_time(3725) == "1:02:05"
    assert fmt_duration(74) == "1분 14초" and fmt_duration(3720) == "1시간 2분"


def test_summary_helpers():
    assert chunk_lines(["aaaa", "bbbb", "cc"], 9) == ["aaaa\nbbbb", "cc"]
    out = clean({"summary": ["a", " ", "b", "c", "d"], "decisions": ["x"], "todos": [{"task": "t", "owner": None}, {"task": ""}]})
    assert out == {"summary": ["a", "b", "c"], "decisions": ["x"], "todos": [{"task": "t", "owner": "", "due": ""}]}
    out = clean({"summary": [], "decisions": ["일정: 없", "예산: 없음", "해당 없음", "장소: 강화도"], "todos": [{"task": "없음"}]})
    assert out["decisions"] == ["장소: 강화도"] and out["todos"] == []


def _seed(db: DB) -> int:
    mid = db.create_meeting("여행 회의", "x.m4a", None)
    db.save_transcript(
        mid,
        [Utterance(0, 3, 0, "12월 중순 어떨까요?"), Utterance(3, 6, 1, "숙소는 제가 알아볼게요."), Utterance(6, 9, 2, "좋아요.")],
        ["화자 A", "화자 B", "화자 C"],
    )
    summary = {"summary": ["화자 B가 숙소, 화자 A가 일정"], "decisions": [], "todos": [{"task": "숙소", "owner": "화자 B", "due": ""}]}
    db.update_meeting(mid, status="done", progress=1.0, duration_s=9, summary_json=json.dumps(summary, ensure_ascii=False))
    return mid


def test_rename_updates_summary_including_swap(tmp_path):
    db = DB(tmp_path / "t.db")
    mid = _seed(db)
    db.rename_speakers(mid, {0: "화자 B", 1: "김 대리"})  # A↔B 이름이 섞이지 않아야 함
    assert db.speaker_names(mid) == {0: "화자 B", 1: "김 대리", 2: "화자 C"}
    s = db.summary(mid)
    assert s["summary"] == ["김 대리가 숙소, 화자 B가 일정"]
    assert s["todos"][0]["owner"] == "김 대리"


def test_pdf_builds_with_korean(tmp_path):
    db = DB(tmp_path / "t.db")
    mid = _seed(db)
    s = Settings()
    data = build_pdf(db.get_meeting(mid), db.utterances(mid), db.speaker_names(mid), db.summary(mid), s.font_regular, s.font_bold)
    assert data[:4] == b"%PDF" and len(data) > 5000
    data2 = build_pdf(db.get_meeting(mid), [], {}, None, s.font_regular, s.font_bold, include_decisions=False)
    assert data2[:4] == b"%PDF"


def test_api_flow(tmp_path, monkeypatch):
    monkeypatch.setenv("MS_DATA_DIR", str(tmp_path))
    app = create_app(Settings(), start_worker=False)
    c = TestClient(app)
    assert c.post("/api/meetings", files={"file": ("a.txt", b"x")}).status_code == 400
    r = c.post("/api/meetings", files={"file": ("rec.m4a", b"fake")}, data={"title": "주간 회의", "num_speakers": "3"})
    mid = r.json()["id"]
    m = c.get(f"/api/meetings/{mid}").json()
    assert m["title"] == "주간 회의" and m["status"] == "queued"
    assert c.get(f"/api/meetings/{mid}/pdf").status_code == 409

    db = app.state.db
    db.save_transcript(mid, [Utterance(0, 2, 0, "안녕하세요")], ["화자 A"])
    db.update_meeting(mid, status="done", progress=1.0, duration_s=2)
    assert c.put(f"/api/meetings/{mid}/speakers", json={"names": {"0": "박 주임"}}).json() == {"ok": True}
    assert c.get(f"/api/meetings/{mid}").json()["speakers"][0]["name"] == "박 주임"
    r = c.get(f"/api/meetings/{mid}/pdf?transcript=true&summary=false")
    assert r.status_code == 200 and r.content[:4] == b"%PDF"
    assert "filename*=UTF-8''" in r.headers["content-disposition"]
    assert c.get("/").status_code == 200
    assert c.delete(f"/api/meetings/{mid}").json() == {"ok": True}
    assert c.get("/api/meetings").json() == []


def test_change_speaker_of_one_utterance(tmp_path, monkeypatch):
    monkeypatch.setenv("MS_DATA_DIR", str(tmp_path))
    app = create_app(Settings(), start_worker=False)
    c = TestClient(app)
    db = app.state.db
    mid = _seed(db)
    lines = c.get(f"/api/meetings/{mid}").json()["utterances"]
    uid = lines[2]["id"]
    assert c.put(f"/api/meetings/{mid}/utterances/{uid}", json={"speaker": 0}).json() == {"ok": True}
    m = c.get(f"/api/meetings/{mid}").json()
    assert [u["speaker"] for u in m["utterances"]] == [0, 1, 0]
    assert [s["count"] for s in m["speakers"]] == [2, 1, 0]
    # 새 화자 추가 (화자 D)
    assert c.put(f"/api/meetings/{mid}/utterances/{uid}", json={"speaker": 3}).status_code == 200
    m = c.get(f"/api/meetings/{mid}").json()
    assert m["speakers"][3]["name"] == "화자 D" and m["utterances"][2]["speaker"] == 3
    # 없는 화자 번호, 다른 회의의 발언은 거절
    assert c.put(f"/api/meetings/{mid}/utterances/{uid}", json={"speaker": 9}).status_code == 404
    other = _seed(db)
    assert c.put(f"/api/meetings/{other}/utterances/{uid}", json={"speaker": 0}).status_code == 404
    # PDF에도 바뀐 화자가 쓰임
    assert c.get(f"/api/meetings/{mid}/pdf").status_code == 200


def test_split_and_merge_utterance(tmp_path, monkeypatch):
    from meeting_summary.align import split_time

    # 단어 시간이 있으면 그 단어의 시작 시각, 없으면 글자 비율
    words = [(10.0, 10.8, " 배터리는"), (10.9, 11.5, " 멀쩡합니다."), (13.0, 13.6, " 그럼"), (13.7, 14.5, " 왜요?")]
    assert split_time(10, 14.5, "배터리는 멀쩡합니다. 그럼 왜요?", 12, words) == 13.0
    assert split_time(0, 10, "가나 다라", 3, []) == 5.0

    monkeypatch.setenv("MS_DATA_DIR", str(tmp_path))
    app = create_app(Settings(), start_worker=False)
    c = TestClient(app)
    db = app.state.db
    mid = db.create_meeting("t", "x.m4a", None)
    db.save_transcript(mid, [Utterance(10, 14.5, 0, "배터리는 멀쩡합니다. 그럼 왜요?", words), Utterance(15, 16, 1, "네")],
                       ["화자 A", "화자 B"])
    db.update_meeting(mid, status="done")
    uid = c.get(f"/api/meetings/{mid}").json()["utterances"][0]["id"]
    assert c.post(f"/api/meetings/{mid}/utterances/{uid}/split", json={"at": 3}).status_code == 400  # 단어 중간
    assert c.post(f"/api/meetings/{mid}/utterances/{uid}/split", json={"at": 12}).json() == {"ok": True}
    u = c.get(f"/api/meetings/{mid}").json()["utterances"]
    assert [(x["text"], x["start_s"], x["end_s"], x["speaker"]) for x in u] == [
        ("배터리는 멀쩡합니다.", 10, 13.0, 0), ("그럼 왜요?", 13.0, 14.5, 0), ("네", 15, 16, 1)]
    # 나눈 뒤 다시 나누기에도 단어 시간이 남아 있음
    assert c.post(f"/api/meetings/{mid}/utterances/{u[1]['id']}/split", json={"at": 3}).json() == {"ok": True}
    assert c.get(f"/api/meetings/{mid}").json()["utterances"][2]["start_s"] == 13.7
    # 합치기: 같은 화자만, 첫 발언은 불가
    u = c.get(f"/api/meetings/{mid}").json()["utterances"]
    assert c.post(f"/api/meetings/{mid}/utterances/{u[0]['id']}/merge").status_code == 400
    assert c.post(f"/api/meetings/{mid}/utterances/{u[3]['id']}/merge").status_code == 400  # 화자 B
    assert c.post(f"/api/meetings/{mid}/utterances/{u[2]['id']}/merge").json() == {"ok": True}
    assert c.post(f"/api/meetings/{mid}/utterances/{u[1]['id']}/merge").json() == {"ok": True}
    u = c.get(f"/api/meetings/{mid}").json()["utterances"]
    assert [(x["text"], x["end_s"]) for x in u] == [("배터리는 멀쩡합니다. 그럼 왜요?", 14.5), ("네", 16)]


def test_edit_text_and_insert_between(tmp_path, monkeypatch):
    monkeypatch.setenv("MS_DATA_DIR", str(tmp_path))
    app = create_app(Settings(), start_worker=False)
    c = TestClient(app)
    db = app.state.db
    mid = _seed(db)  # A 0~3, B 3~6, C 6~9
    u = c.get(f"/api/meetings/{mid}").json()["utterances"]
    # 내용 고치기
    assert c.put(f"/api/meetings/{mid}/utterances/{u[0]['id']}/text", json={"text": "  12월 말은  어떨까요? "}).json() == {"ok": True}
    assert c.put(f"/api/meetings/{mid}/utterances/{u[0]['id']}/text", json={"text": "  "}).status_code == 400
    # A와 B 사이에 B의 말, 그 사이에 또 새 화자 D의 말
    assert c.post(f"/api/meetings/{mid}/utterances/{u[0]['id']}/insert", json={"speaker": 1, "text": "좋아요"}).json() == {"ok": True}
    assert c.post(f"/api/meetings/{mid}/utterances/{u[0]['id']}/insert", json={"speaker": 3, "text": "저도요"}).json() == {"ok": True}
    assert c.post(f"/api/meetings/{mid}/utterances/{u[0]['id']}/insert", json={"speaker": 9, "text": "x"}).status_code == 400
    m = c.get(f"/api/meetings/{mid}").json()
    assert [(x["speaker"], x["text"]) for x in m["utterances"]] == [
        (0, "12월 말은 어떨까요?"), (3, "저도요"), (1, "좋아요"), (1, "숙소는 제가 알아볼게요."), (2, "좋아요.")]
    assert m["speakers"][3]["name"] == "화자 D"
    # 끼워 넣은 뒤에도 나누기·합치기 순서가 맞음
    ids = [x["id"] for x in m["utterances"]]
    assert c.post(f"/api/meetings/{mid}/utterances/{ids[3]}/merge").json() == {"ok": True}
    assert [x["text"] for x in c.get(f"/api/meetings/{mid}").json()["utterances"]][2] == "좋아요 숙소는 제가 알아볼게요."
    # 마지막 발언 아래에도 추가 가능
    assert c.post(f"/api/meetings/{mid}/utterances/{ids[4]}/insert", json={"speaker": 0, "text": "끝"}).status_code == 200
    assert c.get(f"/api/meetings/{mid}").json()["utterances"][-1]["text"] == "끝"


def test_old_db_gets_order_column(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE meetings (id INTEGER PRIMARY KEY, title TEXT, created_at TEXT, audio_path TEXT, num_speakers INTEGER,"
        " status TEXT, progress REAL, duration_s REAL, error TEXT, summary_json TEXT, summary_error TEXT);"
        "CREATE TABLE utterances (id INTEGER PRIMARY KEY, meeting_id INTEGER, start_s REAL, end_s REAL, speaker INTEGER, text TEXT);"
        "INSERT INTO meetings VALUES (1,'t','2026-01-01','x',NULL,'done',1,9,NULL,NULL,NULL);"
        "INSERT INTO utterances VALUES (1,1,5,6,0,'둘째'),(2,1,0,1,1,'첫째');"
    )
    con.commit(); con.close()
    db = DB(path)
    assert [u["text"] for u in db.utterances(1)] == ["첫째", "둘째"]


def test_delete_utterance(tmp_path, monkeypatch):
    monkeypatch.setenv("MS_DATA_DIR", str(tmp_path))
    app = create_app(Settings(), start_worker=False)
    c = TestClient(app)
    db = app.state.db
    mid = _seed(db)
    other = _seed(db)
    u = c.get(f"/api/meetings/{mid}").json()["utterances"]
    assert c.delete(f"/api/meetings/{other}/utterances/{u[1]['id']}").status_code == 404  # 다른 회의의 발언
    assert c.delete(f"/api/meetings/{mid}/utterances/{u[1]['id']}").json() == {"ok": True}
    assert [x["text"] for x in c.get(f"/api/meetings/{mid}").json()["utterances"]] == ["12월 중순 어떨까요?", "좋아요."]
    assert c.delete(f"/api/meetings/{mid}/utterances/{u[1]['id']}").status_code == 404
