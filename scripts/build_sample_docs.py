"""Build the sample HR policy PDFs from the Markdown files in sample-docs/src.

Usage:  python scripts/build_sample_docs.py
Needs:  pip install reportlab

Supported Markdown: # title, ## heading, paragraphs, pipe tables,
<!-- pagebreak -->, and one-line footnotes ([^1] in text + "[^1]: ..." line).
Footnotes are printed at the bottom of the page where they are used.
"""
import re
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (HRFlowable, PageBreak, Paragraph, SimpleDocTemplate,
                                Spacer, Table, TableStyle)

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "sample-docs" / "src"
OUT = ROOT / "sample-docs"

base = getSampleStyleSheet()
TITLE = ParagraphStyle("t", parent=base["Title"], fontSize=18, spaceAfter=4)
H2 = ParagraphStyle("h2", parent=base["Heading2"], fontSize=12, spaceBefore=10)
BODY = ParagraphStyle("b", parent=base["BodyText"], fontSize=10.5, leading=15)
META = ParagraphStyle("m", parent=BODY, fontSize=9, textColor=colors.grey)
NOTE = ParagraphStyle("n", parent=BODY, fontSize=8.5, leading=11)


def inline(text):
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"\[\^(\d+)\]", r"<super>\1</super>", text)


def build(md_path):
    lines = md_path.read_text(encoding="utf-8").splitlines()
    notes = {m.group(1): m.group(2) for l in lines
             if (m := re.match(r"\[\^(\d+)\]:\s*(.+)", l))}
    title = lines[0].lstrip("# ").strip()
    story, pending, table = [], [], []

    def flush_table():
        if not table:
            return
        rows = [[Paragraph(inline(c), BODY) for c in r] for r in table]
        t = Table(rows, hAlign="LEFT", colWidths=[70 * mm, 45 * mm, 35 * mm])
        t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                               ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey)]))
        story.append(t)
        table.clear()

    def flush_notes():
        if pending:
            story.append(Spacer(1, 8 * mm))
            story.append(HRFlowable(width="30%", hAlign="LEFT"))
            for n in pending:
                story.append(Paragraph(f"<super>{n}</super> {inline(notes[n])}", NOTE))
            pending.clear()

    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("|"):
            cells = [c.strip() for c in s.strip("|").split("|")]
            if not all(set(c) <= set("-: ") for c in cells):
                table.append(cells)
            continue
        flush_table()
        if not s or re.match(r"\[\^\d+\]:", s):
            continue
        if s == "<!-- pagebreak -->":
            flush_notes()
            story.append(PageBreak())
        elif i == 0:
            story.append(Paragraph(inline(title), TITLE))
        elif s.startswith("## "):
            story.append(Paragraph(inline(s[3:]), H2))
        elif s.startswith("Document ID") or s.startswith("SUPERSEDED"):
            story.append(Paragraph(inline(s), META))
        else:
            pending += re.findall(r"\[\^(\d+)\]", s)
            story.append(Paragraph(inline(s), BODY))
    flush_table()
    flush_notes()

    def footer(canvas, doc):
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.grey)
        canvas.drawString(20 * mm, 12 * mm, f"{title}  ·  Page {doc.page}")
        canvas.drawRightString(190 * mm, 12 * mm, "Fictional sample document")

    out = OUT / (md_path.stem + ".pdf")
    SimpleDocTemplate(str(out), pagesize=A4, title=title, author="n8n-honest-rag",
                      leftMargin=20 * mm, rightMargin=20 * mm,
                      topMargin=20 * mm, bottomMargin=20 * mm).build(
        story, onFirstPage=footer, onLaterPages=footer)
    return out


if __name__ == "__main__":
    for md in sorted(SRC.glob("*.md")):
        print("built", build(md).relative_to(ROOT))
