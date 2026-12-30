"""Shared local extraction for vault uploads and chat attachments.

Office files and text PDFs are read with existing libraries. Images and
low-text PDF pages are rendered locally and sent to the vision model, which
returns a text description that then follows the normal chunking pipeline.
"""
from __future__ import annotations

import csv
import io
import logging

from backend.services.vision_service import VisionError, describe_image, vision_settings

logger = logging.getLogger(__name__)

LOW_TEXT_CHARS = 40
IMAGE_TYPES = {"png", "jpeg", "jpg", "webp", "gif"}


class ExtractionError(ValueError):
    """Document text could not be extracted; message is safe to show users."""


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
        text = _extract_by_type(content, kind)
    except ExtractionError:
        raise
    except VisionError as exc:
        raise ExtractionError(str(exc)) from exc
    except Exception as exc:
        logger.error("Failed to extract text from %s: %s", label, exc)
        raise ExtractionError(f"Failed to extract text from {label}: {exc}") from exc

    if not (text or "").strip():
        raise ExtractionError("No text could be extracted from the document")
    return text.strip()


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
        try:
            return content.decode("latin-1")
        except Exception as exc:
            raise ExtractionError(f"Failed to decode text file: {exc}") from exc


def _csv_as_text(content: bytes) -> str:
    text = _decode_text(content)
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise ExtractionError("CSV file is empty")
    return "\n".join(",".join(row) for row in rows)


def _extract_docx(content: bytes) -> str:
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
    return "\n\n".join(part for part in parts if part.strip())


def _table_as_text(table) -> str:
    rows = []
    for row in table.rows:
        cells = [cell.text.strip() for cell in row.cells]
        rows.append(" | ".join(cells))
    return "\n".join(rows)


def _extract_xlsx(content: bytes) -> str:
    from openpyxl import load_workbook

    workbook = load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    parts: list[str] = []
    try:
        for sheet in workbook.worksheets:
            parts.append(f"Sheet: {sheet.title}")
            for row in sheet.iter_rows(values_only=True):
                values = ["" if cell is None else str(cell) for cell in row]
                if any(value.strip() for value in values):
                    parts.append("\t".join(values))
    finally:
        workbook.close()
    return "\n".join(parts)


def _extract_pptx(content: bytes) -> str:
    from pptx import Presentation

    presentation = Presentation(io.BytesIO(content))
    parts: list[str] = []
    for index, slide in enumerate(presentation.slides, start=1):
        parts.append(f"Slide {index}")
        for shape in slide.shapes:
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
    return "\n\n".join(parts)


def _extract_pdf(content: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(content))
    page_texts: list[str] = []
    vision_pages: list[int] = []
    for index, page in enumerate(reader.pages):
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

    rendered = _render_pdf_pages(content, vision_pages) if vision_pages else {}
    parts: list[str] = []
    for index, text in enumerate(page_texts):
        if index in rendered:
            vision_text = _vision_or_raise(rendered[index])
            block = f"Page {index + 1} (vision):\n{vision_text}"
            if text:
                block = f"Page {index + 1}:\n{text}\n\n{block}"
            parts.append(block)
        elif text:
            parts.append(f"Page {index + 1}:\n{text}" if len(page_texts) > 1 else text)
    return "\n\n".join(parts)


def _render_pdf_pages(content: bytes, page_indexes: list[int]) -> dict[int, bytes]:
    import pypdfium2 as pdfium

    document = pdfium.PdfDocument(content)
    rendered: dict[int, bytes] = {}
    try:
        for index in page_indexes:
            page = document[index]
            bitmap = page.render(scale=2)
            image = bitmap.to_pil()
            buf = io.BytesIO()
            image.save(buf, format="PNG")
            rendered[index] = buf.getvalue()
    finally:
        document.close()
    return rendered


def _extract_image(content: bytes, kind: str) -> str:
    png_bytes = _image_to_png(content, kind)
    return _vision_or_raise(png_bytes)


def _image_to_png(content: bytes, kind: str) -> bytes:
    from PIL import Image

    image = Image.open(io.BytesIO(content))
    if kind == "gif":
        image.seek(0)
    if image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    elif image.mode == "L":
        image = image.convert("RGB")
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def _vision_or_raise(png_bytes: bytes) -> str:
    try:
        text = describe_image(png_bytes)
    except VisionError as exc:
        raise ExtractionError(str(exc)) from exc
    if not (text or "").strip():
        raise ExtractionError("No text could be extracted from the document")
    return text.strip()
