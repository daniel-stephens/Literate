"""The helpers the route groups share (#507): the one NUL check and the one chunk reader."""

from __future__ import annotations

import io

import pytest
from pydantic import BaseModel

from literate.api.context import FILE_CHUNK_BYTES, InputError, file_chunks, refuse_nul


class _Body(BaseModel):
    text: str
    rows: list[dict[str, str]] = []


def test_refuse_nul_reads_a_body_rows_and_a_text_and_names_what_it_refused() -> None:
    refuse_nul(_Body(text="fine", rows=[{"a": "b"}]))
    refuse_nul([{"a": "b"}], "an answer")
    refuse_nul("fine", "a message")
    with pytest.raises(InputError, match="^the request contains a NUL character"):
        refuse_nul(_Body(text="fine", rows=[{"a": "b\x00"}]))
    with pytest.raises(InputError, match="^an answer contains a NUL character"):
        refuse_nul([{"a": "\x00"}], "an answer")
    with pytest.raises(InputError, match="^a message contains a NUL character, which cannot be"):
        refuse_nul("a\x00b", "a message")


def test_file_chunks_reads_by_size_and_closes_the_file() -> None:
    handle = io.BytesIO(b"x" * (FILE_CHUNK_BYTES + 5))
    assert [len(c) for c in file_chunks(handle)] == [FILE_CHUNK_BYTES, 5]
    assert handle.closed
    small = io.BytesIO(b"abcdefg")
    assert list(file_chunks(small, 3)) == [b"abc", b"def", b"g"]
    early = io.BytesIO(b"abcdefg")
    stream = file_chunks(early, 3)
    next(stream)
    stream.close()  # a client that disconnects part way
    assert early.closed
