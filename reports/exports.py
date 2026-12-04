"""Render the report as CSV, Excel or PDF.

All three formats come from the same list of tables, so they can never disagree with each other or
with the page. Text that a spreadsheet would read as a formula is neutralised on the way out.
"""

import csv
import io
from decimal import Decimal

from django.http import HttpResponse

FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def safe(value):
    """Stop spreadsheets from running text that begins with a formula character."""
    return "'" + value if isinstance(value, str) and value.startswith(FORMULA_STARTS) else value


def number(value):
    return float(value) if isinstance(value, Decimal) else value


def tables(util, leave):
    """The report as [(title, headers, rows)]. Percentages are plain numbers, blank when undefined."""
    dept = [[d["name"], d["people"], d["capacity"], d["hours"], d["utilisation"], d["billable"], d["billable_pct"],
             d["leave"]] for d in util["departments"]]
    t = util["total"]
    dept.append(["Total", t["people"], t["capacity"], t["hours"], t["utilisation"], t["billable"], t["billable_pct"],
                 t["leave"]])
    return [
        ("Utilisation by department",
         ["Department", "People", "Capacity (h)", "Logged (h)", "Utilisation (%)", "Billable (h)", "Billable (%)",
          "Leave days"], dept),
        ("Hours by project", ["Project", "Name", "Type", "People", "Hours", "Share (%)"],
         [[p["code"], p["name"], "Billable" if p["billable"] else "Non-billable", p["people"], p["hours"], p["share"]]
          for p in util["projects"]]),
        ("Leave by type", ["Leave type", "Earned", "Taken", "Used (%)", "Balance at end"],
         [[a["type"].name, a["earned"], a["taken"], a["used"], a["balance"]] for a in leave["types"]]),
        ("Leave by person", ["Employee", "Leave type", "Earned", "Taken", "Used (%)", "Balance at end"],
         [[str(r["employee"]), r["type"].name, r["earned"], r["taken"], r["used"], r["balance"]] for r in leave["rows"]]),
    ]


def to_csv(sections, title):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow([title])
    for name, headers, rows in sections:
        w.writerow([])
        w.writerow([name])
        w.writerow(headers)
        for row in rows:
            w.writerow(["" if v is None else safe(v) for v in row])
    return out.getvalue().encode("utf-8-sig")  # the BOM makes Excel read accents correctly


def to_xlsx(sections, title):
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    wb.remove(wb.active)
    for name, headers, rows in sections:
        ws = wb.create_sheet(name[:31])
        ws.append(headers)
        for cell in ws[1]:
            cell.font = Font(bold=True)
        for row in rows:
            ws.append([safe(number(v)) for v in row])
        for i, header in enumerate(headers, start=1):
            width = max([len(str(header))] + [len(str(r[i - 1])) for r in rows if r[i - 1] is not None])
            ws.column_dimensions[ws.cell(1, i).column_letter].width = min(width + 2, 40)
        ws.freeze_panes = "A2"
    wb.properties.title = title
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def to_pdf(sections, title):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    styles = getSampleStyleSheet()
    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=landscape(A4), title=title, leftMargin=28, rightMargin=28,
                            topMargin=28, bottomMargin=28)
    story = [Paragraph(title, styles["Title"])]
    for name, headers, rows in sections:
        story += [Spacer(1, 10), Paragraph(name, styles["Heading2"])]
        if not rows:
            story.append(Paragraph("No data in this period.", styles["Normal"]))
            continue
        body = [[("" if v is None else f"{v:g}" if isinstance(v, (Decimal, float)) else str(v)) for v in r]
                for r in rows]
        table = Table([headers] + body, repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f2a44")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTSIZE", (0, 0), (-1, -1), 8), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f2f4f8")]),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#c9cfdb")), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ]))
        story.append(table)
    doc.build(story)
    return out.getvalue()


FORMATS = {
    "csv": (to_csv, "text/csv; charset=utf-8"),
    "xlsx": (to_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    "pdf": (to_pdf, "application/pdf"),
}


def respond(fmt, sections, title, filename):
    render, content_type = FORMATS[fmt]
    resp = HttpResponse(render(sections, title), content_type=content_type)
    resp["Content-Disposition"] = f'attachment; filename="{filename}.{fmt}"'
    resp["Cache-Control"] = "private, no-store"
    return resp
