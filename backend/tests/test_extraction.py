"""Tests for shared document extraction and the local vision step."""
import io
import os
import zipfile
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


def _xlsx_with_formulas() -> bytes:
    """Spreadsheet with cached 0, False, blank text, and one uncached formula."""
    wb = Workbook()
    sheet = wb.active
    sheet.title = "Calc"
    sheet["A1"] = "Label"
    sheet["B1"] = "=1+1"
    sheet["C1"] = "=1-1"
    sheet["D1"] = "=1=0"
    sheet["E1"] = '=A1&""'
    sheet["F1"] = "=2+2"
    sheet["G1"] = "West"
    buf = io.BytesIO()
    wb.save(buf)
    data = buf.getvalue()
    xml = zipfile.ZipFile(io.BytesIO(data)).read("xl/worksheets/sheet1.xml").decode()
    xml = xml.replace("<f>1+1</f><v></v>", "<f>1+1</f>")
    xml = xml.replace("<f>1+1</f><v />", "<f>1+1</f>")
    xml = xml.replace("<f>1-1</f><v></v>", "<f>1-1</f><v>0</v>")
    xml = xml.replace("<f>1-1</f><v />", "<f>1-1</f><v>0</v>")
    xml = xml.replace(
        '<c r="D1"><f>1=0</f><v></v></c>',
        '<c r="D1" t="b"><f>1=0</f><v>0</v></c>',
    )
    xml = xml.replace(
        '<c r="D1"><f>1=0</f><v /></c>',
        '<c r="D1" t="b"><f>1=0</f><v>0</v></c>',
    )
    xml = xml.replace(
        '<c r="E1"><f>A1&amp;""</f><v></v></c>',
        '<c r="E1" t="str"><f>A1&amp;""</f><v></v></c>',
    )
    xml = xml.replace(
        '<c r="E1"><f>A1&amp;""</f><v /></c>',
        '<c r="E1" t="str"><f>A1&amp;""</f><v></v></c>',
    )
    xml = xml.replace("<f>2+2</f><v></v>", "<f>2+2</f><v>4</v>")
    xml = xml.replace("<f>2+2</f><v />", "<f>2+2</f><v>4</v>")
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w") as dest:
        for item in source.infolist():
            payload = source.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                payload = xml.encode()
            dest.writestr(item, payload)
    return out.getvalue()


