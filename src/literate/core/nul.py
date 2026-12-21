"""The NUL character (U+0000): it carries no meaning in a paper or a document, and Postgres cannot
store it in text or JSON (decisions/478.md). Text is stripped of it where it enters the system (PDF
page text, attachment text); a store that cannot hold it refuses what still has one."""

from __future__ import annotations

NUL = "\x00"


def strip_nul(text: str) -> str:
    """``text`` without any NUL character."""
    return text.replace(NUL, "")


def contains_nul(value: object) -> bool:
    """Whether a string, or any key or string inside nested lists and dicts, holds a NUL."""
    if isinstance(value, str):
        return NUL in value
    if isinstance(value, dict):
        return any(contains_nul(k) or contains_nul(v) for k, v in value.items())
    if isinstance(value, list | tuple):
        return any(contains_nul(item) for item in value)
    return False
