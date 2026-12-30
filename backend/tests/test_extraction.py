"""Tests for shared document extraction and the local vision step."""
import io
import os
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
from docx import Document as DocxDocument  # noqa: E402
from fpdf import FPDF  # noqa: E402
from openpyxl import Workbook  # noqa: E402
from PIL import Image  # noqa: E402
from pptx import Presentation  # noqa: E402

from backend.services.extraction import (  # noqa: E402
    ExtractionError,
    extract_document,
)
from backend.services.vision_service import VisionError  # noqa: E402


def _pdf_with_pages(page_texts: list[str | None]) -> bytes:
    """Build a small PDF. ``None`` means a blank (no-text) page."""
    pdf = FPDF()
    pdf.set_auto_page_break(auto=False)
    for text in page_texts:
        pdf.add_page()
        if text:
            pdf.set_font("Helvetica", size=12)
            pdf.multi_cell(0, 10, text)
    return bytes(pdf.output())


def _docx_with_table() -> bytes:
    doc = DocxDocument()
    doc.add_paragraph("Quarterly summary")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Client"
    table.cell(0, 1).text = "Amount"
    table.cell(1, 0).text = "Northwind"
    table.cell(1, 1).text = "4200"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _xlsx_bytes() -> bytes:
    wb = Workbook()
    sheet = wb.active
    sheet.title = "Sales"
    sheet["A1"] = "Region"
    sheet["B1"] = "Total"
    sheet["A2"] = "West"
    sheet["B2"] = 18
    extra = wb.create_sheet("Notes")
    extra["A1"] = "Reviewed locally"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _pptx_bytes() -> bytes:
    prs = Presentation()
    layout = prs.slide_layouts[1]
    slide = prs.slides.add_slide(layout)
    slide.shapes.title.text = "Kickoff"
    slide.placeholders[1].text = "Agenda item one"
    notes = slide.notes_slide
    notes.notes_text_frame.text = "Speaker note about budget"
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def _image_bytes(fmt: str, color: tuple[int, int, int] = (20, 80, 160)) -> bytes:
    image = Image.new("RGB", (32, 24), color)
    buf = io.BytesIO()
    save_fmt = "JPEG" if fmt.upper() in ("JPG", "JPEG") else fmt.upper()
    image.save(buf, format=save_fmt)
    return buf.getvalue()


def _gif_two_frames() -> bytes:
    first = Image.new("RGB", (16, 16), (255, 0, 0))
    second = Image.new("RGB", (16, 16), (0, 255, 0))
    buf = io.BytesIO()
    first.save(buf, format="GIF", save_all=True, append_images=[second], duration=100, loop=0)
    return buf.getvalue()


class TestExtractTextDocuments:
    def test_txt(self):
        text = extract_document(b"Plain notes for the vault.", "txt")
        assert "Plain notes for the vault." in text

    def test_csv(self):
        text = extract_document(b"Name,Age\nAda,36\n", "csv")
        assert "Name" in text
        assert "Ada" in text

    def test_docx_includes_paragraphs_and_tables(self):
        text = extract_document(_docx_with_table(), "docx")
        assert "Quarterly summary" in text
        assert "Northwind" in text
        assert "4200" in text

    def test_xlsx_includes_sheets_and_cells(self):
        text = extract_document(_xlsx_bytes(), "xlsx")
        assert "Sales" in text
        assert "West" in text
        assert "Notes" in text
        assert "Reviewed locally" in text

    def test_pptx_includes_slide_text_and_notes(self):
        text = extract_document(_pptx_bytes(), "pptx")
        assert "Kickoff" in text
        assert "Agenda item one" in text
        assert "Speaker note about budget" in text

    def test_pdf_text_page_does_not_call_vision(self):
        pdf = _pdf_with_pages(
            ["Invoice total is 99 dollars and the account is current."]
        )
        with patch("backend.services.extraction.describe_image") as mock_vision:
            text = extract_document(pdf, "pdf")
        mock_vision.assert_not_called()
        assert "Invoice total is 99 dollars" in text

    def test_unsupported_type_raises(self):
        with pytest.raises(ExtractionError, match="Unsupported"):
            extract_document(b"MZ", "exe")


class TestVisionDocuments:
    def test_png_uses_vision_text(self):
        with patch(
            "backend.services.extraction.describe_image",
            return_value="A screenshot of a login form. Readable text: Sign in",
        ) as mock_vision:
            text = extract_document(_image_bytes("PNG"), "png")
        mock_vision.assert_called_once()
        assert "login form" in text
        assert "Sign in" in text

    def test_jpeg_webp_and_gif_first_frame_use_vision(self):
        with patch(
            "backend.services.extraction.describe_image",
            return_value="described image",
        ) as mock_vision:
            assert "described image" in extract_document(_image_bytes("JPEG"), "jpeg")
            assert "described image" in extract_document(_image_bytes("JPEG"), "jpg")
            assert "described image" in extract_document(_image_bytes("WEBP"), "webp")
            gif_text = extract_document(_gif_two_frames(), "gif")
        assert mock_vision.call_count == 4
        assert "described image" in gif_text
        # GIF is flattened to a still PNG before the vision call.
        gif_call_bytes = mock_vision.call_args_list[3][0][0]
        assert gif_call_bytes[:8] == b"\x89PNG\r\n\x1a\n"

    def test_blank_pdf_page_uses_vision(self):
        pdf = _pdf_with_pages([None])
        with patch(
            "backend.services.extraction.describe_image",
            return_value="Scanned page text: Account 7781",
        ) as mock_vision:
            text = extract_document(pdf, "pdf")
        mock_vision.assert_called()
        assert "Account 7781" in text

    def test_mixed_pdf_keeps_text_and_visions_low_text_page(self):
        pdf = _pdf_with_pages(["Cover letter with enough selectable text.", None])
        with patch(
            "backend.services.extraction.describe_image",
            return_value="Scanned exhibit: serial ZX-19",
        ) as mock_vision:
            text = extract_document(pdf, "pdf")
        assert mock_vision.call_count == 1
        assert "Cover letter with enough selectable text." in text
        assert "serial ZX-19" in text

    def test_vision_failure_is_explicit(self):
        with patch(
            "backend.services.extraction.describe_image",
            side_effect=VisionError("Vision model is unreachable at the configured URL."),
        ):
            with pytest.raises(ExtractionError, match="unreachable"):
                extract_document(_image_bytes("PNG"), "png")

    def test_vision_timeout_is_explicit(self):
        with patch(
            "backend.services.extraction.describe_image",
            side_effect=VisionError("Vision model timed out after 180 seconds."),
        ):
            with pytest.raises(ExtractionError, match="timed out"):
                extract_document(_pdf_with_pages([None]), "pdf")

    def test_pdf_page_cap_is_explicit(self, monkeypatch):
        monkeypatch.setenv("NEBULUS_VISION_MAX_PAGES", "1")
        pdf = _pdf_with_pages([None, None])
        with patch(
            "backend.services.extraction.describe_image",
            return_value="page text",
        ):
            with pytest.raises(ExtractionError, match="page cap"):
                extract_document(pdf, "pdf")

    def test_empty_extraction_raises(self):
        with patch(
            "backend.services.extraction.describe_image",
            return_value="   ",
        ):
            with pytest.raises(ExtractionError, match="No text"):
                extract_document(_image_bytes("PNG"), "png")