def _replace_sheet_xml(data: bytes, xml: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(out, "w") as dest:
        for item in source.infolist():
            payload = source.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                payload = xml.encode()
            dest.writestr(item, payload)
    return out.getvalue()


def _xlsx_sparse() -> bytes:
    """Blank cells, a table starting at column C, shared formulas, and a data table."""
    from openpyxl.styles import Font

    wb = Workbook()
    sheet = wb.active
    sheet.title = "Sparse"
    sheet["A1"].font = Font(bold=True)
    sheet["C1"] = "Total"
    sheet["E1"] = "=C1*2"
    sheet["B3"] = "=A3+1"
    sheet["B4"] = "=A4+1"
    sheet["D6"] = "=1+1"
    sheet["D8"] = "=C8*2"
    sheet["D9"] = "=C9*2"
    buf = io.BytesIO()
    wb.save(buf)
    xml = zipfile.ZipFile(io.BytesIO(buf.getvalue())).read("xl/worksheets/sheet1.xml").decode()
    replacements = {
        '<c r="B3"><f>A3+1</f><v /></c>':
            '<c r="B3"><f t="shared" ref="B3:B4" si="0">A3+1</f></c>',
        '<c r="B3"><f>A3+1</f><v></v></c>':
            '<c r="B3"><f t="shared" ref="B3:B4" si="0">A3+1</f></c>',
        '<c r="B4"><f>A4+1</f><v /></c>':
            '<c r="B4"><f t="shared" si="0"/></c>',
        '<c r="B4"><f>A4+1</f><v></v></c>':
            '<c r="B4"><f t="shared" si="0"/></c>',
        '<c r="D6"><f>1+1</f><v /></c>':
            '<c r="D6"><f t="dataTable" ref="D6:D7" dt2D="1" dtr="1" r1="A1" r2="B1"/></c>',
        '<c r="D6"><f>1+1</f><v></v></c>':
            '<c r="D6"><f t="dataTable" ref="D6:D7" dt2D="1" dtr="1" r1="A1" r2="B1"/></c>',
        '<c r="D8"><f>C8*2</f><v /></c>':
            '<c r="D8"><f t="shared" si="1"/></c>',
        '<c r="D8"><f>C8*2</f><v></v></c>':
            '<c r="D8"><f t="shared" si="1"/></c>',
        '<c r="D9"><f>C9*2</f><v /></c>':
            '<c r="D9"><f t="shared" ref="D9:D9" si="1">C9*2</f></c>',
        '<c r="D9"><f>C9*2</f><v></v></c>':
            '<c r="D9"><f t="shared" ref="D9:D9" si="1">C9*2</f></c>',
    }
    for old, new in replacements.items():
        xml = xml.replace(old, new)
    xml = xml.replace("<f>C1*2</f><v />", "<f>C1*2</f>")
    xml = xml.replace("<f>C1*2</f><v></v>", "<f>C1*2</f>")
    return _replace_sheet_xml(buf.getvalue(), xml)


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

    def test_xlsx_keeps_cached_values_and_formula_text_without_evaluating(self):
        text = extract_document(_xlsx_with_formulas(), "xlsx")
        assert "Label\t=1+1\t0\tFalse\t\t4\tWest" in text
        assert "=1-1" not in text
        assert "=1=0" not in text
        assert "=2+2" not in text
        assert '=A1&""' not in text

    def test_xlsx_read_only_workbooks_close_when_reading_fails(self, monkeypatch):
        from openpyxl import load_workbook as real_load

        closed = []
        flags = []

        def tracking_load(*args, **kwargs):
            flags.append(kwargs.get("data_only"))
            assert kwargs.get("read_only") is True
            assert kwargs.get("keep_links") is False
            book = real_load(*args, **kwargs)
            original = book.close

            def close():
                closed.append(kwargs.get("data_only"))
                return original()

            book.close = close
            return book

        monkeypatch.setattr("openpyxl.load_workbook", tracking_load)
        calls = {"n": 0}

        def boom():
            calls["n"] += 1
            # Allow the initial check and the check before the formula load.
            if calls["n"] > 2:
                raise ExtractionError("timed out")

        monkeypatch.setattr(
            "backend.services.extraction.check_upload_deadline", boom
        )
        with pytest.raises(ExtractionError, match="timed out"):
            extract_document(_xlsx_with_formulas(), "xlsx")
        assert flags == [True, False]
        assert closed == [False, True]

    def test_xlsx_without_formulas_does_not_load_formula_workbook(self, monkeypatch):
        from openpyxl import load_workbook as real_load

        flags = []

        def tracking_load(*args, **kwargs):
            flags.append(kwargs.get("data_only"))
            assert kwargs.get("keep_links") is False
            return real_load(*args, **kwargs)

        monkeypatch.setattr("openpyxl.load_workbook", tracking_load)
        text = extract_document(_xlsx_bytes(), "xlsx")
        assert "West" in text
        assert flags == [True]

    def test_xlsx_pairs_sparse_cells_and_translates_shared_formulas(self):
        text = extract_document(_xlsx_sparse(), "xlsx")
        assert "\t\tTotal\t\t=C1*2" in text
        assert "\t=A3+1" in text
        assert "\t=A4+1" in text
        assert "\t\t\t[data table]" in text
        assert "DataTableFormula" not in text
        assert "\t\t\t[formula]" in text
        assert "=C9*2" in text
        assert "=C8*2" not in text
        assert "Total\t=C1*2" not in text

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


def _zip_bomb_bytes() -> bytes:
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b"\x00" * (2 * 1024 * 1024))
    return buf.getvalue()


def _png_with_size(width: int, height: int) -> bytes:
    import struct
    import zlib

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00"))
        + chunk(b"IEND", b"")
    )


