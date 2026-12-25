"""A file streamed as a response (#507): the one response class and chunk reader that the upload
and report downloads share.

The body is an async iterator that reads the file off the event loop's thread, so the ASGI server
streams it without reading it whole.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Generator
from typing import BinaryIO

from asgiref.sync import sync_to_async
from django.http import StreamingHttpResponse

from literate.api.context import FILE_CHUNK_BYTES, file_chunks


async def off_loop_chunks(chunks: Generator[bytes]) -> AsyncIterator[bytes]:
    """``chunks`` read off the event loop's thread, so a response streams them without reading
    them whole; closing this closes them (and so the file)."""

    def take() -> bytes | None:
        return next(chunks, None)

    try:
        while (chunk := await sync_to_async(take, thread_sensitive=False)()) is not None:
            yield chunk
    finally:
        chunks.close()


class FileStream(StreamingHttpResponse):
    """An opened file streamed with the given headers and media type (an inline PDF, a report
    download).

    The file is closed when its chunks run out, when the server closes the stream early (a
    disconnect), and again when Django closes the response (closing twice is harmless)."""

    def __init__(
        self,
        handle: BinaryIO,
        headers: dict[str, str],
        media_type: str,
        chunk_bytes: int = FILE_CHUNK_BYTES,
    ) -> None:
        self._handle = handle
        super().__init__(
            off_loop_chunks(file_chunks(handle, chunk_bytes)),
            content_type=media_type,
            headers=headers,
        )

    def close(self) -> None:
        """Close the file, then the response."""
        try:
            self._handle.close()
        finally:
            super().close()
