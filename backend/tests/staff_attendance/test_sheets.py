"""Excel files: what we write opens in Excel's own shape, what people send is read as they typed it, and bad files are refused."""
import io
import struct
import zipfile
import zlib
from datetime import date

import pytest
from openpyxl import Workbook, load_workbook

from app.staff_attendance import sheets
from app.staff_attendance.staffimport import read_file

SHARED = ('<Override PartName="/xl/sharedStrings.xml" '
          'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>')
UNREADABLE = "This file could not be read. Please save it as Excel (.xlsx) and try again."


def zipped(*parts, method=zipfile.ZIP_DEFLATED) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", method) as z:
        for name, text in parts:
            z.writestr(name, text)
    return out.getvalue()


def excel(sheet_xml: str, *more) -> bytes:
    """A file as Excel makes it, around one sheet's XML."""
    base = Workbook()
    base.active["A1"] = "x"
    out = io.BytesIO()
    base.save(out)
    with zipfile.ZipFile(out) as z:
        parts = {name: z.read(name).decode() for name in z.namelist()}
    if "xl/sharedStrings.xml" in dict(more) and "sharedStrings" not in parts["[Content_Types].xml"]:
        parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace("</Types>", SHARED + "</Types>")
    return zipped(*{**parts, "xl/worksheets/sheet1.xml": sheet_xml, **dict(more)}.items())


def sheet(rows: str) -> str:
    return f'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{rows}</sheetData></worksheet>'


# ---------- writing ----------

def test_a_report_with_title_rows_bold_heading_money_and_widths():
    data = sheets.write([{"sheet": "Salary 2026/11", "freeze_rows": 4, "rows": [
        [{"v": "A long title that must not make the first column wide", "s": "bold"}], ["note"], [],
        [{"v": h, "s": "bold"} for h in ("Name", "Pay")], ["Asha", {"v": 18000.5, "s": "money"}], ["Bala Subramanian", None], ["", 7]]}])
    ws = load_workbook(io.BytesIO(data)).active
    assert ws.title == "Salary 2026 11" and ws.freeze_panes == "A5"
    assert ws["A1"].font.bold and ws["A4"].font.bold and not ws["A5"].font.bold
    assert (ws["B5"].value, ws["B5"].data_type, ws["B5"].number_format) == (18000.5, "n", '"₹"#,##0.00')
    assert ws.column_dimensions["A"].width == len("Bala Subramanian") + 2 and ws.column_dimensions["B"].width == 9
    assert sheets.read(data)[2:] == [[], ["Name", "Pay"], ["Asha", 18000.5], ["Bala Subramanian"], ["", 7]]


def test_more_than_one_sheet_and_given_widths():
    data = sheets.write([{"sheet": "One", "rows": [["a", {"v": "long\ntext", "s": "wrap"}]], "widths": [None, 50]}, {"rows": [["b"]]}])
    book = load_workbook(io.BytesIO(data))
    assert book.sheetnames == ["One", "Sheet1"] and book["Sheet1"]["A1"].value == "b"
    assert book["One"].column_dimensions["B"].width == 50 and book["One"]["B1"].alignment.wrap_text
    assert sheets.read(data) == [["a", "long\ntext"]]


def test_text_is_never_a_formula():
    risky = ['=HYPERLINK("http://bad","x")', "+44 20", "-1+1", "@SUM(A1)", "=1+1", "#N/A", "a\x00\x1fb"]
    data = sheets.write([{"rows": [risky, [{"v": "=2+2", "s": "bold"}]]}])
    ws = load_workbook(io.BytesIO(data)).active
    assert {c.data_type for row in ws.iter_rows() for c in row if c.value} == {"s"}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert b"<f>" not in z.read("xl/worksheets/sheet1.xml")
    assert sheets.read(data) == [[*risky[:-1], "ab"], ["=2+2"]]


# ---------- reading ----------

def test_numbers_dates_and_true_as_typed():
    book = Workbook()
    ws = book.active
    ws.append(["Joined", date(2026, 11, 1), 9876543210, 18000.5, 20000.0, True, " spaces "])
    ws["C1"].number_format = "dd/mm/yyyy"  # a phone in a column formatted as a date stays the phone
    ws["C3"] = "after a gap"
    book.create_sheet("Other")["A1"] = "not this one"
    out = io.BytesIO()
    book.save(out)
    assert sheets.read(out.getvalue()) == [["Joined", 46327, 9876543210, 18000.5, 20000, "TRUE", " spaces "], [], ["", "", "after a gap"]]
    assert sheets.excel_date(46327) == "2026-11-01" and sheets.excel_date(46818.9) == "2028-03-06"
    assert sheets.excel_date(12) is None and sheets.excel_date(9876543210) is None


