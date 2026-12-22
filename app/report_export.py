"""Export a feasibility report to PDF (reportlab) and Word (python-docx).

Both exports draw the same content: a cover page, the numbered sections, the charts (drawn here
with matplotlib from the numbers stored in the report version, never re-estimated), the tables, the
gaps and the grouped references.
"""

from __future__ import annotations

import io
import re
from datetime import datetime

from app.reports import FORMAT, fmt_cell, references, verification

NAVY = "#14213d"
ACCENT = "#2f5aa8"
SERIES = ["#2f5aa8", "#d1495b", "#2a9d8f", "#e9a03b", "#6a4c93", "#5c677d"]
MARKER = re.compile(r"\[((?:[SFCAE]\d+)(?:\s*,\s*[SFCAE]\d+)*)\]")


# --------------------------------------------------------------------------- charts


def chart_png(spec: dict, width_in: float = 6.4, height_in: float = 3.0) -> bytes:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter

    labels = spec["labels"]
    series = spec["series"]
    fig, ax = plt.subplots(figsize=(width_in, height_in), dpi=200)
    if spec.get("chart_type") == "bar":
        n = max(len(series), 1)
        width = 0.8 / n
        for k, s in enumerate(series):
            xs = [i - 0.4 + width * (k + 0.5) for i in range(len(labels))]
            ys = [v if isinstance(v, (int, float)) else 0 for v in s["values"]]
            bars = ax.bar(xs, ys, width=width * 0.92, color=SERIES[k % len(SERIES)], label=s["name"])
            for bar, v in zip(bars, s["values"]):
                if not isinstance(v, (int, float)):
                    bar.set_alpha(0)  # missing value: no bar, never a zero bar
        ax.set_xticks(range(len(labels)), labels)
    else:
        for k, s in enumerate(series):
            ys = [v if isinstance(v, (int, float)) else float("nan") for v in s["values"]]
            ax.plot(labels, ys, marker="o", linewidth=2, markersize=4, color=SERIES[k % len(SERIES)], label=s["name"])
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _p: f"{v:,.0f}" if abs(v) >= 100 else f"{v:,.2f}"))
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.grid(axis="y", color="#e3e6ec", linewidth=0.8)
    ax.set_axisbelow(True)
    ax.tick_params(labelsize=8, colors="#33384a")
    if len(series) > 1:
        ax.legend(fontsize=8, frameon=False, loc="upper left", bbox_to_anchor=(1.0, 1.0))
    fig.tight_layout()
    buffer = io.BytesIO()
    fig.savefig(buffer, format="png")
    plt.close(fig)
    return buffer.getvalue()


# --------------------------------------------------------------------------- shared helpers


def _blocks(body: str):
    """Markdown subset used by the sections: '### ' subheadings, '- ' bullets, paragraphs."""
    para: list[str] = []
    for line in body.splitlines() + [""]:
        stripped = line.strip()
        bullet = re.match(r"^([-*•]|\d+[.)])\s+(.*)", stripped)
        if not stripped or stripped.startswith("#") or bullet:
            if para:
                yield "p", " ".join(para)
                para = []
            if stripped.startswith("#"):
                yield "h", stripped.lstrip("#").strip()
            elif bullet:
                yield "li", bullet.group(2)
        else:
            para.append(stripped)


def _meta(report: dict) -> dict:
    v = verification(report["content"])
    when = report.get("updated_at")
    when = when.strftime("%d %B %Y") if isinstance(when, datetime) else datetime.now().strftime("%d %B %Y")
    return {"date": when, "version": report["version"], "verified": v["verified"], "citations": v["citations"]}


def _check(report: dict) -> None:
    if report["content"].get("format") != FORMAT:
        raise ValueError("This report was made by an earlier version of the app; generate a new report to export it.")


def _safe(text: str) -> str:
    """Characters the PDF base fonts lack."""
    return (str(text).replace("→", " to ").replace("≥", ">=").replace("≤", "<=").replace("−", "-")
            .replace("\u202f", " ").replace("\u00a0", " "))


