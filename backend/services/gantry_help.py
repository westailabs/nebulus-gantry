"""Load the user-facing Gantry help doc and the short About block.

The Markdown file is the single source of truth. The chat prompt uses only
the marked About section so the local model stays within a small context
budget.
"""
from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path

from backend.version import APP_VERSION

logger = logging.getLogger(__name__)

ABOUT_TOKEN_CAP = 400
ABOUT_START = "<!-- gantry-about:start -->"
ABOUT_END = "<!-- gantry-about:end -->"
_VERSION_PLACEHOLDER = "{{version}}"


def estimate_tokens(text: str) -> int:
    """Return a conservative token estimate (about four characters each)."""
    if not text:
        return 0
    return (len(text) + 3) // 4


def _candidate_help_paths() -> tuple[Path, ...]:
    here = Path(__file__).resolve()
    repo_or_app_root = here.parents[2]
    return (
        repo_or_app_root / "docs" / "help" / "gantry.md",
        Path("/app/docs/help/gantry.md"),
    )


def help_doc_path() -> Path:
    """Return the first existing help-doc path."""
    for path in _candidate_help_paths():
        if path.is_file():
            return path
    searched = ", ".join(str(path) for path in _candidate_help_paths())
    raise FileNotFoundError(f"Gantry help doc not found. Searched: {searched}")


@lru_cache(maxsize=1)
def help_doc_text() -> str:
    """Return the full user-facing help Markdown."""
    return help_doc_path().read_text(encoding="utf-8")


_clear_help_doc_text_cache = help_doc_text.cache_clear


def _extract_about_section(doc: str) -> str:
    start = doc.find(ABOUT_START)
    end = doc.find(ABOUT_END)
    if start < 0 or end < 0 or end <= start:
        raise ValueError("Help doc is missing the About Gantry markers")
    body = doc[start + len(ABOUT_START):end]
    return body.strip()


@lru_cache(maxsize=1)
def about_gantry_block() -> str:
    """Return the short About Gantry block loaded from the help doc."""
    section = _extract_about_section(help_doc_text())
    block = section.replace(_VERSION_PLACEHOLDER, APP_VERSION).strip()
    if not block:
        raise ValueError("About Gantry block is empty")
    tokens = estimate_tokens(block)
    if tokens > ABOUT_TOKEN_CAP:
        raise ValueError(
            f"About Gantry block is {tokens} tokens; cap is {ABOUT_TOKEN_CAP}"
        )
    return block


def clear_help_cache() -> None:
    """Drop cached help text. Used by tests that rewrite the doc."""
    _clear_help_doc_text_cache()
    about_gantry_block.cache_clear()


_HELP_LOAD_ERRORS = (OSError, ValueError, UnicodeDecodeError)


def optional_about_gantry_block() -> str | None:
    """Return the About block, or None when the help doc cannot be used.

    Chat keeps going with the persona prompt alone. Only expected load
    failures are swallowed so unexpected bugs still surface.
    """
    try:
        return about_gantry_block()
    except _HELP_LOAD_ERRORS as exc:
        logger.warning("Gantry help block unavailable: %s", exc)
        return None


def check_help_doc_at_startup() -> None:
    """Log a help-doc problem at process start without aborting startup."""
    try:
        about_gantry_block()
    except _HELP_LOAD_ERRORS as exc:
        logger.warning("Gantry help doc check failed at startup: %s", exc)
