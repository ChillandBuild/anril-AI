"""PDFs carry Noto Sans Tamil behind Noto Sans, but only when text shaping works (else Tamil stays blank, never garbled)."""
from fpdf import FPDF

from app.services.bill_files import TAMIL_BOLD, TAMIL_REGULAR, add_noto_fonts


def test_tamil_font_files_are_shipped():
    assert TAMIL_REGULAR.is_file() and TAMIL_BOLD.is_file()


def test_tamil_is_used_only_with_text_shaping():
    pdf = FPDF()
    add_noto_fonts(pdf)
    try:
        import uharfbuzz  # noqa: F401
        shaping = True
    except ImportError:
        shaping = False
    assert ("nototamil" in pdf.fonts) is shaping
    pdf.add_page()
    pdf.set_font("Noto", "", 12)
    pdf.cell(0, 10, "Customer ₹1,250")
    assert pdf.output()[:4] == b"%PDF"