# --------------------------------------------------------------------------- PDF


def to_pdf(report: dict) -> bytes:
    _check(report)
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (Image, KeepTogether, ListFlowable, ListItem, PageBreak, Paragraph,
                                    SimpleDocTemplate, Spacer, Table, TableStyle)

    content, meta = report["content"], _meta(report)
    base = getSampleStyleSheet()
    body = ParagraphStyle("body", parent=base["BodyText"], fontName="Helvetica", fontSize=10, leading=14.5, spaceAfter=6, alignment=TA_LEFT)
    small = ParagraphStyle("small", parent=body, fontSize=8, leading=11, textColor=colors.HexColor("#5c677d"))
    cell = ParagraphStyle("cell", parent=body, fontSize=8.5, leading=11, spaceAfter=0)
    head_cell = ParagraphStyle("hcell", parent=cell, fontName="Helvetica-Bold", textColor=colors.white)
    h1 = ParagraphStyle("h1", parent=body, fontName="Helvetica-Bold", fontSize=16, leading=20, textColor=colors.HexColor(NAVY),
                        spaceBefore=4, spaceAfter=8)
    h3 = ParagraphStyle("h3", parent=body, fontName="Helvetica-Bold", fontSize=11, leading=15, textColor=colors.HexColor(NAVY), spaceBefore=6)
    caption = ParagraphStyle("cap", parent=small, spaceBefore=2, spaceAfter=10)

    def rich(text: str) -> str:
        text = _safe(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
        return MARKER.sub(lambda m: f'<font size="7.5" color="{ACCENT}">[{m.group(1)}]</font>', text)

    def table(columns, rows, widths=None):
        data = [[Paragraph(rich(c), head_cell) for c in columns]] + [[Paragraph(rich(fmt_cell(c)), cell) for c in r] for r in rows]
        t = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(NAVY)),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f4f6f9")]),
            ("LINEBELOW", (0, 0), (-1, -1), 0.4, colors.HexColor("#d9dee7")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
        return t

    figure = tab = 0
    story = [Spacer(1, 50 * mm),
             Paragraph("FEASIBILITY ASSESSMENT", ParagraphStyle("k", parent=small, fontName="Helvetica-Bold", textColor=colors.HexColor(ACCENT), fontSize=9)),
             Spacer(1, 4 * mm),
             Paragraph(rich(content["title"]), ParagraphStyle("t", parent=h1, fontSize=26, leading=32)),
             Spacer(1, 8 * mm),
             Paragraph(f"Version {meta['version']} · {meta['date']}", body),
             Paragraph(f"Generated from the workspace documents, the finance engine's calculations"
                       f"{', the document analysis' if any(r['group'] == 'Document analysis' for r in report['references']) else ''}"
                       f"{' and external research' if any(r['group'] == 'External sources' for r in report['references']) else ''}. "
                       f"{meta['verified']} of {meta['citations']} quoted citations were matched word-for-word to their sources.", small),
             Spacer(1, 14 * mm),
             Paragraph("Contents", h3)]
    story += [Paragraph(f"{n}. {rich(s['title'])}", body) for n, s in enumerate(content["sections"], 1)]
    story += [Paragraph(f"{len(content['sections']) + 1}. References", body), PageBreak()]

    for n, s in enumerate(content["sections"], 1):
        story.append(Paragraph(f"{n}. {rich(s['title'])}", h1))
        items: list = []
        for kind, text in list(_blocks(s["body"])) + [("end", "")]:
            if kind != "li" and items:
                story.append(ListFlowable([ListItem(Paragraph(rich(t), body), leftIndent=10) for t in items], bulletType="bullet", start="•", leftIndent=12))
                items = []
            if kind == "p":
                story.append(Paragraph(rich(text), body))
            elif kind == "h":
                story.append(Paragraph(rich(text), h3))
            elif kind == "li":
                items.append(text)
        for t in s.get("tables", []):
            tab += 1
            story.append(KeepTogether([Paragraph(f"Table {tab}. {rich(t['title'])}", h3), table(t["columns"], t["rows"])]))
            story.append(Spacer(1, 6))
        for v in s.get("visuals", []):
            cite = f" [{v['source_id']}]" if v.get("source_id") else ""
            if v["kind"] == "chart":
                figure += 1
                img = Image(io.BytesIO(chart_png(v)), width=170 * mm, height=80 * mm)
                story.append(KeepTogether([Paragraph(f"Figure {figure}. {rich(v['title'])}", h3), img,
                                           Paragraph(rich(f"Source: {v['filename']}{cite}. {v.get('note', '')}"), caption)]))
            else:
                tab += 1
                story.append(KeepTogether([Paragraph(f"Table {tab}. {rich(v['title'])}", h3), table(v["columns"], v["rows"]),
                                           Paragraph(rich(f"Source: {v['filename']}{cite}. {v.get('note', '')}"), caption)]))
        if s.get("gaps"):
            story.append(Paragraph("Information not available in the sources", h3))
            story.append(ListFlowable([ListItem(Paragraph(rich(g), body), leftIndent=10) for g in s["gaps"]], bulletType="bullet", start="•", leftIndent=12))
        story.append(Spacer(1, 8))

    story.append(PageBreak())
    story.append(Paragraph(f"{len(content['sections']) + 1}. References", h1))
    group = None
    for r in report["references"]:
        if r["group"] != group:
            group = r["group"]
            story.append(Paragraph(rich(group), h3))
        story.append(Paragraph(f'<font color="{ACCENT}"><b>[{r["source_id"]}]</b></font> {rich(r["text"])}', body))
    story.append(Spacer(1, 6))
    story.append(Paragraph("External sources give context only and do not replace the project documents' figures. "
                           "Figures in charts and calculation tables come from the finance engine.", small))

    def page(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(colors.HexColor("#5c677d"))
        if doc.page > 1:
            canvas.drawString(18 * mm, 12 * mm, _safe(content["title"])[:110])
            canvas.drawRightString(A4[0] - 18 * mm, 12 * mm, f"Version {meta['version']} · page {doc.page}")
        canvas.restoreState()

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=18 * mm, bottomMargin=20 * mm,
                            title=_safe(content["title"]), author="Document Intelligence Assistant")
    doc.build(story, onFirstPage=page, onLaterPages=page)
    return buffer.getvalue()


# --------------------------------------------------------------------------- Word


def to_docx(report: dict) -> bytes:
    _check(report)
    import docx
    from docx.enum.text import WD_BREAK
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Mm, Pt, RGBColor

    content, meta = report["content"], _meta(report)
    document = docx.Document()
    for sec in document.sections:
        sec.left_margin = sec.right_margin = Mm(20)
    normal = document.styles["Normal"]
    normal.font.name, normal.font.size = "Calibri", Pt(10.5)
    navy = RGBColor.from_string(NAVY[1:])
    accent = RGBColor.from_string(ACCENT[1:])

    def runs(paragraph, text):
        for part in re.split(r"(\*\*.+?\*\*|\[(?:[SFCAE]\d+)(?:\s*,\s*[SFCAE]\d+)*\])", text):
            if not part:
                continue
            if part.startswith("**") and part.endswith("**"):
                paragraph.add_run(part[2:-2]).bold = True
            elif MARKER.fullmatch(part):
                r = paragraph.add_run(part)
                r.font.size, r.font.color.rgb = Pt(8), accent
            else:
                paragraph.add_run(part)
        return paragraph

    def shade(cell, hex_color):
        tc_pr = cell._tc.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:fill"), hex_color)
        tc_pr.append(shd)

    def table(columns, rows):
        t = document.add_table(rows=1, cols=len(columns))
        t.style = "Table Grid"
        for i, c in enumerate(columns):
            cell = t.rows[0].cells[i]
            cell.text = ""
            run = cell.paragraphs[0].add_run(str(c))
            run.bold, run.font.size, run.font.color.rgb = True, Pt(9), RGBColor(255, 255, 255)
            shade(cell, NAVY[1:])
        for r in rows:
            cells = t.add_row().cells
            for i, c in enumerate(r[:len(columns)]):
                cells[i].text = ""
                runs(cells[i].paragraphs[0], fmt_cell(c))
                for run in cells[i].paragraphs[0].runs:
                    run.font.size = Pt(9)
        document.add_paragraph()

    def caption(text):
        p = document.add_paragraph()
        r = p.add_run(text)
        r.italic, r.font.size, r.font.color.rgb = True, Pt(8.5), RGBColor(0x5c, 0x67, 0x7d)

    kicker = document.add_paragraph()
    k = kicker.add_run("FEASIBILITY ASSESSMENT")
    k.bold, k.font.size, k.font.color.rgb = True, Pt(9), accent
    title = document.add_paragraph()
    t = title.add_run(content["title"])
    t.bold, t.font.size, t.font.color.rgb = True, Pt(24), navy
    document.add_paragraph(f"Version {meta['version']} · {meta['date']}")
    caption(f"{meta['verified']} of {meta['citations']} quoted citations were matched word-for-word to their sources.")
    document.add_heading("Contents", level=2)
    for n, s in enumerate(content["sections"], 1):
        document.add_paragraph(f"{n}. {s['title']}")
    document.add_paragraph(f"{len(content['sections']) + 1}. References")
    document.add_paragraph().add_run().add_break(WD_BREAK.PAGE)

    figure = tab = 0
    for n, s in enumerate(content["sections"], 1):
        heading = document.add_heading(f"{n}. {s['title']}", level=1)
        for r in heading.runs:
            r.font.color.rgb = navy
        for kind, text in _blocks(s["body"]):
            if kind == "h":
                document.add_heading(text, level=3)
            elif kind == "li":
                runs(document.add_paragraph(style="List Bullet"), text)
            else:
                runs(document.add_paragraph(), text)
        for tt in s.get("tables", []):
            tab += 1
            document.add_paragraph().add_run(f"Table {tab}. {tt['title']}").bold = True
            table(tt["columns"], tt["rows"])
        for v in s.get("visuals", []):
            cite = f" [{v['source_id']}]" if v.get("source_id") else ""
            if v["kind"] == "chart":
                figure += 1
                document.add_paragraph().add_run(f"Figure {figure}. {v['title']}").bold = True
                document.add_picture(io.BytesIO(chart_png(v)), width=Mm(165))
            else:
                tab += 1
                document.add_paragraph().add_run(f"Table {tab}. {v['title']}").bold = True
                table(v["columns"], v["rows"])
            caption(f"Source: {v['filename']}{cite}. {v.get('note', '')}")
        if s.get("gaps"):
            document.add_heading("Information not available in the sources", level=3)
            for g in s["gaps"]:
                document.add_paragraph(g, style="List Bullet")

    document.add_page_break()
    document.add_heading(f"{len(content['sections']) + 1}. References", level=1)
    group = None
    for r in report["references"]:
        if r["group"] != group:
            group = r["group"]
            document.add_heading(group, level=3)
        p = document.add_paragraph()
        lead = p.add_run(f"[{r['source_id']}] ")
        lead.bold, lead.font.color.rgb = True, accent
        p.add_run(r["text"])
    caption("External sources give context only and do not replace the project documents' figures. "
            "Figures in charts and calculation tables come from the finance engine.")
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def filename(report: dict, ext: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9]+", "_", report["content"].get("title") or "report").strip("_")[:60] or "report"
    return f"{stem}_v{report['version']}.{ext}"


__all__ = ["chart_png", "to_pdf", "to_docx", "filename", "references"]
