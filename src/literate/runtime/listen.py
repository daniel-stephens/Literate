"""Listening to an agent's reply as it is written (#1088).

A caller that wants the reply text before the run ends (the chat's streaming route) wraps the run
in :func:`listening`. A runtime that can stream (the OpenAI runtime and its local subclass) then
streams its calls and reports the named field of its ``submit_output`` arguments as it grows, with
:func:`partial_field` reading it out of the incomplete JSON. Runtimes that cannot stream ignore it
and the caller gets the whole answer at the end, as before.

The listener is a context variable, not part of :class:`~literate.runtime.base.AgentTask`, so the
task (hashed for ``prompt_hash``) is unchanged; ``asgiref``'s ``sync_to_async`` and
``asyncio.to_thread`` carry it to the thread that runs the agent.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

__all__ = ["Listener", "current_listener", "listening", "partial_field"]


@dataclass(frozen=True)
class Listener:
    """Who hears the reply: ``field`` of the output, the text so far given to ``hear``."""

    field: str
    hear: Callable[[str], None]


_LISTENER: ContextVar[Listener | None] = ContextVar("literate_reply_listener", default=None)


def current_listener() -> Listener | None:
    """The listener set by the innermost :func:`listening`, or ``None``."""
    return _LISTENER.get()


@contextmanager
def listening(hear: Callable[[str], None], field: str = "reply") -> Iterator[None]:
    """Give ``hear`` the output's ``field`` as it grows, for runs inside the ``with`` block.

    ``hear`` is called with the whole text so far each time; a runtime that starts its answer again
    (a retry, a correction turn) starts again from the beginning, so the latest call is the truth.
    """
    token = _LISTENER.set(Listener(field=field, hear=hear))
    try:
        yield
    finally:
        _LISTENER.reset(token)


_ESCAPES = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}


def partial_field(arguments: str, field: str) -> str | None:
    """The string value of top-level ``field`` in ``arguments``, a JSON object still being written.

    Returns the text so far with escapes decoded, a half-written escape left out, or ``None`` while
    the field has not started (or is not a string). Good enough for showing text as it arrives: the
    finished arguments are parsed properly by the runtime.
    """
    match = re.search(r'"' + re.escape(field) + r'"\s*:\s*"', arguments)
    if match is None:
        return None
    out: list[str] = []
    i = match.end()
    n = len(arguments)
    while i < n:
        ch = arguments[i]
        if ch == '"':
            break
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        if i + 1 >= n:
            break  # a backslash with nothing after it yet
        code = arguments[i + 1]
        if code == "u":
            digits = arguments[i + 2 : i + 6]
            if len(digits) < 4:
                break  # \\u still being written
            try:
                value = int(digits, 16)
            except ValueError:
                break
            if 0xD800 <= value < 0xDC00:  # a surrogate pair: wait for its second half
                low = arguments[i + 6 : i + 12]
                if len(low) < 6:
                    break
                try:
                    low_value = int(low[2:], 16) if low.startswith("\\u") else -1
                except ValueError:
                    low_value = -1
                if 0xDC00 <= low_value < 0xE000:
                    out.append(chr(0x10000 + ((value - 0xD800) << 10) + (low_value - 0xDC00)))
                    i += 12
                    continue
            out.append(chr(value))
            i += 6
            continue
        out.append(_ESCAPES.get(code, code))
        i += 2
    return "".join(out)