def test_the_first_sheet_shared_texts_and_a_formulas_saved_answer():
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    cells = (f'<x:worksheet xmlns:x="{main}"><x:sheetData><x:row r="1"><x:c r="A1" t="s"><x:v>0</x:v></x:c><x:c r="C1" s="2"/></x:row>'
             '<x:row r="3"><x:c r="B3"><x:v>9.87654321E9</x:v></x:c><x:c r="D3" t="str"><x:f>A1</x:f><x:v>&lt;ok&gt;</x:v></x:c></x:row>'
             "</x:sheetData></x:worksheet>")
    shared = (f'<sst xmlns="{main}"><si><r><rPr><b/></rPr><t>Ra</t></r><r><t xml:space="preserve">vi &amp; Co</t></r>'
              '<rPh sb="0" eb="1"><t>x</t></rPh></si></sst>')
    assert sheets.read(excel(cells, ("xl/sharedStrings.xml", shared))) == [["Ravi & Co", "", ""], [], ["", 9876543210, "", "<ok>"]]


def test_only_the_top_rows_are_read():
    far = sheet('<row r="2"><c r="B2"><v>7</v></c></row><row r="900000"><c r="A900000"><v>1</v></c></row>')
    assert sheets.read(excel(far)) == [[], ["", 7]]
    assert len(sheets.read(excel(sheet("<row><c><v>1</v></c></row>" * 6000)))) == sheets.READ_ROWS


# ---------- files that are not what they say ----------

def test_wrong_files_are_explained():
    assert read_file(b"old binary", "staff.xls")["error"].startswith("This is an old Excel file (.xls).")
    assert read_file(b"PK\x03\x04 broken", "staff.xlsx") == {"error": UNREADABLE}
    assert read_file(zipped(("word/document.xml", "<w/>")), "letter.xlsx") == {"error": UNREADABLE}
    assert read_file(b"%PDF-1.7", "staff.pdf") == {"error": "Please send an Excel file (.xlsx) or a .csv file."}
    assert read_file(b"%PDF-1.7", "staff.xlsx") == {"error": "Please send an Excel file (.xlsx) or a .csv file."}
    assert read_file(b"a" * 5_000_001, "staff.csv") == {"error": "The file is too big (more than 5 MB)."}


def lying_zip(size: int, claimed: int) -> bytes:
    """One part of `size` zeros whose directory entry says it is only `claimed` bytes."""
    squeeze, name = zlib.compressobj(9, zlib.DEFLATED, -15), b"[Content_Types].xml"
    packed = squeeze.compress(bytes(size)) + squeeze.flush()
    sizes = struct.pack("<IIIHH", zlib.crc32(bytes(claimed)), len(packed), claimed, len(name), 0)
    local = struct.pack("<IHHHHH", 0x04034B50, 20, 0, 8, 0, 33) + sizes + name + packed
    central = struct.pack("<IHHHHHH", 0x02014B50, 20, 20, 0, 8, 0, 33) + sizes + struct.pack("<HHHII", 0, 0, 0, 0, 0) + name
    return local + central + struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, 1, 1, len(central), len(local), 0)


@pytest.mark.parametrize("bomb", [
    excel("<worksheet>" + " " * (sheets.MAX_UNPACKED + 1) + "</worksheet>"),
    lying_zip(100_000_000, 10),
    zipped(("[Content_Types].xml", bytes(100)), method=zipfile.ZIP_LZMA),
    excel(sheet("<row><c r='XFD1'><v>1</v></c></row>" * 4000)),
    excel(sheet(f"<row>{'<c/>' * 4_500_000}</row>")),
], ids=["unpacks to more than 20 MB", "claims to be small", "packed in a way Excel does not use", "rows as wide as Excel allows",
        "millions of cells in one row"])
def test_a_zip_bomb_is_refused_without_unpacking_it(bomb):
    import tracemalloc
    assert len(bomb) < 1_000_000
    tracemalloc.start()
    try:
        assert read_file(bomb, "staff.xlsx") == {"error": UNREADABLE}
        assert tracemalloc.get_traced_memory()[1] < 60_000_000
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("head", ['<?xml version="1.0"?><!DOCTYPE worksheet [<!ENTITY a "xxxxxxxxxx">]>',
                                  '<?xml version="1.0"?><!doctype worksheet>'])
def test_a_sheet_that_declares_entities_is_refused_before_it_is_parsed(head):
    """Python's XML parser would expand them: 6 KB grew to 500 MB in memory."""
    data = excel(head + '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1">'
                 '<c r="A1" t="inlineStr"><is><t>' + "&amp;" * 3 + '</t></is></c></row></sheetData></worksheet>')
    with pytest.raises(ValueError):
        sheets.read(data)
    assert read_file(data, "staff.xlsx") == {"error": UNREADABLE}


def test_xml_in_utf16_is_refused_and_a_long_cell_is_cut():
    with pytest.raises(ValueError):
        sheets.read(zipped(("[Content_Types].xml", '<?xml version="1.0"?><Types/>'.encode("utf-16"))))
    book = Workbook()
    book.active["A1"] = "x" * 5000
    raw = io.BytesIO()
    book.save(raw)
    assert sheets.read(raw.getvalue()) == [["x" * sheets.MAX_CELL]]

