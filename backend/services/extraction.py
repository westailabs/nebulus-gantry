"""Shared local extraction for vault uploads and chat attachments.

Office files and text PDFs are read with existing libraries. Images and
low-text PDF pages are rendered locally and sent to the vision model, which
returns a text description that then follows the normal chunking pipeline.
"""
from __future__ import annotations

import csv
import io
import logging
import math
import time
import zipfile
from contextvars import ContextVar

from backend.services.vision_service import VisionError, describe_image, vision_settings

logger = logging.getLogger(__name__)

LOW_TEXT_CHARS = 40
IMAGE_TYPES = {"png", "jpeg", "jpg", "webp", "gif"}
OFFICE_TYPES = {"docx", "xlsx", "pptx"}

MAX_ZIP_ENTRIES = 2000
MAX_ZIP_UNCOMPRESSED = 100 * 1024 * 1024
MAX_ZIP_RATIO = 200
MAX_EXTRACTED_CHARS = 1_000_000
MAX_PDF_PAGES = 200
MAX_RENDER_PIXELS = 40_000_000
MAX_PPTX_GROUP_DEPTH = 8
PDF_RENDER_SCALE = 2
ZIP_READ_CHUNK = 64 * 1024
_upload_deadline: ContextVar[float | None] = ContextVar(
    "upload_deadline", default=None
)

_PIL_FORMATS = {
    "png": "PNG",
    "jpeg": "JPEG",
    "jpg": "JPEG",
    "webp": "WEBP",
    "gif": "GIF",
}


class ExtractionError(ValueError):
    """Document text could not be extracted; message is safe to show users."""


def begin_upload_deadline(seconds: float):
    """Start a best-effort processing deadline for the current worker thread."""
    return _upload_deadline.set(time.monotonic() + max(0.0, float(seconds)))


def end_upload_deadline(token) -> None:
    """Clear the processing deadline started by ``begin_upload_deadline``."""
    _upload_deadline.reset(token)


def check_upload_deadline() -> None:
    """Stop between pages or vision calls once the upload budget is spent."""
    deadline = _upload_deadline.get()
    if deadline is not None and time.monotonic() >= deadline:
        raise ExtractionError(
            "Document processing timed out. Try a smaller file."
        )


def extract_document(content: bytes, content_type: str, filename: str = "") -> str:
    """Extract readable text from an uploaded file.

    Args:
        content: Raw file bytes.
        content_type: Normalized type such as ``pdf``, ``docx``, or ``png``.
        filename: Original filename, used only in error messages.

    Returns:
        Extracted text.

    Raises:
        ExtractionError: Unsupported type, empty result, or vision failure.
    """
    kind = (content_type or "").strip().lower()
    if kind == "jpg":
        kind = "jpeg"
    label = filename or kind or "file"
    try:
        assert_magic_bytes(content, kind)
        text = _extract_by_type(content, kind)
        text = _cap_extracted_text(text)
    except ExtractionError:
        raise
    except VisionError as exc:
        raise ExtractionError(str(exc)) from exc
    except Exception as exc:
        logger.error("Failed to extract text from %s: %s", label, type(exc).__name__)
        raise ExtractionError(f"Failed to extract text from {label}.") from exc

    if not (text or "").strip():
        raise ExtractionError("No text could be extracted from the document")
    return text.strip()


def assert_magic_bytes(content: bytes, kind: str) -> None:
    """Reject uploads whose bytes do not match the declared type."""
    kind = "jpeg" if kind == "jpg" else kind
    if kind in OFFICE_TYPES:
        if not content.startswith(b"PK"):
            raise ExtractionError("File content does not match the Office document type.")
        return
    if kind == "pdf":
        if not content.lstrip().startswith(b"%PDF"):
            raise ExtractionError("File content does not match the PDF type.")
        return
    if kind in IMAGE_TYPES:
        if not _image_magic_ok(content, kind):
            raise ExtractionError("File content does not match the image type.")
        return
    if kind in {"txt", "csv"}:
        if b"\x00" in content[:4096]:
            raise ExtractionError("Text files cannot contain binary data.")
        return
    raise ExtractionError(
        f"Unsupported file type: {kind or 'unknown'}. "
        "Allowed: PDF, DOCX, XLSX, PPTX, TXT, CSV, PNG, JPG, WEBP, GIF."
    )


