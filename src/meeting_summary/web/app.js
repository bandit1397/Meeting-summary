// AI 회의록 — 화면: 파일 선택 → 분석 중 → 결과(녹취록/요약) → PDF 저장
"use strict";

const $ = (id) => document.getElementById(id);
const VIEWS = ["upload", "processing", "result", "pdf"];
const STEPS = [
  ["converting", "녹음 파일 변환", "음질 정리 · 16kHz 변환"],
  ["transcribing", "음성 → 텍스트", "Whisper large-v3-turbo · 한국어"],
  ["diarizing", "화자 구분", "목소리로 A / B / C 분리"],
  ["summarizing", "간략 요약 작성", "로컬 AI (Ollama)"],
];
// 처리시간 ÷ 녹음길이 추정 (이 PC 실측): 음성 인식 GPU 0.13 / CPU 0.85 + 화자 구분 ~0.45 + 요약 ~0.15
let RTF = 0.75;

let numSpeakers = 0;
api("/api/status").then((st) => {
  const gpu = st.stt_device === "cuda";
  RTF = gpu ? 0.75 : 1.45;
  STEPS[1][2] = `Whisper large-v3-turbo · ${gpu ? "그래픽카드" : "CPU"}`;
}).catch(() => {});
let current = null; // 열려 있는 회의
let pollTimer = null;
let tab = "t";
const edited = new Set(); // 요약을 만든 뒤 발언 화자를 고친 회의 (요약 다시 만들기 안내)

// ---------- 공통 ----------
function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k === "style") e.style.cssText = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v);
  }
  for (const c of children.flat()) if (c != null) e.append(c);
  return e;
}

async function api(path, opts = {}) {
  const r = await fetch(path, opts);
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail || msg; } catch (_) {}
    throw new Error(msg);
  }
  return r.json();
}

function fmtTime(sec) {
  sec = Math.floor(sec);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  const p = (n) => String(n).padStart(2, "0");
  return h ? `${h}:${p(m)}:${p(s)}` : `${p(m)}:${p(s)}`;
}
function fmtDuration(sec) {
  sec = Math.round(sec || 0);
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  if (h) return `${h}시간 ${m}분`;
  return m ? `${m}분 ${s}초` : `${s}초`;
}
function fmtDate(iso) {
  const d = new Date(iso);
  return `${d.getFullYear()}.${String(d.getMonth() + 1).padStart(2, "0")}.${String(d.getDate()).padStart(2, "0")}`;
}
function tint(hex) { // 화자 색의 옅은 배경
  const n = parseInt(hex.slice(1), 16);
  const mix = (c) => Math.round(c + (255 - c) * 0.86);
  return `rgb(${mix(n >> 16)}, ${mix((n >> 8) & 255)}, ${mix(n & 255)})`;
}

function show(view, title) {
  for (const v of VIEWS) $(`view-${v}`).hidden = v !== view;
  $("header-title").textContent = title;
  $("back").hidden = view === "upload";
}

// ---------- 라우팅: #/  #/m/3  #/m/3/pdf ----------
async function route() {
  clearTimeout(pollTimer);
  const m = location.hash.match(/^#\/m\/(\d+)(\/pdf)?$/);
  if (!m) return showUpload();
  try {
    current = await api(`/api/meetings/${m[1]}`);
  } catch (e) {
    location.hash = "#/";
    return;
  }
  if (current.status !== "done") return showProcessing();
  if (m[2]) return showPdf();
  showResult();
}
window.addEventListener("hashchange", route);
$("back").addEventListener("click", () => {
  const m = location.hash.match(/^#\/m\/(\d+)\/pdf$/);
  location.hash = m ? `#/m/${m[1]}` : "#/";
});

// ---------- 1. 파일 선택 ----------
async function showUpload() {
  show("upload", "AI 회의록");
  const list = $("recent-list");
  list.replaceChildren();
  let items = [];
  try { items = await api("/api/meetings"); } catch (_) {}
  if (!items.length) list.append(el("div", { class: "muted small" }, "아직 만든 회의록이 없습니다"));
  for (const it of items) {
    const state = it.status === "done" ? `화자 ${it.speakers}` : it.status === "error" ? "오류" : "처리 중";
    list.append(el("button", { class: "recent-item", onclick: () => (location.hash = `#/m/${it.id}`) },
      el("span", { class: "t" }, it.title),
      el("span", { class: "m" }, `${fmtDate(it.created_at).slice(5)} · ${state}`)));
  }
}

$("file").addEventListener("change", () => {
  const f = $("file").files[0];
  $("picked").hidden = !f;
  $("start").disabled = !f;
  if (!f) return;
  $("picked-name").textContent = f.name;
  $("picked-meta").textContent = `${(f.size / 1048576).toFixed(1)}MB`;
  const a = new Audio(URL.createObjectURL(f)); // 길이 표시 (브라우저가 읽을 수 있을 때만)
  a.addEventListener("loadedmetadata", () => {
    if (isFinite(a.duration)) $("picked-meta").textContent = `${fmtDuration(a.duration)} · ${(f.size / 1048576).toFixed(1)}MB`;
  });
});

$("counts").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  numSpeakers = Number(b.dataset.n);
  for (const x of $("counts").children) x.classList.toggle("on", x === b);
});

