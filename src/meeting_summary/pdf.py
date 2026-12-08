"""회의록 PDF (A4, 한글 글꼴)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from fpdf import FPDF
from fpdf.fonts import FontFace

from .align import default_name, fmt_duration, fmt_time

# 화자 색 (화면과 같음, 흰 바탕에서 글자 대비 4.5:1 이상)
SPEAKER_COLORS = ["#2B50D6", "#B4400B", "#0E6B63", "#7A3FB8", "#A3245A", "#4D5B10"]
INK = (22, 24, 29)
MUTED = (74, 81, 96)
LINE = (201, 205, 213)
HEAD_BG = (243, 244, 247)
F = "malgun"


def hex_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return tuple(int(h[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def speaker_color(idx: int) -> str:
    return SPEAKER_COLORS[idx % len(SPEAKER_COLORS)]


class _Doc(FPDF):
    def footer(self) -> None:
        self.set_y(-14)
        self.set_draw_color(*LINE)
        self.line(self.l_margin, self.get_y(), self.w - self.r_margin, self.get_y())
        self.set_font(F, size=8)
        self.set_text_color(*MUTED)
        self.cell(0, 8, "AI 자동 작성 회의록 · 내용 확인 필요", align="L")
        self.set_x(self.l_margin)
        self.cell(0, 8, f"{self.page_no()} / {{nb}}", align="R")


def build_pdf(
    meeting: dict,
    utterances: list[dict],
    names: dict[int, str],
    summary: dict | None,
    font_regular: Path,
    font_bold: Path,
    include_summary: bool = True,
    include_decisions: bool = True,
    include_transcript: bool = True,
) -> bytes:
    pdf = _Doc(format="A4")
    pdf.set_margins(18, 18, 18)
    pdf.set_auto_page_break(True, margin=20)
    pdf.add_font(F, "", str(font_regular))
    pdf.add_font(F, "B", str(font_bold))
    pdf.alias_nb_pages()
    pdf.add_page()
    pdf.set_text_color(*INK)
    width = pdf.w - pdf.l_margin - pdf.r_margin

    # 제목
    pdf.set_font(F, "B", 20)
    pdf.cell(0, 11, "회 의 록", align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font(F, size=10)
    pdf.set_text_color(*MUTED)
    pdf.cell(0, 6, meeting["title"], align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.set_text_color(*INK)
    pdf.ln(5)

    # 회의 정보
    created = datetime.fromisoformat(meeting["created_at"])
    weekday = "월화수목금토일"[created.weekday()]
    count = max(len(names), 1)
    people = ", ".join(
        n if n == default_name(i) else f"{n} ({default_name(i)})" for i, n in sorted(names.items())
    )
    head = FontFace(emphasis=None, fill_color=HEAD_BG, color=INK)
    pdf.set_font(F, size=9)
    pdf.set_draw_color(*LINE)
    with pdf.table(
        col_widths=(22, 63, 22, 63), first_row_as_headings=False, line_height=6.5, text_align="LEFT",
        borders_layout="ALL", padding=(1.5, 2),
    ) as t:
        r = t.row()
        r.cell("일시", style=head)
        r.cell(f"{created:%Y년 %m월 %d일} ({weekday}) {created:%H:%M}")
        r.cell("녹음 길이", style=head)
        r.cell(fmt_duration(meeting.get("duration_s") or 0))
        r = t.row()
        r.cell("참석자", style=head)
        r.cell(f"{people} — {count}명" if names else "-", colspan=3)
    pdf.ln(6)

    n = 0

    def heading(text: str) -> None:
        nonlocal n
        n += 1
        if pdf.get_y() > pdf.page_break_trigger - 25:
            pdf.add_page()
        pdf.set_font(F, "B", 11.5)
        pdf.set_text_color(*INK)
        pdf.cell(0, 7, f"{n}. {text}", new_x="LMARGIN", new_y="NEXT")
        pdf.set_draw_color(*INK)
        pdf.set_line_width(0.4)
        pdf.line(pdf.l_margin, pdf.get_y(), pdf.w - pdf.r_margin, pdf.get_y())
        pdf.set_line_width(0.2)
        pdf.ln(2.5)

    def bullets(items: list[str], empty: str) -> None:
        pdf.set_font(F, size=9.5)
        if not items:
            pdf.set_text_color(*MUTED)
            pdf.multi_cell(0, 5.8, empty, new_x="LMARGIN", new_y="NEXT")
            pdf.set_text_color(*INK)
        for it in items:
            pdf.multi_cell(0, 5.8, f"· {it}", new_x="LMARGIN", new_y="NEXT")
        pdf.ln(5)

    s = summary or {}
    if include_summary:
        heading("간략 요약")
        bullets(s.get("summary", []), "요약이 없습니다 (로컬 AI 요약이 실행되지 않음).")

    if include_decisions:
        heading("결정 사항")
        bullets(s.get("decisions", []), "확정된 결정 사항이 없습니다.")
        heading("할 일")
        todos = s.get("todos", [])
        if not todos:
            bullets([], "정해진 할 일이 없습니다.")
        else:
            pdf.set_font(F, size=9.5)
            pdf.set_draw_color(*LINE)
            th = FontFace(emphasis=None, fill_color=HEAD_BG, color=MUTED)
            with pdf.table(
                col_widths=(110, 32, 32), line_height=6, text_align="LEFT", headings_style=th,
                borders_layout="HORIZONTAL_LINES", padding=(1, 2),
            ) as t:
                r = t.row()
                for h in ("내용", "담당", "기한"):
                    r.cell(h)
                for td in todos:
                    r = t.row()
                    r.cell(td.get("task", ""))
                    r.cell(td.get("owner", "") or "-")
                    r.cell(td.get("due", "") or "-")
            pdf.ln(6)

    if include_transcript:
        heading("전체 녹취록 (화자별)")
        tw, nw = 15, 28
        xw = width - tw - nw
        lh = 5.6
        for u in utterances:
            name = names.get(u["speaker"], default_name(u["speaker"]))
            pdf.set_font(F, size=9.5)
            text_lines = pdf.multi_cell(xw, lh, u["text"], dry_run=True, output="LINES")
            pdf.set_font(F, "B", 9.5)
            name_lines = pdf.multi_cell(nw - 2, lh, name, dry_run=True, output="LINES")
            h = max(len(text_lines), len(name_lines)) * lh + 2.4
            if pdf.get_y() + h > pdf.page_break_trigger:
                pdf.add_page()
            y = pdf.get_y()
            x = pdf.l_margin
            pdf.set_xy(x, y + 1.2)
            pdf.set_font(F, size=9)
            pdf.set_text_color(*MUTED)
            pdf.cell(tw, lh, fmt_time(u["start_s"]))
            pdf.set_xy(x + tw, y + 1.2)
            pdf.set_font(F, "B", 9.5)
            pdf.set_text_color(*hex_rgb(speaker_color(u["speaker"])))
            pdf.multi_cell(nw - 2, lh, name)
            pdf.set_xy(x + tw + nw, y + 1.2)
            pdf.set_font(F, size=9.5)
            pdf.set_text_color(*INK)
            pdf.multi_cell(xw, lh, u["text"], align="L")
            pdf.set_xy(x, y + h)
        if not utterances:
            bullets([], "녹취록이 없습니다.")

    return bytes(pdf.output())
