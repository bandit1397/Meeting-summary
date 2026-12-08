"""간략 요약: 로컬 Ollama로 3줄 요약 · 결정 사항 · 할 일을 만든다 (외부 전송 없음).

긴 회의는 녹취록을 조각으로 나눠 조각별로 정리한 뒤(map), 그 결과를 다시 합친다(reduce).
CPU + 8GB RAM에서 모델 문맥(num_ctx)을 작게 유지하기 위해서다.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "array", "items": {"type": "string"}},
        "decisions": {"type": "array", "items": {"type": "string"}},
        "todos": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "task": {"type": "string"},
                    "owner": {"type": "string"},
                    "due": {"type": "string"},
                },
                "required": ["task", "owner", "due"],
            },
        },
    },
    "required": ["summary", "decisions", "todos"],
}

RULES = """작성 규칙:
- 반드시 한국어로, 녹취록에 있는 내용만 쓴다. 없는 내용을 지어내지 않는다.
- 사람은 녹취록 줄 앞에 적힌 화자 이름 그대로 부른다 (예: "화자 B", "김 팀장").
- summary: 회의 전체를 한 문장씩 3개로 요약한다. 무엇을 논의했고, 무엇을 정했고, 누가 무엇을 맡았는지.
- decisions: 회의에서 정해지거나 합의된 사항을 빠짐없이 하나씩 쓴다 (날짜, 장소, 금액, 방법 등).
  누군가 제안하고 반대 없이 받아들여졌으면 결정으로 본다.
- todos: "제가 ~하겠습니다", "~해 주세요"처럼 누군가 맡은 일을 빠짐없이 하나씩 쓴다.
  owner = 그 일을 맡은 사람의 화자 이름, due = 말한 기한 그대로 (예: "이번 주 금요일"), 기한을 말하지 않았으면 "".
- 해당하는 내용이 정말 없을 때만 빈 목록으로 둔다.

출력 예시 (형식만 참고, 내용은 녹취록에서):
{"summary": ["...을 논의했다.", "...로 정했다.", "...은 화자 A가 맡는다."],
 "decisions": ["일정: ...", "예산: ..."],
 "todos": [{"task": "자료 정리", "owner": "화자 A", "due": "다음 주 월요일"}]}"""

MAP_PROMPT = """다음은 회의 녹취록의 일부다. 이 부분에서 나온 핵심 내용, 결정 사항, 할 일을 JSON으로 정리하라.
{rules}

녹취록:
{text}
"""

ONE_PROMPT = """다음은 회의 녹취록 전체다. 회의록용 간략 요약을 JSON으로 작성하라.
{rules}

녹취록:
{text}
"""

REDUCE_PROMPT = """다음은 긴 회의를 여러 부분으로 나눠 정리한 결과다. 이것을 합쳐 회의 전체의 간략 요약을 JSON으로 작성하라.
중복은 합치고, 나중에 바뀐 결정은 최종 내용만 남긴다.
{rules}

부분별 정리:
{text}
"""


class SummaryUnavailable(RuntimeError):
    """Ollama가 설치·실행되지 않았거나 모델이 없음."""


def empty_summary() -> dict:
    return {"summary": [], "decisions": [], "todos": []}


def chunk_lines(lines: list[str], max_chars: int) -> list[str]:
    chunks: list[str] = []
    cur: list[str] = []
    size = 0
    for line in lines:
        if cur and size + len(line) > max_chars:
            chunks.append("\n".join(cur))
            cur, size = [], 0
        cur.append(line)
        size += len(line) + 1
    if cur:
        chunks.append("\n".join(cur))
    return chunks


def clean(data: dict) -> dict:
    """모델 출력의 모양을 보정한다 (빈 값 제거, 3줄 제한)."""
    out = empty_summary()
    out["summary"] = [s.strip() for s in data.get("summary", []) if isinstance(s, str) and s.strip()][:3]
    out["decisions"] = [s.strip() for s in data.get("decisions", []) if isinstance(s, str) and s.strip()]
    for t in data.get("todos", []):
        if isinstance(t, dict) and str(t.get("task", "")).strip():
            out["todos"].append(
                {k: str(t.get(k, "") or "").strip() for k in ("task", "owner", "due")}
            )
    return out


class Summarizer:
    def __init__(self, model: str, url: str = "http://127.0.0.1:11434", chunk_chars: int = 4000, timeout: float = 1800):
        self.model = model
        self.url = url.rstrip("/")
        self.chunk_chars = chunk_chars
        self.timeout = timeout

    def available(self) -> bool:
        """Ollama가 실행 중이고 모델이 받아져 있는지."""
        try:
            with urllib.request.urlopen(f"{self.url}/api/tags", timeout=2) as r:
                names = {m.get("name") for m in json.loads(r.read()).get("models", [])}
        except (urllib.error.URLError, OSError, ValueError):
            return False
        return self.model in names or f"{self.model}:latest" in names

    def unload(self) -> None:
        """요약 모델을 메모리(그래픽카드 포함)에서 내린다. 음성 인식에 그래픽카드 메모리를 비워 주기 위함."""
        body = json.dumps({"model": self.model, "keep_alive": 0}).encode()
        req = urllib.request.Request(f"{self.url}/api/generate", data=body, headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=10).read()
        except (urllib.error.URLError, OSError):
            pass

    def _ask(self, prompt: str) -> dict:
        body = json.dumps(
            {
                "model": self.model,
                "prompt": prompt,
                "stream": False,
                "think": False,
                "format": SCHEMA,
                "keep_alive": "30s",  # 조각 사이에는 유지, 끝나면 곧 메모리에서 내림 (8GB RAM)
                "options": {"temperature": 0.2, "num_ctx": 8192},
            }
        ).encode()
        req = urllib.request.Request(f"{self.url}/api/generate", data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                text = json.loads(r.read())["response"]
        except (urllib.error.URLError, OSError) as e:
            raise SummaryUnavailable(str(e)) from e
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
        try:
            return clean(json.loads(text))
        except ValueError:
            return empty_summary()

    def summarize(self, lines: list[str], on_progress=None) -> dict:
        """lines: '[00:12] 화자 A: 발언' 형식의 녹취록 줄."""
        if not self.available():
            raise SummaryUnavailable(f"Ollama가 실행 중이 아니거나 '{self.model}' 모델이 없습니다")
        chunks = chunk_lines(lines, self.chunk_chars)
        if not chunks:
            return empty_summary()
        if len(chunks) == 1:
            return self._ask(ONE_PROMPT.format(rules=RULES, text=chunks[0]))
        parts = []
        for i, c in enumerate(chunks):
            parts.append(self._ask(MAP_PROMPT.format(rules=RULES, text=c)))
            if on_progress:
                on_progress((i + 1) / (len(chunks) + 1))
        merged = json.dumps(parts, ensure_ascii=False)
        return self._ask(REDUCE_PROMPT.format(rules=RULES, text=merged))