$("start").addEventListener("click", () => {
  const f = $("file").files[0];
  if (!f) return;
  const fd = new FormData();
  fd.append("file", f);
  fd.append("title", $("title").value);
  fd.append("num_speakers", numSpeakers);
  const xhr = new XMLHttpRequest(); // 업로드 진행률 표시용
  xhr.open("POST", "/api/meetings");
  $("start").disabled = true;
  $("upload-progress").hidden = false;
  xhr.upload.onprogress = (e) => {
    if (e.lengthComputable) $("upload-progress").textContent = `PC로 보내는 중… ${Math.round((e.loaded / e.total) * 100)}%`;
  };
  xhr.onload = () => {
    $("upload-progress").hidden = true;
    $("start").disabled = false;
    if (xhr.status === 200) {
      $("file").value = ""; $("title").value = "";
      $("picked").hidden = true; $("start").disabled = true;
      location.hash = `#/m/${JSON.parse(xhr.responseText).id}`;
    } else {
      let msg = "업로드 실패";
      try { msg = JSON.parse(xhr.responseText).detail || msg; } catch (_) {}
      alert(msg);
    }
  };
  xhr.onerror = () => {
    $("upload-progress").textContent = "PC에 연결할 수 없습니다. PC에서 프로그램이 켜져 있는지 확인하세요.";
    $("start").disabled = false;
  };
  xhr.send(fd);
});

// ---------- 2. 분석 중 ----------
function showProcessing() {
  show("processing", "분석 중");
  const m = current;
  const idx = Math.max(0, STEPS.findIndex((s) => s[0] === m.status));
  $("bar").style.width = `${Math.max(3, Math.round(m.progress * 100))}%`;
  if (m.duration_s) {
    const left = Math.max(1, Math.ceil((m.duration_s * RTF * (1 - m.progress)) / 60));
    $("eta").textContent = `녹음 ${fmtDuration(m.duration_s)} · 남은 시간 약 ${left}분 (이 PC 기준 추정)`;
  } else {
    $("eta").textContent = m.status === "queued" ? "앞선 작업이 끝나면 시작합니다" : "녹음 길이를 확인하는 중…";
  }
  $("steps").replaceChildren(...STEPS.map(([key, label, sub], i) => {
    const done = m.status !== "queued" && i < idx;
    const doing = m.status !== "queued" && i === idx && m.status !== "error";
    return el("li", { class: "step" },
      el("div", { class: `dot ${done ? "done" : doing ? "doing" : ""}` }, done ? "✓" : String(i + 1)),
      el("div", { class: "step-text" }, el("span", { class: "step-label" }, label), el("span", { class: "muted small" }, sub)),
      el("span", { class: "muted small" }, done ? "완료" : doing ? "진행 중" : "대기"));
  }));
  const err = $("proc-error");
  err.hidden = m.status !== "error";
  if (m.status === "error") {
    err.replaceChildren(`처리하지 못했습니다: ${m.error || "알 수 없는 오류"}`, el("br"),
      el("button", { class: "text-btn danger", onclick: deleteCurrent }, "이 항목 삭제"));
    return;
  }
  pollTimer = setTimeout(async () => {
    try { current = await api(`/api/meetings/${m.id}`); } catch (_) {}
    current.status === "done" ? route() : showProcessing();
  }, 2000);
}

// ---------- 3. 결과 ----------
function showResult() {
  show("result", "회의록");
  const m = current;
  $("r-title").textContent = m.title;
  const used = m.speakers.filter((x) => x.count > 0).length;
  $("r-meta").textContent = `${fmtDate(m.created_at)} · ${fmtDuration(m.duration_s)} · 화자 ${used}명`;
  renderSpeakers();
  renderLines();
  renderSummary();
  setTab(tab);
}

