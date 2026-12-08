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
    if (msg === "Not Found" && r.status === 404) // 화면만 새 버전이고 PC 프로그램은 예전 버전일 때
      msg = "PC의 프로그램이 예전 버전입니다. 검은 창(run.bat)을 닫고 다시 실행한 뒤 새로고침하세요.";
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
    el("div", { class: "muted small hint" }, "화자·내용이 틀렸거나 빠진 말이 있으면 동그라미(A·B·C)나 이름을 누르세요."),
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

// 말풍선을 누르면 아래에 고치기 메뉴(화자 바꾸기 · 나누기 · 합치기)를 펼친다
function closeTools() { document.querySelectorAll(".picker").forEach((x) => x.remove()); }

function togglePicker(u, line) {
  const had = line.querySelector(".picker");
  closeTools();
  if (had) return;
  const next = current.speakers.length;
  const opt = (idx, label, extra) => el("button", {
    class: `pick${idx === u.speaker ? " on" : ""}`, onclick: () => moveLine(u, idx) }, extra, label);
  const i = current.utterances.indexOf(u);
  const prev = current.utterances[i - 1];
  const picker = el("div", { class: "picker" },
    el("div", { class: "muted small" }, "이 말을 한 사람"),
    el("div", { class: "picks", role: "group", "aria-label": "이 발언을 말한 사람" },
      ...current.speakers.map((s) => opt(s.idx, s.name, chip(s.idx))),
      next < 26 ? opt(next, "새 화자", el("span", { class: "chip new" }, "+")) : null),
    el("div", { class: "tools" },
      el("button", { class: "secondary", onclick: () => startEdit(u, picker) }, "✏ 내용 고치기"),
      el("button", { class: "secondary", onclick: () => startInsert(u, picker) }, "＋ 아래에 말 추가"),
      u.text.includes(" ") ? el("button", { class: "secondary", onclick: () => startSplit(u, line, picker) }, "✂ 말풍선 나누기") : null,
      prev && prev.speaker === u.speaker
        ? el("button", { class: "secondary", onclick: () => mergeLine(u) }, "위 말풍선과 합치기") : null,
      el("button", { class: "secondary danger", onclick: () => deleteLine(u) }, "🗑 말풍선 삭제")));
  line.querySelector(".line-main").append(picker);
}

// 내용 고치기
function startEdit(u, picker) {
  const box = el("textarea", { class: "edit-box", rows: "4", "aria-label": "발언 내용" });
  box.value = u.text;
  const save = async () => {
    const text = box.value.trim();
    if (!text) return alert("내용을 비울 수는 없습니다.");
    if (text === u.text) return closeTools();
    try { await edit(`/utterances/${u.id}/text`, { text }); } catch (e) { alert(`고치지 못했습니다: ${e.message}`); }
  };
  picker.replaceChildren(
    el("div", { class: "muted small" }, "내용을 고친 뒤 저장을 누르세요"), box,
    el("div", { class: "tools" },
      el("button", { class: "primary small-btn", onclick: save }, "저장"),
      el("button", { class: "secondary", onclick: closeTools }, "취소")));
  box.focus();
}

// 아래에 말 추가: 이 말풍선과 다음 말풍선 사이에 새 발언을 끼워 넣는다
function startInsert(u, picker) {
  let who = null;
  const next = current.speakers.length;
  const box = el("textarea", { class: "edit-box", rows: "3", "aria-label": "추가할 말", placeholder: "추가할 말을 쓰세요" });
  const picks = el("div", { class: "picks", role: "group", "aria-label": "말한 사람" });
  const add = el("button", { class: "primary small-btn", disabled: "", onclick: save }, "추가");
  const ready = () => (who != null && box.value.trim() ? add.removeAttribute("disabled") : add.setAttribute("disabled", ""));
  const draw = () => picks.replaceChildren(
    ...current.speakers.map((s) => el("button", { class: `pick${who === s.idx ? " on" : ""}`,
      onclick: () => { who = s.idx; draw(); ready(); } }, chip(s.idx), s.name)),
    next < 26 ? el("button", { class: `pick${who === next ? " on" : ""}`, onclick: () => { who = next; draw(); ready(); } },
      el("span", { class: "chip new" }, "+"), "새 화자") : null);
  async function save() {
    try { await edit(`/utterances/${u.id}/insert`, { speaker: who, text: box.value.trim() }, "POST"); }
    catch (e) { alert(`추가하지 못했습니다: ${e.message}`); }
  }
  box.addEventListener("input", ready);
  draw();
  picker.replaceChildren(
    el("div", { class: "muted small" }, "이 말풍선 바로 아래에 넣을 말과 말한 사람을 고르세요"), picks, box,
    el("div", { class: "tools" }, add, el("button", { class: "secondary", onclick: closeTools }, "취소")));
}

// 나누기: 새 말풍선이 시작될 단어를 누른 뒤 확인
function startSplit(u, line, picker) {
  const parts = u.text.split(" ");
  let cut = null; // 새 말풍선이 시작될 단어 번호
  const preview = el("div", { class: "split-words" });
  const ok = el("button", { class: "primary small-btn", disabled: "", onclick: () => doSplit(u, cut) }, "여기서 나누기");
  const draw = () => {
    preview.replaceChildren(...parts.map((w, k) => {
      const b = el("button", { class: `word${cut != null && k >= cut ? " second" : ""}${k === cut ? " cut" : ""}`,
        onclick: () => { cut = k; ok.removeAttribute("disabled"); draw(); } }, w);
      if (k === 0) b.disabled = true; // 첫 단어 앞에서는 나눌 수 없음
      return b;
    }));
  };
  draw();
  picker.replaceChildren(
    el("div", { class: "muted small" }, "새 말풍선이 시작될 단어를 누르세요"),
    preview,
    el("div", { class: "tools" }, ok, el("button", { class: "secondary", onclick: closeTools }, "취소")));
}

async function edit(path, body, method = "PUT") {
  await api(`/api/meetings/${current.id}${path}`, {
    method, headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  current = await api(`/api/meetings/${current.id}`);
  if (current.summary) edited.add(current.id);
  showResult();
}

async function doSplit(u, cut) {
  const at = u.text.split(" ").slice(0, cut).join(" ").length + 1; // 나눌 띄어쓰기 바로 뒤 글자 위치
  try { await edit(`/utterances/${u.id}/split`, { at }, "POST"); } catch (e) { alert(`나누지 못했습니다: ${e.message}`); }
}

async function deleteLine(u) {
  const preview = u.text.length > 40 ? `${u.text.slice(0, 40)}…` : u.text;
  if (!confirm(`이 말풍선을 삭제할까요? 되돌릴 수 없습니다.

${nameOf(u.speaker)}: ${preview}`)) return;
  try { await edit(`/utterances/${u.id}`, undefined, "DELETE"); } catch (e) { alert(`삭제하지 못했습니다: ${e.message}`); }
}

async function mergeLine(u) {
  try { await edit(`/utterances/${u.id}/merge`, undefined, "POST"); } catch (e) { alert(`합치지 못했습니다: ${e.message}`); }
}

async function moveLine(u, idx) {
  if (idx === u.speaker) return closeTools();
  try { await edit(`/utterances/${u.id}`, { speaker: idx }); } catch (e) { alert(`화자를 바꾸지 못했습니다: ${e.message}`); }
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
    ? el("div", { class: "card notice" }, "녹취록을 고쳤습니다. 아래 '요약 다시 만들기'를 누르면 고친 내용으로 요약합니다.")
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
