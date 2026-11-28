"""Mask SSN / ITIN / EIN shaped numbers (chat context, chunk viewer, document search).

Last four digits stay visible. Covers dashes, en/em dashes and other Unicode hyphens, dots,
spaces, underscores, slashes, no separator at all, a number split across a line (including
CRLF-CRLF), fullwidth digits, zero-width characters, and a number glued to letters. Dates
(2026-11-20), dollar amounts and 4-digit years are not touched.
"""
from __future__ import annotations

import re
import unicodedata

_SEP = r"[ \t\r\n._/\-\u2010-\u2015\u2212]{0,8}"
# 9 digits as 3-2-4 with optional separators (SSN, ITIN); not part of a longer digit run.
_SSN = re.compile(rf"(?<!\d)(\d{{3}}){_SEP}(\d{{2}}){_SEP}(\d{{4}})(?!\d)")
# EIN: 2-7 with a required separator (a bare 9-digit run is handled as an SSN above).
_EIN_SEP = r"[ \t\r\n._/\-\u2010-\u2015\u2212]{1,8}"
_EIN = re.compile(rf"(?<!\d)(\d{{2}}){_EIN_SEP}(\d{{3}})(\d{{4}})(?!\d)")


def _ascii(digits: str) -> str:
    return "".join(str(unicodedata.digit(ch)) for ch in digits)


def mask_ids(text: str | None) -> str:
    if not text:
        return text or ""
    # Drop format characters (zero-width, bidi) so a split inside a group still matches.
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    text = _SSN.sub(lambda m: "***-**-" + _ascii(m.group(3)), text)
    return _EIN.sub(lambda m: "**-***" + _ascii(m.group(3)), text)
