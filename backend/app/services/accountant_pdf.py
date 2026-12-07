"""The accountant's file as a PDF: the Excel's sheets, drawn as tables (so the two can never disagree)."""
import io

from openpyxl import load_workbook

from app.services import reports_money
from app.services.bill_files import add_noto_fonts
from app.services.reports_common import safe

MAX_COL = 70  # mm
MIN_COL = 14
LINE = 5.5


def _indian_money(value: float) -> str:
    """₹12,34,567.00: Indian digit grouping (last 3 digits, then pairs), 2 decimals."""
    sign = "-" if value < 0 else ""
    whole, frac = f"{abs(value):.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    if head:
        pairs = []
        while len(head) > 2:
            pairs.insert(0, head[-2:])
            head = head[:-2]
        if head:
            pairs.insert(0, head)
        tail = ",".join(pairs) + "," + tail
    return f"{sign}₹{tail}.{frac}"


def cell_text(value, money: bool = False) -> str:
    """Text for one cell: no formula quote, no ="..." wrapper, rupees with 2 decimals in money columns."""
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if money:
            return _indian_money(value)
        return str(int(value)) if float(value).is_integer() else f"{value:g}"
    text = str(value)
    if text.startswith('="') and text.endswith('"'):
        text = text[2:-1]
    elif text.startswith("'"):
        text = text[1:]
    return text


def _cut(pdf, text: str, width: float) -> str:
    if pdf.get_string_width(text) <= width:
        return text
    while text and pdf.get_string_width(text + "…") > width:
        text = text[:-1]
    return text + "…"


def _widths(pdf, header: list[str], rows: list[list[str]], total: float) -> list[float]:
    pdf.set_font("Noto", "B", 8)
    w = [pdf.get_string_width(h) + 4 for h in header]
    pdf.set_font("Noto", "", 8)
    for r in rows:
        for i, t in enumerate(r):
            w[i] = max(w[i], pdf.get_string_width(t) + 4)
    w = [min(max(x, MIN_COL), MAX_COL) for x in w]
    if sum(w) > total:  # squeeze to the page
        w = [x * total / sum(w) for x in w]
    return w


def accountant_pdf(db, tenant_id: str, month: str | None) -> tuple[bytes, str]:
    from fpdf import FPDF

    content, _ = reports_money.accountant_excel(db, tenant_id, month)
    month, _period = reports_money.month_period(month)
    wb = load_workbook(io.BytesIO(content))

    def business_name() -> str:
        from app.services.business_details import get_business_details
        return str((get_business_details(tenant_id, db) or {}).get("legal_name") or "").strip()
    name = safe(business_name, "", "business name") or "Your business"
    from datetime import date
    title = f"{name} · {date(int(month[:4]), int(month[5:]), 1).strftime('%B %Y')} · for your accountant"

    pdf = FPDF(orientation="L", format="A4", unit="mm")
    pdf.set_auto_page_break(auto=True, margin=14)
    add_noto_fonts(pdf)
    pdf.set_title(title)
    pdf.alias_nb_pages()
    pdf.add_page()
    left, total = 10, 277
    pdf.set_margins(left, 10, left)
    pdf.set_font("Noto", "B", 14)
    pdf.cell(0, 9, _cut(pdf, title, total), new_x="LMARGIN", new_y="NEXT")

    def footer():
        pdf.set_y(-10)
        pdf.set_font("Noto", "", 8)
        pdf.cell(0, 5, f"Page {pdf.page_no()} of {{nb}}", align="C")
    pdf.footer = footer

    def header_row(header, widths):
        pdf.set_font("Noto", "B", 8)
        pdf.set_fill_color(235, 238, 242)
        for h, w in zip(header, widths):
            pdf.cell(w, LINE, _cut(pdf, h, w - 2), border=1, fill=True)
        pdf.ln(LINE)

    for ws in wb.worksheets:
        values = [list(r) for r in ws.values]
        if pdf.get_y() > 175:
            pdf.add_page()
        pdf.ln(3)
        pdf.set_font("Noto", "B", 11)
        pdf.cell(0, 7, ws.title, new_x="LMARGIN", new_y="NEXT")
        if len(values) <= 1:
            pdf.set_font("Noto", "", 9)
            pdf.cell(0, 6, "Nothing this month.", new_x="LMARGIN", new_y="NEXT")
            continue
        header = [cell_text(h) for h in values[0]]
        money_cols = ["(₹)" in h for h in header]
        rows = [[cell_text(v, money_cols[i] if i < len(money_cols) else False) for i, v in enumerate(r)] for r in values[1:]]
        widths = _widths(pdf, header, rows, total)
        header_row(header, widths)
        for r in rows:
            if pdf.get_y() + LINE > 196 - 4:
                pdf.add_page()
                header_row(header, widths)
            pdf.set_font("Noto", "", 8)
            for i, (t, w) in enumerate(zip(r, widths)):
                pdf.cell(w, LINE, _cut(pdf, t, w - 2), border=1, align="R" if money_cols[i] else "L")
            pdf.ln(LINE)
    return bytes(pdf.output()), f"anril-{month}-for-accountant.pdf"
