"""Mask SSN / ITIN / EIN shaped numbers (demo mode: chat context, chunk viewer, document search).

Last four digits stay visible. Covers dashes, en/em dashes and other Unicode hyphens, dots,
spaces, no separator at all, a number split across a line, fullwidth digits, and a number
glued to letters. Dates (2026-11-20), dollar amounts and 4-digit years are not touched.
"""
from __future__ import annotations

import re
import unicodedata

_SEP = r"[ \t\r\n.\-\u2010-\u2015\u2212]{0,3}"
# 9 digits as 3-2-4 with optional separators (SSN, ITIN); not part of a longer digit run.
_SSN = re.compile(rf"(?<!\d)(\d{{3}}){_SEP}(\d{{2}}){_SEP}(\d{{4}})(?!\d)")
# EIN: 2-7 with a required separator (a bare 9-digit run is handled as an SSN above).
_EIN = re.compile(r"(?<!\d)(\d{2})[ \t.\-\u2010-\u2015\u2212]{1,2}(\d{3})(\d{4})(?!\d)")


def _ascii(digits: str) -> str:
    return "".join(str(unicodedata.digit(ch)) for ch in digits)


def mask_ids(text: str | None) -> str:
    if not text:
        return text or ""
    text = _SSN.sub(lambda m: "***-**-" + _ascii(m.group(3)), text)
    return _EIN.sub(lambda m: "**-***" + _ascii(m.group(3)), text)