def _pdf_with_user_unit(width: int, height: int, user_unit: float) -> bytes:
    objects = [
        b"1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n",
        b"2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\n",
        (
            "3 0 obj<< /Type /Page /Parent 2 0 R "
            f"/MediaBox [0 0 {width} {height}] "
            f"/CropBox [0 0 {width} {height}] "
            f"/UserUnit {user_unit} >>endobj\n"
        ).encode(),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref = len(out)
    out.extend(b"xref\n0 4\n0000000000 65535 f \n")
    for offset in offsets[1:]:
        out.extend(f"{offset:010d} 00000 n \n".encode())
    out.extend(
        f"trailer<< /Size 4 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(out)


def _animated_image(fmt: str, frames: int, size: int) -> bytes:
    images = [Image.new("RGB", (size, size), (index % 255, 0, 0)) for index in range(frames)]
    buf = io.BytesIO()
    save_kwargs = {
        "format": fmt,
        "save_all": True,
        "append_images": images[1:],
        "duration": 40,
        "loop": 0,
    }
    if fmt == "WEBP":
        save_kwargs["lossless"] = True
    images[0].save(buf, **save_kwargs)
    return buf.getvalue()


def _huge_pdf_page() -> bytes:
    return b"""%PDF-1.4
1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj
2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj
3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 20000 20000] /CropBox [0 0 20000 20000] >>endobj
xref
0 4
0000000000 65535 f
0000000009 00000 n
0000000058 00000 n
0000000115 00000 n
trailer<< /Size 4 /Root 1 0 R >>
startxref
196
%%EOF
"""


class TestExtractionLimits:
    def test_zip_bomb_docx_is_rejected(self):
        with pytest.raises(ExtractionError, match="compression ratio|100 MB|too many"):
            extract_document(_zip_bomb_bytes(), "docx", "bomb.docx")

    def test_oversized_pdf_page_is_rejected(self):
        with patch("backend.services.extraction.describe_image") as mock_vision:
            with pytest.raises(ExtractionError, match="too large"):
                extract_document(_huge_pdf_page(), "pdf", "huge.pdf")
        mock_vision.assert_not_called()

    def test_oversized_png_is_rejected(self):
        with patch("backend.services.extraction.describe_image") as mock_vision:
            with pytest.raises(ExtractionError, match="too large"):
                extract_document(_png_with_size(20000, 20000), "png", "huge.png")
        mock_vision.assert_not_called()

    def test_user_unit_below_one_does_not_shrink_pdf_cap(self):
        # 4000 pt * scale 2 = 8000 px; 8000^2 is over 40 MP.
        # UserUnit 0.1 would shrink the old estimate under the cap.
        from pypdf import PdfReader
        import pypdfium2 as pdfium

        from backend.services.extraction import _pdf_page_points

        pdf = _pdf_with_user_unit(4000, 4000, 0.1)
        reader = PdfReader(io.BytesIO(pdf))
        document = pdfium.PdfDocument(pdf)
        try:
            width, height = _pdf_page_points(document[0], reader.pages[0])
        finally:
            document.close()
        assert width == 4000
        assert height == 4000
        with patch("backend.services.extraction.describe_image") as mock_vision:
            with pytest.raises(ExtractionError, match="too large"):
                extract_document(pdf, "pdf", "unit.pdf")
        mock_vision.assert_not_called()

    def test_animated_gif_frame_budget_is_rejected(self):
        # 12 frames * 2000 * 2000 = 48 MP, while one frame is under 40 MP.
        payload = _animated_image("GIF", frames=12, size=2000)
        with patch("backend.services.extraction.describe_image") as mock_vision:
            with pytest.raises(ExtractionError, match="too large"):
                extract_document(payload, "gif", "anim.gif")
        mock_vision.assert_not_called()

    def test_animated_webp_frame_budget_is_rejected(self):
        payload = _animated_image("WEBP", frames=12, size=2500)
        with patch("backend.services.extraction.describe_image") as mock_vision:
            with pytest.raises(ExtractionError, match="too large"):
                extract_document(payload, "webp", "anim.webp")
        mock_vision.assert_not_called()

    def test_pdf_stops_when_upload_deadline_has_passed(self):
        from backend.services.extraction import (
            begin_upload_deadline,
            end_upload_deadline,
        )

        token = begin_upload_deadline(0)
        try:
            with pytest.raises(ExtractionError, match="timed out"):
                extract_document(
                    _pdf_with_pages(["Enough selectable text on this page."]),
                    "pdf",
                    "late.pdf",
                )
        finally:
            end_upload_deadline(token)

    def test_magic_mismatch_is_rejected(self):
        with pytest.raises(ExtractionError, match="does not match"):
            extract_document(b"%PDF-1.4 fake", "png", "shot.png")

    def test_library_errors_are_not_returned_raw(self):
        import zipfile

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("readme.txt", "not a document")
        with pytest.raises(ExtractionError, match="Failed to extract text") as caught:
            extract_document(buf.getvalue(), "docx", "bad.docx")
        assert "Traceback" not in str(caught.value)
        assert "BadZipFile" not in str(caught.value)