def _image_magic_ok(content: bytes, kind: str) -> bool:
    if kind == "png":
        return content.startswith(b"\x89PNG\r\n\x1a\n")
    if kind == "jpeg":
        return content.startswith(b"\xff\xd8\xff")
    if kind == "gif":
        return content.startswith(b"GIF87a") or content.startswith(b"GIF89a")
    if kind == "webp":
        return len(content) >= 12 and content.startswith(b"RIFF") and content[8:12] == b"WEBP"
    return False


def _extract_by_type(content: bytes, kind: str) -> str:
    extractors = {
        "txt": _decode_text,
        "csv": _csv_as_text,
        "docx": _extract_docx,
        "xlsx": _extract_xlsx,
        "pptx": _extract_pptx,
        "pdf": _extract_pdf,
    }
    if kind in extractors:
        return extractors[kind](content)
    if kind in IMAGE_TYPES:
        return _extract_image(content, kind)
    raise ExtractionError(
        f"Unsupported file type: {kind or 'unknown'}. "
        "Allowed: PDF, DOCX, XLSX, PPTX, TXT, CSV, PNG, JPG, WEBP, GIF."
    )


def _decode_text(content: bytes) -> str:
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return content.decode("latin-1")


def _csv_as_text(content: bytes) -> str:
    text = _decode_text(content)
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise ExtractionError("CSV file is empty")
    return "\n".join(",".join(row) for row in rows)


def inspect_office_zip(content: bytes) -> None:
    """Reject Office zips that expand too far or contain too many parts."""
    if not content.startswith(b"PK"):
        raise ExtractionError("File content does not match the Office document type.")
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise ExtractionError("Office document is not a valid zip archive.") from exc
    with archive:
        entries = archive.infolist()
        if len(entries) > MAX_ZIP_ENTRIES:
            raise ExtractionError("Office document has too many internal files.")
        total = 0
        for info in entries:
            total += _read_zip_entry(archive, info, total)
            if total > MAX_ZIP_UNCOMPRESSED:
                raise ExtractionError(
                    "Office document expands beyond the 100 MB limit."
                )


def _read_zip_entry(archive: zipfile.ZipFile, info: zipfile.ZipInfo, total: int) -> int:
    if info.flag_bits & 0x1:
        raise ExtractionError("Encrypted Office documents are not supported.")
    read = 0
    compressed = info.compress_size
    try:
        with archive.open(info, "r") as handle:
            while True:
                chunk = handle.read(ZIP_READ_CHUNK)
                if not chunk:
                    break
                read += len(chunk)
                if total + read > MAX_ZIP_UNCOMPRESSED:
                    raise ExtractionError(
                        "Office document expands beyond the 100 MB limit."
                    )
                if compressed > 0 and (read / compressed) > MAX_ZIP_RATIO:
                    raise ExtractionError(
                        "Office document compression ratio is too high."
                    )
    except ExtractionError:
        raise
    except Exception as exc:
        logger.error("Failed to inspect Office zip entry: %s", type(exc).__name__)
        raise ExtractionError("Office document could not be read safely.") from exc
    if compressed == 0 and read > 0:
        raise ExtractionError("Office document compression ratio is too high.")
    return read


def _extract_docx(content: bytes) -> str:
    inspect_office_zip(content)
    from docx import Document as DocxDocument
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = DocxDocument(io.BytesIO(content))
    parts: list[str] = []
    for child in doc.element.body.iterchildren():
        if child.tag == qn("w:p"):
            para = Paragraph(child, doc)
            if para.text.strip():
                parts.append(para.text)
        elif child.tag == qn("w:tbl"):
            table = Table(child, doc)
            parts.append(_table_as_text(table))
        _cap_extracted_text("\n\n".join(parts))
    return "\n\n".join(part for part in parts if part.strip())


def _table_as_text(table) -> str:
    rows = []
    for row in table.rows:
        cells = [cell.text.strip() for cell in row.cells]
        rows.append(" | ".join(cells))
    return "\n".join(rows)


