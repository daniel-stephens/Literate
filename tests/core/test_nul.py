"""The NUL helpers (decisions/478.md)."""

from literate.core.nul import contains_nul, strip_nul


def test_strip_nul() -> None:
    assert strip_nul("a\x00b\x00") == "ab" and strip_nul("plain") == "plain"


def test_contains_nul_looks_inside_json() -> None:
    assert contains_nul("a\x00")
    assert contains_nul({"k": ["x", {"deep": "\x00"}]})
    assert contains_nul({"k\x00": 1})
    assert contains_nul(("a", "b\x00"))
    assert not contains_nul({"k": ["x", 1, None, 2.5, True]})
    assert not contains_nul(b"\x00")  # bytes are kept on the volume, never in a column
