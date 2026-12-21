"""Create three fictional test documents in samples/ (used for local testing only).

A: original proposal (.docx), B: approved update (scanned, image-only PDF),
C: risk register (native text PDF). Values deliberately conflict between A and B.
"""

from pathlib import Path

import docx
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

OUT = Path(__file__).resolve().parent.parent / "samples"


def doc_a() -> None:
    d = docx.Document()
    d.add_heading("Riverside Community Health Hub - Project Proposal", 0)
    d.add_paragraph("Document version: 1.0 (Draft for approval)")
    d.add_paragraph("Date: 10 March 2026")
    d.add_paragraph("Prepared for: Riverside City Council")
    d.add_heading("1. Project Overview", 1)
    d.add_paragraph(
        "The project will design and build a community health hub with GP consulting rooms, "
        "a pharmacy and a community meeting space on the former library site."
    )
    d.add_heading("2. Budget", 1)
    d.add_paragraph("The proposed total project budget is AUD 2,450,000, including a 5% contingency.")
    t = d.add_table(rows=1, cols=2)
    t.rows[0].cells[0].text, t.rows[0].cells[1].text = "Cost item", "Amount (AUD)"
    for item, amount in [("Design and approvals", "310,000"), ("Construction", "1,850,000"),
                         ("Fit-out", "175,000"), ("Contingency", "115,000")]:
        row = t.add_row().cells
        row[0].text, row[1].text = item, amount
    d.add_heading("3. Schedule", 1)
    d.add_paragraph("The project will be delivered over 18 months, from April 2026 to September 2027.")
    d.add_heading("4. Project Team", 1)
    d.add_paragraph("The proposed project manager is Sarah Mitchell (Senior Project Manager).")
    d.add_heading("5. Approval", 1)
    d.add_paragraph("This proposal is submitted for approval by the Project Steering Committee.")
    d.save(OUT / "Document_A_Original_Project_Proposal.docx")


UPDATE_TEXT = """APPROVED PROJECT UPDATE
Riverside Community Health Hub

Update reference: PU-02    Status: APPROVED
Approved by: Project Steering Committee
Approval date: 15 August 2026

1. Purpose
This update records changes to the project approved after the
detailed design review.

2. Approved budget
The approved total project budget is AUD 2,980,000. This is an
increase of AUD 530,000 from the original proposal, mainly due to
ground remediation and the addition of rooftop solar panels.

3. Revised schedule
The revised project completion period is 24 months. Practical
completion is now expected in March 2028.

4. Project manager
David Chen has been appointed as the project manager, replacing
Sarah Mitchell, effective 1 September 2026.

5. Scope changes
Rooftop solar panels and a 40-space car park have been added to
the scope. The pharmacy fit-out is unchanged.
"""


def doc_b() -> None:
    """Render text to an image so the PDF has no text layer (simulates a scan)."""
    width, height = 1654, 2339  # A4 at 200 dpi
    image = Image.new("L", (width, height), 250)
    draw = ImageDraw.Draw(image)
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 34)
    except OSError:
        font = ImageFont.load_default()
    y = 140
    for line in UPDATE_TEXT.splitlines():
        draw.text((140, y), line, fill=25, font=font)
        y += 52
    image = image.rotate(0.6, fillcolor=250)  # slight skew like a real scan
    image.convert("RGB").save(OUT / "Document_B_Approved_Project_Update.pdf", "PDF", resolution=200)


def doc_c() -> None:
    styles = getSampleStyleSheet()
    story = [
        Paragraph("Riverside Community Health Hub - Project Risk Register", styles["Title"]),
        Paragraph("Version 2.1, dated 20 August 2026. Owner: David Chen, Project Manager.", styles["Normal"]),
        Spacer(1, 12),
        Paragraph("Risk Summary", styles["Heading2"]),
    ]
    rows = [["ID", "Risk", "Likelihood", "Impact", "Mitigation"]]
    data = [
        ("R1", "Ground contamination delays construction", "High", "High",
         "Complete remediation before main works; hold contingency for remediation."),
        ("R2", "Construction cost escalation", "Medium", "High",
         "Fixed-price contract for main works; monthly cost reviews."),
        ("R3", "Delay in solar panel supply", "Medium", "Medium",
         "Order panels early and identify a second supplier."),
        ("R4", "Community objection to car park", "Low", "Medium",
         "Run community consultation sessions before planning submission."),
    ]
    for r in data:
        rows.append([Paragraph(c, styles["BodyText"]) for c in r])
    table = Table(rows, colWidths=[30, 150, 60, 50, 200])
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                               ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
                               ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story += [table, Spacer(1, 12), Paragraph("Notes", styles["Heading2"]),
              Paragraph("The register is reviewed monthly by the project manager. Insurance "
                        "arrangements are not covered in this register.", styles["Normal"])]
    SimpleDocTemplate(str(OUT / "Document_C_Project_Risk_Register.pdf"), pagesize=A4).build(story)


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    doc_a()
    doc_b()
    doc_c()
    print("Sample documents written to", OUT)
