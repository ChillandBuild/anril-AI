"""Excel files (.xlsx) in and out.

    write([{"sheet": "Salary", "rows": [[cell, ...], ...], "freeze_rows": 4, "widths": [8, 40]}]) → the file's bytes
        cell = "text" | 123 | None | {"v": "text" or 123, "s": "bold" | "money" | "wrap"}; widths: optional, else from the text
    read(data) → the FIRST sheet's rows: text as str, numbers as numbers (a date is a number of days: excel_date), empty = "" """
import math
import re
import zipfile
from datetime import date, timedelta
from io import BytesIO

from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font
from openpyxl.utils import get_column_letter

from app.staff_attendance.clock import num

TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_FILE = 5_000_000       # bytes of an upload
MAX_UNPACKED = 20_000_000  # a zip that unpacks to more than this is refused (zip bomb)
MAX_TAGS = 1_000_000       # openpyxl holds a whole row in memory: 5 million empty cells in 22 KB would take 1.5 GB
MAX_CELLS = 2_000_000      # cells kept, gaps included
READ_ROWS = 5000           # rows read from the top of the sheet; the rest is ignored (staff import takes 1000 people)
MAX_CELL = 1000            # letters kept of one cell

STYLES = {
    "bold": {"font": Font(name="Calibri", size=11, bold=True)},
    "money": {"number_format": '"₹"#,##0.00'},
    "wrap": {"alignment": Alignment(wrap_text=True, vertical="top")},
}


# ---------- writing ----------

def write(sheets: list[dict]) -> bytes:
    book = Workbook(write_only=True)
    for sheet in sheets:
        _add_sheet(book, **sheet)
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def _add_sheet(book: Workbook, rows: list[list], sheet: str = "Sheet1", freeze_rows: int = 0, widths: list | None = None) -> None:
    ws = book.create_sheet(re.sub(r"[\\/?*\[\]:]", " ", sheet)[:31])
    rows = [[_split(cell) for cell in row] for row in rows]
    for column, width in _widths(rows, freeze_rows, widths or []).items():
        ws.column_dimensions[get_column_letter(column + 1)].width = width
    if freeze_rows:
        ws.freeze_panes = f"A{freeze_rows + 1}"
    for row in rows:
        ws.append([_cell(ws, *cell) for cell in row])


def _split(cell) -> tuple:
    return (cell["v"], cell.get("s")) if isinstance(cell, dict) else (cell, None)


def _widths(rows: list[list[tuple]], freeze_rows: int, fixed: list) -> dict[int, int]:
    out: dict[int, int] = {}
    for row in rows[max(0, freeze_rows - 1):]:  # the title rows above the heading don't set widths
        for column, (value, _) in enumerate(row):
            length = 0 if value is None else len(num(value))
            if 0 < length < 60:
                out[column] = max(out.get(column, 8), min(40, length + 2))
    return out | {column: width for column, width in enumerate(fixed) if width}


def _cell(ws, value, style: str | None):
    if value is None or value == "":
        return None
    if isinstance(value, str):
        value = ILLEGAL_CHARACTERS_RE.sub("", value)
    cell = WriteOnlyCell(ws, value)
    if isinstance(value, str):
        cell.data_type = "s"  # always text: "=1+1" in a name or a reason must never run as a formula
    for what, look in STYLES.get(style, {}).items():
        setattr(cell, what, look)
    return cell


# ---------- reading ----------

def read(data: bytes) -> list[list]:
    """Raises when it is not a sound .xlsx or unpacks to too much."""
    sheet = load_workbook(_unpacked(data), read_only=True, data_only=True).worksheets[0]
    sheet.reset_dimensions()  # the size written in the file is often wrong
    rows, cells = [], 0
    for row in sheet.iter_rows(max_row=READ_ROWS, values_only=True):
        cells += len(row)
        if cells > MAX_CELLS:
            raise ValueError("file too big")
        rows.append([_value(v) for v in row])
    while rows and not rows[-1]:
        rows.pop()
    return rows


def _unpacked(data: bytes) -> BytesIO:
    """The same file with its parts stored plain. We unpack them ourselves, because the sizes a zip claims can be a lie and
    openpyxl unpacks a part in one go. The styles stay out: with them openpyxl turns numbers into dates, and a phone number
    in a column formatted as a date into an error."""
    out = BytesIO()
    with zipfile.ZipFile(BytesIO(data)) as packed, zipfile.ZipFile(out, "w") as plain:
        parts, tags = packed.infolist(), 0
        if sum(p.file_size for p in parts) > MAX_UNPACKED:
            raise ValueError("file too big")
        for part in parts:
            if part.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise ValueError("unknown zip packing")
            if part.filename == "xl/styles.xml":
                continue
            with packed.open(part) as f:
                content = f.read(part.file_size)  # never more than it claimed
            tags += content.count(b"<")
            if tags > MAX_TAGS:
                raise ValueError("file too big")
            if part.filename.endswith((".xml", ".rels")) and _unsafe_xml(content):
                raise ValueError("not a plain Excel file")
            plain.writestr(part.filename, content)
    return out


def _unsafe_xml(content: bytes) -> bool:
    """openpyxl reads with Python's own XML parser, which expands entities: a 6 KB sheet declaring one can grow to 500 MB in
    memory. Excel never writes a DOCTYPE. Only UTF-8 (what Excel writes), so the words can't hide in UTF-16."""
    if content.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in content[:200]:
        return True
    head = content.upper()
    return b"<!DOCTYPE" in head or b"<!ENTITY" in head


def _value(v):
    if v is None:
        return ""
    if isinstance(v, str):
        return v[:MAX_CELL]
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v if isinstance(v, (str, int, float)) else str(v)


def excel_date(n: float) -> str | None:
    """Excel keeps a date as days since 30 Dec 1899 → "YYYY-MM-DD" (None if it isn't a sensible date: 1954 to 2119)."""
    return (date(1899, 12, 30) + timedelta(days=math.floor(n))).isoformat() if 20000 < n < 80000 else None