def _extract_xlsx(content: bytes) -> str:
    inspect_office_zip(content)
    _harden_xlsx_xml()
    check_upload_deadline()
    from openpyxl import load_workbook

    # data_only keeps stored results, including 0, False, and blank text.
    # The formula workbook is opened only when a worksheet contains a formula,
    # and formulas are never evaluated.
    cached_book = load_workbook(
        io.BytesIO(content),
        data_only=True,
        read_only=True,
        keep_links=False,
    )
    formula_book = None
    try:
        if _xlsx_has_formula(content):
            check_upload_deadline()
            formula_book = load_workbook(
                io.BytesIO(content),
                data_only=False,
                read_only=True,
                keep_links=False,
            )
        return _xlsx_text(cached_book, formula_book)
    finally:
        _close_workbook(formula_book)
        _close_workbook(cached_book)


def _xlsx_has_formula(content: bytes) -> bool:
    """Return True when a worksheet XML part contains a formula element."""
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        for name in archive.namelist():
            if not name.startswith("xl/worksheets/") or not name.endswith(".xml"):
                continue
            with archive.open(name) as handle:
                previous = b""
                while True:
                    chunk = handle.read(ZIP_READ_CHUNK)
                    if not chunk:
                        break
                    if _chunk_has_formula(previous + chunk):
                        return True
                    previous = chunk[-3:]
    return False


def _chunk_has_formula(data: bytes) -> bool:
    return b"<f>" in data or b"<f " in data or b"<f/>" in data


def _close_workbook(workbook) -> None:
    if workbook is None:
        return
    try:
        workbook.close()
    except Exception:
        logger.exception("Failed to close spreadsheet workbook")


def _xlsx_text(cached_book, formula_book) -> str:
    parts: list[str] = []
    chars = 0
    cached_sheets = list(cached_book.worksheets)
    formula_sheets = (
        list(formula_book.worksheets)
        if formula_book is not None
        else [None] * len(cached_sheets)
    )
    for cached_sheet, formula_sheet in zip(cached_sheets, formula_sheets):
        check_upload_deadline()
        parts.append(f"Sheet: {cached_sheet.title}")
        chars = _append_xlsx_rows(parts, chars, cached_sheet, formula_sheet)
    return "\n".join(parts)


def _positioned_cells(sheet):
    """Yield real cells keyed by spreadsheet position, skipping padding."""
    if sheet is None:
        return
    for row in sheet.iter_rows():
        check_upload_deadline()
        for cell in row:
            row_number = getattr(cell, "row", None)
            column = getattr(cell, "column", None)
            if row_number is None or column is None:
                continue
            yield (row_number, column), cell


def _append_xlsx_rows(parts: list[str], chars: int, cached_sheet, formula_sheet) -> int:
    cached_iter = _positioned_cells(cached_sheet)
    formula_iter = _positioned_cells(formula_sheet)
    cached = next(cached_iter, None)
    formula = next(formula_iter, None)
    current_row = None
    row_cells: dict[int, tuple] = {}
    while cached is not None or formula is not None:
        check_upload_deadline()
        kind, item = _next_positioned(cached, formula)
        (row_number, column), cell = item
        if kind == "cached":
            cached = next(cached_iter, None)
        else:
            formula = next(formula_iter, None)
        if current_row is None:
            current_row = row_number
        if row_number != current_row:
            chars = _append_xlsx_line(parts, chars, row_cells)
            row_cells = {}
            current_row = row_number
        pair = list(row_cells.get(column, (None, None)))
        pair[0 if kind == "cached" else 1] = cell
        row_cells[column] = (pair[0], pair[1])
    if row_cells:
        chars = _append_xlsx_line(parts, chars, row_cells)
    return chars


def _next_positioned(cached, formula):
    if formula is None or (cached is not None and cached[0] <= formula[0]):
        return "cached", cached
    return "formula", formula


def _append_xlsx_line(parts: list[str], chars: int, row_cells: dict[int, tuple]) -> int:
    if not row_cells:
        return chars
    last = max(row_cells)
    values = []
    for column in range(1, last + 1):
        cached_cell, formula_cell = row_cells.get(column, (None, None))
        values.append(_xlsx_cell_text(cached_cell, formula_cell))
    if not any(value.strip() for value in values):
        return chars
    line = "\t".join(values)
    chars += len(line)
    if chars > MAX_EXTRACTED_CHARS:
        raise ExtractionError("Extracted text exceeds the document size limit.")
    parts.append(line)
    return chars


_FORMULA_PLACEHOLDER = "[formula]"
_DATA_TABLE_PLACEHOLDER = "[data table]"