function setTab(t) {
  tab = t;
  $("tab-t").setAttribute("aria-selected", t === "t");
  $("tab-s").setAttribute("aria-selected", t === "s");
  $("pane-t").hidden = t !== "t";
  $("pane-s").hidden = t !== "s";
}
$("tab-t").addEventListener("click", () => setTab("t"));
$("tab-s").addEventListener("click", () => setTab("s"));

function nameOf(idx) {
  const s = current.speakers.find((x) => x.idx === idx);
  return s ? s.name : `화자 ${idx + 1}`;
}
function colorOf(idx) {
  const s = current.speakers.find((x) => x.idx === idx);
  return s ? s.color : "#4A5160";
}
function chip(idx) {
  const s = current.speakers.find((x) => x.idx === idx);
  const letter = s ? s.label.replace("화자 ", "") : "?";
  return el("span", { class: "chip", style: `color:${colorOf(idx)};background:${tint(colorOf(idx))}` }, letter);
}

function renderSpeakers() {
  $("rename-card").hidden = !current.speakers.length;
  $("speakers").replaceChildren(...current.speakers.map((s) => {
    const input = el("input", { type: "text", value: s.name, "aria-label": `${s.label} 이름`, maxlength: "30" });
    input.addEventListener("change", () => saveName(s.idx, input));
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") input.blur(); });
    return el("label", { class: "spk-row" }, chip(s.idx), input);
  }));
}

async function saveName(idx, input) {
  const name = input.value.trim();
  if (!name) { input.value = nameOf(idx); return; }
  try {
    await api(`/api/meetings/${current.id}/speakers`, {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ names: { [idx]: name } }),
    });
    current = await api(`/api/meetings/${current.id}`);
    renderLines(); renderSummary();
  } catch (e) { alert(`이름을 바꾸지 못했습니다: ${e.message}`); }
}

function renderLines() {
  const lines = current.utterances;
  if (!lines.length) {
    $("lines").replaceChildren(el("div", { class: "card muted" }, "인식된 말소리가 없습니다."));
    return;
  }
  $("lines").replaceChildren(
    el("div", { class: "muted small hint" }, "화자가 틀렸으면 동그라미(A·B·C)나 이름을 눌러 바꾸세요."),
    ...lines.map((u) => {
      const open = () => togglePicker(u, line);
      const line = el("div", { class: "line" },
        el("button", { class: "chip-btn", "aria-label": `${nameOf(u.speaker)} 발언의 화자 바꾸기`, onclick: open }, chip(u.speaker)),
        el("div", { class: "line-main" },
          el("div", { class: "line-head" },
            el("button", { class: "line-name", style: `color:${colorOf(u.speaker)}`, onclick: open }, `${nameOf(u.speaker)} ▾`),
            el("span", { class: "muted small" }, fmtTime(u.start_s))),
          el("div", { class: "bubble" }, u.text)));
      return line;
    }));
}

// 발언 하나의 화자 바꾸기: 말풍선 아래에 화자 목록을 펼친다
function togglePicker(u, line) {
  const had = line.querySelector(".picker");
  document.querySelectorAll(".picker").forEach((x) => x.remove());
  if (had) return;
  const next = current.speakers.length;
  const opt = (idx, label, extra) => el("button", {
    class: `pick${idx === u.speaker ? " on" : ""}`, onclick: () => moveLine(u, idx) }, extra, label);
  const picker = el("div", { class: "picker", role: "group", "aria-label": "이 발언을 말한 사람" },
    ...current.speakers.map((s) => opt(s.idx, s.name, chip(s.idx))),
    next < 26 ? opt(next, "새 화자", el("span", { class: "chip new" }, "+")) : null);
  line.querySelector(".line-main").append(picker);
}

async function moveLine(u, idx) {
  if (idx === u.speaker) { document.querySelectorAll(".picker").forEach((x) => x.remove()); return; }
  try {
    await api(`/api/meetings/${current.id}/utterances/${u.id}`, {
      method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ speaker: idx }),
    });
    current = await api(`/api/meetings/${current.id}`);
    if (current.summary) edited.add(current.id);
    showResult();
  } catch (e) { alert(`화자를 바꾸지 못했습니다: ${e.message}`); }
}

function sumCard(title, items) {
  return el("section", { class: "card sum-card" }, el("div", { class: "sum-title" }, title), ...items);
}

