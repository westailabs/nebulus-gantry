"""Mask SSN / ITIN / EIN shaped numbers (chat context, chunk viewer, document search).

Last four digits stay visible. After NFKC, a generic 9-digit rule allows up to two
separators of any kind between digits, covering Unicode spaces and irregular
groupings (4-4-1, 2-3-4, 3-3-3, 1-8, 4-5). Dates (2026-11-28), phones
(555-123-4567), dollar amounts, and ZIP+4 (65807-1234) are not touched.
"""
from __future__ import annotations

import re
import unicodedata

_SEP = r"[\s._/\-\u2010-\u2015\u2212]"
# 9 digits, at most two separators between each pair; not part of a longer run.
_NINE = re.compile(rf"(?<!\d)(\d(?:{_SEP}{{0,8}}\d){{8}})(?!\d)")


def _ascii(raw: str) -> str:
    return "".join(str(unicodedata.digit(ch)) for ch in raw if unicodedata.category(ch).startswith("N") or ch.isdigit())


def _groups(raw: str) -> list[int]:
    groups: list[int] = []
    n = 0
    for ch in raw:
        if ch.isdigit() or unicodedata.category(ch).startswith("N"):
            n += 1
        elif n:
            groups.append(n)
            n = 0
    if n:
        groups.append(n)
    return groups


def _mask_nine(m: re.Match) -> str:
    raw = m.group(1)
    groups = _groups(raw)
    if groups == [5, 4]:
        return raw  # US ZIP+4
    digits = _ascii(raw)
    last4 = digits[-4:]
    if groups == [2, 7]:
        return "**-***" + last4
    return "***-**-" + last4


def mask_ids(text: str | None) -> str:
    if not text:
        return text or ""
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    kept: list[str] = []
    for ch in text:
        cat = unicodedata.category(ch)
        if cat == "Cf":
            continue
        kept.append(" " if cat == "Zs" else ch)
    return _NINE.sub(_mask_nine, "".join(kept))