def _formula_text(cell) -> str | None:
    if cell is None:
        return None
    value = cell.value
    from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula

    if isinstance(value, DataTableFormula):
        return _DATA_TABLE_PLACEHOLDER
    if isinstance(value, ArrayFormula):
        return _array_formula_text(value, getattr(cell, "coordinate", None))
    if isinstance(value, str) and value.startswith("="):
        return value if value != "=" else _FORMULA_PLACEHOLDER
    return None


def _array_formula_text(value, coordinate: str | None) -> str:
    text = value.text if isinstance(value.text, str) else ""
    origin = (value.ref or "").split(":")[0] or None
    return _translate_formula(text, origin, coordinate)


def _translate_formula(text: str, origin: str | None, coordinate: str | None) -> str:
    if not text.startswith("=") or text == "=":
        return _FORMULA_PLACEHOLDER
    if not origin or not coordinate or origin == coordinate:
        return text
    from openpyxl.formula.translate import Translator, TranslatorError

    try:
        return Translator(text, origin).translate_formula(coordinate)
    except TranslatorError:
        return _FORMULA_PLACEHOLDER


def _cached_text(cell) -> str | None:
    """Return a stored cell result, or None when no cached value exists.

    ``0``, ``False``, and ``""`` are stored results. openpyxl reports a cached
    empty string as ``data_type == "str"`` with a missing value.
    """
    if cell is None:
        return None
    value = cell.value
    if value is None and getattr(cell, "data_type", None) == "str":
        return ""
    if value is None:
        return None
    return str(value)


def _xlsx_cell_text(cached_cell, formula_cell) -> str:
    cached = _cached_text(cached_cell)
    if cached is not None:
        return cached
    formula = _formula_text(formula_cell)
    if formula is not None:
        return formula
    return ""


def _harden_xlsx_xml() -> None:
    try:
        import defusedxml
        from defusedxml.common import DefusedXmlException  # noqa: F401
    except ImportError as exc:
        raise ExtractionError("Spreadsheet parsing is not available.") from exc
    defusedxml.defuse_stdlib()


def _extract_pptx(content: bytes) -> str:
    inspect_office_zip(content)
    from pptx import Presentation

    presentation = Presentation(io.BytesIO(content))
    parts: list[str] = []
    for index, slide in enumerate(presentation.slides, start=1):
        parts.append(f"Slide {index}")
        for shape in _walk_shapes(slide.shapes):
            if getattr(shape, "has_text_frame", False):
                text = shape.text_frame.text.strip()
                if text:
                    parts.append(text)
            if getattr(shape, "has_table", False):
                parts.append(_table_as_text(shape.table))
        notes_slide = getattr(slide, "notes_slide", None)
        if notes_slide is not None and notes_slide.notes_text_frame is not None:
            notes = notes_slide.notes_text_frame.text.strip()
            if notes:
                parts.append(f"Notes: {notes}")
        _cap_extracted_text("\n\n".join(parts))
    return "\n\n".join(parts)


def _walk_shapes(shapes, depth: int = 0):
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    if depth > MAX_PPTX_GROUP_DEPTH:
        raise ExtractionError("This presentation has groups nested too deeply.")
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _walk_shapes(shape.shapes, depth + 1)
        else:
            yield shape


def _extract_pdf(content: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(content))
    if len(reader.pages) > MAX_PDF_PAGES:
        raise ExtractionError(
            f"This PDF has {len(reader.pages)} pages, which exceeds the "
            f"{MAX_PDF_PAGES}-page limit."
        )
    page_texts: list[str] = []
    vision_pages: list[int] = []
    for index, page in enumerate(reader.pages):
        check_upload_deadline()
        text = (page.extract_text() or "").strip()
        page_texts.append(text)
        if len(text) < LOW_TEXT_CHARS:
            vision_pages.append(index)

    max_pages = vision_settings()["max_pages"]
    if len(vision_pages) > max_pages:
        raise ExtractionError(
            f"This PDF has {len(vision_pages)} scanned or low-text pages, "
            f"which exceeds the vision page cap of {max_pages}."
        )

    parts: list[str] = []
    for index, text in enumerate(page_texts):
        check_upload_deadline()
        if index in vision_pages:
            png_bytes = _render_pdf_page(content, index, reader.pages[index])
            vision_text = _vision_or_raise(png_bytes)
            block = f"Page {index + 1} (vision):\n{vision_text}"
            if text:
                block = f"Page {index + 1}:\n{text}\n\n{block}"
            parts.append(block)
        elif text:
            parts.append(f"Page {index + 1}:\n{text}" if len(page_texts) > 1 else text)
        _cap_extracted_text("\n\n".join(parts))
    return "\n\n".join(parts)