function renderSummary() {
  const pane = $("pane-s");
  const s = current.summary;
  const redo = el("button", { class: "secondary", onclick: resummarize }, s ? "요약 다시 만들기" : "요약 만들기");
  if (!s) {
    const why = current.summary_error
      ? "로컬 AI(Ollama)가 꺼져 있거나 요약 모델이 없어 요약을 건너뛰었습니다. Ollama를 켠 뒤 아래 버튼을 누르세요."
      : "요약이 아직 없습니다.";
    pane.replaceChildren(el("div", { class: "card" }, el("div", { class: "muted" }, why), redo));
    return;
  }
  const item = (t) => el("div", { class: "sum-item" }, `· ${t}`);
  const none = (t) => el("div", { class: "sum-item muted" }, t);
  const stale = edited.has(current.id)
    ? el("div", { class: "card notice" }, "발언의 화자를 고쳤습니다. 아래 '요약 다시 만들기'를 누르면 고친 내용으로 요약합니다.")
    : null;
  pane.replaceChildren(
    ...(stale ? [stale] : []),
    sumCard("3줄 요약", s.summary.length ? s.summary.map(item) : [none("요약할 내용이 없습니다")]),
    sumCard("결정 사항", s.decisions.length ? s.decisions.map(item) : [none("확정된 결정 사항이 없습니다")]),
    sumCard("할 일", s.todos.length
      ? s.todos.map((t) => el("div", { class: "todo" },
          el("span", { class: "task" }, t.task), el("span", { class: "who" }, t.owner || "-"), el("span", { class: "muted" }, t.due || "-")))
      : [none("정해진 할 일이 없습니다")]),
    el("div", { class: "muted small center" }, "요약은 로컬 AI가 녹취록을 읽고 자동 작성합니다. 꼭 확인하세요."),
    redo);
}

async function resummarize() {
  try {
    await api(`/api/meetings/${current.id}/summarize`, { method: "POST" });
    edited.delete(current.id);
    tab = "s";
    route();
  } catch (e) { alert(e.message); }
}

async function deleteCurrent() {
  if (!confirm(`'${current.title}' 회의록과 녹음 파일을 삭제할까요?`)) return;
  try {
    await api(`/api/meetings/${current.id}`, { method: "DELETE" });
    location.hash = "#/";
  } catch (e) { alert(e.message); }
}
$("delete").addEventListener("click", deleteCurrent);
$("to-pdf").addEventListener("click", () => (location.hash = `#/m/${current.id}/pdf`));

// ---------- 4. PDF 저장 ----------
function showPdf() {
  show("pdf", "PDF 저장");
  const m = current;
  $("p-sub").textContent = `${m.title} · ${fmtDate(m.created_at)}`;
  updatePdf();
}

function updatePdf() {
  const m = current;
  const o = { summary: $("o-summary").checked, decisions: $("o-decisions").checked, transcript: $("o-transcript").checked };
  const parts = [];
  let n = 0;
  const bars = (...w) => w.map((x) => el("div", { class: "p-l", style: `width:${x}%` }));
  if (o.summary) parts.push(el("div", { class: "p-h" }, `${++n}. 간략 요약`), ...bars(100, 80));
  if (o.decisions) parts.push(el("div", { class: "p-h" }, `${++n}. 결정 사항 · ${++n}. 할 일`), ...bars(90, 70));
  if (o.transcript) {
    parts.push(el("div", { class: "p-h" }, `${++n}. 전체 녹취록 (화자별)`));
    for (const u of m.utterances.slice(0, 5)) {
      parts.push(el("div", { class: "p-row" },
        el("span", { class: "p-name", style: `color:${colorOf(u.speaker)}` }, nameOf(u.speaker)),
        el("div", { class: "p-l", style: "flex:1" })));
    }
  }
  $("p-sections").replaceChildren(...parts);
  const q = new URLSearchParams({ summary: o.summary, decisions: o.decisions, transcript: o.transcript });
  $("download").href = `/api/meetings/${m.id}/pdf?${q}`;
  const safe = m.title.replace(/[\\/:*?"<>|\s]+/g, "_");
  $("p-filename").textContent = `파일명: 회의록_${safe}_${m.created_at.slice(0, 10).replaceAll("-", "")}.pdf`;
  const none = !o.summary && !o.decisions && !o.transcript;
  $("download").setAttribute("aria-disabled", none);
  $("download").style.opacity = none ? 0.5 : 1;
  $("download").style.pointerEvents = none ? "none" : "";
}
for (const id of ["o-summary", "o-decisions", "o-transcript"]) $(id).addEventListener("change", updatePdf);

route();