def _pdf_user_unit(page) -> float:
    raw = page.get("/UserUnit") if hasattr(page, "get") else None
    try:
        value = float(raw) if raw is not None else 1.0
    except (TypeError, ValueError):
        value = 1.0
    if not math.isfinite(value) or value <= 0:
        return 1.0
    return value


def _pdf_page_points(pdfium_page, pypdf_page) -> tuple[float, float]:
    crop = pdfium_page.get_cropbox()
    width = abs(float(crop[2]) - float(crop[0]))
    height = abs(float(crop[3]) - float(crop[1]))
    size_w, size_h = pdfium_page.get_size()
    width = max(width, float(size_w))
    height = max(height, float(size_h))
    # pdfium ignores UserUnit when rendering, so a value below 1 must not
    # shrink the pixel estimate. Values above 1 still enlarge it.
    unit = max(_pdf_user_unit(pypdf_page), 1.0)
    return width * unit, height * unit


def _render_pixels(width: float, height: float, scale: float) -> int:
    return max(1, math.ceil(width * scale)) * max(1, math.ceil(height * scale))


def _render_pdf_page(content: bytes, index: int, pypdf_page) -> bytes:
    import pypdfium2 as pdfium

    document = pdfium.PdfDocument(content)
    try:
        page = document[index]
        width, height = _pdf_page_points(page, pypdf_page)
        scale = float(PDF_RENDER_SCALE)
        pixels = _render_pixels(width, height, scale)
        if pixels > MAX_RENDER_PIXELS:
            raise ExtractionError(
                "This PDF page is too large to render safely."
            )
        bitmap = page.render(scale=scale)
        image = bitmap.to_pil()
        if image.size[0] * image.size[1] > MAX_RENDER_PIXELS:
            raise ExtractionError(
                "This PDF page is too large to render safely."
            )
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        return buf.getvalue()
    finally:
        document.close()


def _extract_image(content: bytes, kind: str) -> str:
    png_bytes = _image_to_png(content, kind)
    return _vision_or_raise(png_bytes)


def _image_to_png(content: bytes, kind: str) -> bytes:
    from PIL import Image, UnidentifiedImageError

    Image.MAX_IMAGE_PIXELS = MAX_RENDER_PIXELS
    try:
        image = Image.open(io.BytesIO(content))
    except Image.DecompressionBombError as exc:
        raise ExtractionError("This image is too large to read safely.") from exc
    except UnidentifiedImageError as exc:
        raise ExtractionError("File content does not match the image type.") from exc

    expected = _PIL_FORMATS.get(kind)
    if image.format not in {"PNG", "JPEG", "WEBP", "GIF"} or image.format != expected:
        raise ExtractionError("Only PNG, JPEG, WEBP, and GIF images are supported.")
    width, height = image.size
    n_frames = int(getattr(image, "n_frames", 1) or 1)
    if n_frames < 1:
        n_frames = 1
    # n_frames can be understated, so the budget uses the reported count and
    # decoding still keeps only the first frame.
    if width * height > MAX_RENDER_PIXELS or n_frames * width * height > MAX_RENDER_PIXELS:
        raise ExtractionError("This image is too large to read safely.")
    try:
        image.seek(0)
        frame = image.convert("RGB")
    except Image.DecompressionBombError as exc:
        raise ExtractionError("This image is too large to read safely.") from exc
    buf = io.BytesIO()
    frame.save(buf, format="PNG")
    return buf.getvalue()


def _vision_or_raise(png_bytes: bytes) -> str:
    check_upload_deadline()
    try:
        text = describe_image(png_bytes)
    except VisionError as exc:
        raise ExtractionError(str(exc)) from exc
    if not (text or "").strip():
        raise ExtractionError("No text could be extracted from the document")
    return text.strip()


def _cap_extracted_text(text: str) -> str:
    if len(text) > MAX_EXTRACTED_CHARS:
        raise ExtractionError("Extracted text exceeds the document size limit.")
    return text
