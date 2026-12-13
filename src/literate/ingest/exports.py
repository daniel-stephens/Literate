"""Parse a bibliographic database's export file into paper records (backlog H8-2).

A person who runs a search themselves imports what the database exported. Four formats cover the
databases a computing review searches:

- **RIS** (Scopus, Web of Science, IEEE Xplore, most others): ``TY  - JOUR`` opens a record,
  ``ER  -`` closes it; a line without a tag continues the previous field (Research Information
  Systems' RIS format specification; the tags each vendor fills differ, so several are read).
- **MEDLINE** (``.nbib``, PubMed's "Citation manager" export): ``TAG - value`` with the tag padded
  to four characters, continuation lines indented by six spaces, records separated by a blank line
  (NLM, "MEDLINE/PubMed Data Element (Field) Descriptions").
- **BibTeX** (ACM Digital Library and others): ``@type{key, field = {value}, ...}``; ``@string``,
  ``@preamble`` and ``@comment`` entries are skipped.
- **CSV** (Scopus, IEEE Xplore, PubMed): a header row; the title, author, year, DOI, abstract and
  venue columns are found by their header names.

Each parser reads title, authors, year, DOI, abstract and venue. A file that cannot be read, holds
no record, or has a record without a title is refused with :class:`ExportError`, which names the
record; nothing is returned for part of a file. Only the standard library is used.
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Literal

ExportFormat = Literal["ris", "nbib", "bibtex", "csv"]
FORMATS: tuple[ExportFormat, ...] = ("ris", "nbib", "bibtex", "csv")
EXTENSIONS: dict[str, ExportFormat] = {
    ".ris": "ris",
    ".nbib": "nbib",
    ".bib": "bibtex",
    ".bibtex": "bibtex",
    ".csv": "csv",
}
"""File extensions and the format each means; any other is sniffed (:func:`detect_format`)."""


class ExportError(ValueError):
    """The file is not a readable export; the message says why and which record."""


@dataclass(frozen=True)
class ExportRecord:
    """One record of an export file, as the database gave it."""

    title: str
    authors: tuple[str, ...] = ()
    year: int | None = None
    doi: str | None = None
    abstract: str | None = None
    venue: str | None = None
    external_ids: dict[str, str] = field(default_factory=dict)
    """Identifiers the database gave the record, e.g. ``pmid`` or ``wos``."""


def detect_format(name: str, text: str) -> ExportFormat:
    """The format of the export ``name``: from its extension, else from its first lines.

    Raises:
        ExportError: neither the extension nor the content says which format it is.
    """
    by_extension = EXTENSIONS.get(PurePath(name).suffix.casefold())
    if by_extension:
        return by_extension
    head = text.lstrip()[:2000]
    if re.match(r"TY {2}- ", head):
        return "ris"
    if re.match(r"PMID- ", head):
        return "nbib"
    if head.startswith("@"):
        return "bibtex"
    if "," in head.split("\n", 1)[0]:
        return "csv"
    raise ExportError(f"{name}: not a RIS, MEDLINE (.nbib), BibTeX or CSV export")


def decode(data: bytes, name: str) -> str:
    """The export's text: UTF-8 (a byte-order mark is dropped), else Windows-1252.

    Raises:
        ExportError: the file is empty.
    """
    if not data.strip():
        raise ExportError(f"{name}: the file is empty")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")  # older exports; never fails silently below
    return text.replace("\r\n", "\n").replace("\r", "\n")


def parse_export(name: str, data: bytes, fmt: ExportFormat | None = None) -> list[ExportRecord]:
    """The records of the export file ``name``, in file order.

    Raises:
        ExportError: the file is empty, not in a known format, malformed, holds no record, or has
            a record without a title.
    """
    text = decode(data, name)
    chosen = fmt or detect_format(name, text)
    parser = {"ris": parse_ris, "nbib": parse_nbib, "bibtex": parse_bibtex, "csv": parse_csv}[
        chosen
    ]
    try:
        records = parser(text)
    except ExportError as exc:
        raise ExportError(f"{name}: {exc}") from exc
    if not records:
        raise ExportError(f"{name}: no records found in this {chosen} file")
    return records


# ---- shared --------------------------------------------------------------------------------------

_YEAR = re.compile(r"\b(1[5-9]\d\d|2\d\d\d)\b")
_DOI = re.compile(r"10\.\d{4,9}/\S+")


def _year(value: str | None) -> int | None:
    match = _YEAR.search(value or "")
    return int(match.group(1)) if match else None


def _doi(value: str | None) -> str | None:
    match = _DOI.search(value or "")
    return match.group(0).rstrip(".,;") if match else None


def _clean(value: str | None) -> str | None:
    text = " ".join((value or "").split())
    return text or None


def _record(
    number: int,
    title: str | None,
    authors: list[str],
    year: int | None,
    doi: str | None,
    abstract: str | None,
    venue: str | None,
    ids: dict[str, str] | None = None,
) -> ExportRecord:
    clean_title = _clean(title)
    if not clean_title:
        raise ExportError(f"record {number} has no title")
    return ExportRecord(
        title=clean_title.rstrip("."),  # MEDLINE ends every title with a full stop
        authors=tuple(a for a in (_clean(x) for x in authors) if a),
        year=year,
        doi=_clean(doi),
        abstract=_clean(abstract),
        venue=_clean(venue),
        external_ids=ids or {},
    )


def _first(fields: dict[str, list[str]], *tags: str) -> str | None:
    for tag in tags:
        for value in fields.get(tag, []):
            if value.strip():
                return value
    return None


# ---- RIS -----------------------------------------------------------------------------------------

_RIS_LINE = re.compile(r"^([A-Z][A-Z0-9])  -(?: (.*))?$")


def parse_ris(text: str) -> list[ExportRecord]:
    """Records of a RIS file (``TY`` ... ``ER``).

    Raises:
        ExportError: a field outside a record, a record not closed by ``ER``, or one without a
            title.
    """
    records: list[ExportRecord] = []
    fields: dict[str, list[str]] | None = None
    last: str | None = None
    for number, line in enumerate(text.split("\n"), start=1):
        match = _RIS_LINE.match(line.rstrip())
        if match is None:
            if not line.strip():
                continue
            if fields is None or last is None:
                raise ExportError(f"line {number} is not a RIS field: {line[:60]!r}")
            fields[last][-1] += " " + line.strip()  # a wrapped value (Web of Science abstracts)
            continue
        tag, value = match.group(1), (match.group(2) or "").strip()
        if tag == "TY":
            if fields is not None:
                raise ExportError(f"line {number}: a record starts before the last one ended (ER)")
            fields, last = {}, None
            continue
        if fields is None:
            raise ExportError(f"line {number}: field {tag} is outside a record (no TY before it)")
        if tag == "ER":
            records.append(_ris_record(len(records) + 1, fields))
            fields, last = None, None
            continue
        fields.setdefault(tag, []).append(value)
        last = tag
    if fields is not None:
        raise ExportError(f"record {len(records) + 1} is not closed (no ER line)")
    return records


def _ris_record(number: int, fields: dict[str, list[str]]) -> ExportRecord:
    ids: dict[str, str] = {}
    accession = _first(fields, "AN")
    if accession and accession.upper().startswith("WOS:"):
        ids["wos"] = accession[4:]
    return _record(
        number,
        _first(fields, "TI", "T1", "CT"),
        fields.get("AU", []) or fields.get("A1", []),
        _year(_first(fields, "PY", "Y1", "DA")),
        _doi(_first(fields, "DO")) or _doi(_first(fields, "UR", "L3")),
        _first(fields, "AB", "N2"),
        _first(fields, "T2", "JO", "JF", "BT", "J2", "JA", "T3"),
        ids,
    )


# ---- MEDLINE (.nbib) -----------------------------------------------------------------------------

_NBIB_LINE = re.compile(r"^([A-Z][A-Z0-9 ]{1,3})-(?: (.*))?$")


def parse_nbib(text: str) -> list[ExportRecord]:
    """Records of a PubMed MEDLINE file; each starts at ``PMID-``.

    Raises:
        ExportError: a line that is neither a field nor a continuation, or a record without a title.
    """
    blocks: list[dict[str, list[str]]] = []
    fields: dict[str, list[str]] | None = None
    last: str | None = None
    for number, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        if line.startswith("      ") and fields is not None and last is not None:
            fields[last][-1] += " " + line.strip()
            continue
        match = _NBIB_LINE.match(line)
        if match is None:
            raise ExportError(f"line {number} is not a MEDLINE field: {line[:60]!r}")
        tag, value = match.group(1).strip(), (match.group(2) or "").strip()
        if tag == "PMID":
            fields = {}
            blocks.append(fields)
        elif fields is None:
            raise ExportError(f"line {number}: field {tag} comes before the first PMID")
        fields.setdefault(tag, []).append(value)
        last = tag
    return [_nbib_record(n, f) for n, f in enumerate(blocks, start=1)]


def _nbib_record(number: int, fields: dict[str, list[str]]) -> ExportRecord:
    doi = next(
        (_doi(v) for v in fields.get("AID", []) + fields.get("LID", []) if v.endswith("[doi]")),
        None,
    )
    pmid = _first(fields, "PMID")
    return _record(
        number,
        _first(fields, "TI", "BTI"),
        fields.get("FAU", []) or fields.get("AU", []),
        _year(_first(fields, "DP")),
        doi,
        _first(fields, "AB"),
        _first(fields, "JT", "TA"),
        {"pmid": pmid} if pmid else {},
    )


# ---- BibTeX --------------------------------------------------------------------------------------

_SKIPPED_ENTRIES = {"string", "preamble", "comment"}
_LATEX_ACCENT = re.compile(
    r"\\[`'^\"~=.]\s*\{?\\?([A-Za-z])\}?"  # symbol accents: \'e, \'{e}
    r"|\\[uvHcdbk](?:\s+|\{)\\?([A-Za-z])\}?"  # letter accents need a brace or space: \c{c}
)
_ACCENTS = {
    "'": "\u0301",
    "`": "\u0300",
    "^": "\u0302",
    '"': "\u0308",
    "~": "\u0303",
    "c": "\u0327",
}


def parse_bibtex(text: str) -> list[ExportRecord]:
    """Records of a BibTeX file; ``@string``, ``@preamble`` and ``@comment`` are skipped.

    Raises:
        ExportError: an entry whose braces do not balance, a field without ``=``, or no title.
    """
    records: list[ExportRecord] = []
    position = 0
    while (at := text.find("@", position)) != -1:
        match = re.compile(r"@\s*([A-Za-z]+)\s*([{(])").match(text, at)
        if match is None:
            position = at + 1  # an @ outside an entry is a comment in BibTeX
            continue
        kind = match.group(1).casefold()
        close = "}" if match.group(2) == "{" else ")"
        end = _closing(text, match.end(), close)
        if end is None:
            raise ExportError(
                f"entry {len(records) + 1} (@{kind}) is not closed: braces do not balance"
            )
        body = text[match.end() : end]
        position = end + 1
        if kind in _SKIPPED_ENTRIES:
            continue
        fields = _bibtex_fields(body, len(records) + 1)
        records.append(
            _record(
                len(records) + 1,
                _latex(fields.get("title")),
                [
                    _latex(a) or ""
                    for a in re.split(r"\s+and\s+", fields.get("author", ""))
                    if a.strip()
                ],
                _year(fields.get("year")),
                _doi(fields.get("doi")) or _doi(fields.get("url")),
                _latex(fields.get("abstract")),
                _latex(fields.get("journal") or fields.get("booktitle")),
            )
        )
    return records


def _closing(text: str, start: int, close: str) -> int | None:
    """Index of the ``close`` that ends the entry body starting at ``start``."""
    depth = 0
    for index in range(start, len(text)):
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            if depth == 0 and close == "}":
                return index
            depth -= 1
            if depth < 0:
                return None
        elif char == close and depth == 0:
            return index
    return None


def _bibtex_fields(body: str, number: int) -> dict[str, str]:
    """The ``name = value`` fields after the citation key, names case-folded."""
    comma = body.find(",")
    rest = body[comma + 1 :] if comma != -1 else ""
    fields: dict[str, str] = {}
    index = 0
    while index < len(rest):
        if rest[index] in " \t\n,":
            index += 1
            continue
        equals = rest.find("=", index)
        if equals == -1:
            raise ExportError(f"entry {number}: {rest[index : index + 40].strip()!r} has no '='")
        name = rest[index:equals].strip().casefold()
        value, index = _bibtex_value(rest, equals + 1, number)
        fields[name] = value
    return fields


def _bibtex_value(text: str, index: int, number: int) -> tuple[str, int]:
    """A field value (braced, quoted, a number or a macro, joined by ``#``) and where it ends."""
    parts: list[str] = []
    while True:
        while index < len(text) and text[index] in " \t\n":
            index += 1
        if index >= len(text):
            break
        char = text[index]
        if char == "{":
            end = _closing(text, index + 1, "}")
            if end is None:
                raise ExportError(f"entry {number}: a field's braces do not balance")
            parts.append(text[index + 1 : end])
            index = end + 1
        elif char == '"':
            end = index + 1
            depth = 0
            while end < len(text) and not (text[end] == '"' and depth == 0):
                depth += {"{": 1, "}": -1}.get(text[end], 0)
                end += 1
            if end >= len(text):
                raise ExportError(f"entry {number}: a quoted field is not closed")
            parts.append(text[index + 1 : end])
            index = end + 1
        else:
            match = re.compile(r"[^\s,#}]+").match(text, index)
            parts.append(match.group(0) if match else "")
            index = match.end() if match else index + 1
        while index < len(text) and text[index] in " \t\n":
            index += 1
        if index < len(text) and text[index] == "#":
            index += 1
            continue
        break
    return "".join(parts), index


def _latex(value: str | None) -> str | None:
    """``value`` without braces and the common LaTeX accents, escapes and markup."""
    if value is None:
        return None
    text = _LATEX_ACCENT.sub(
        lambda m: unicodedata.normalize(
            "NFC", (m.group(1) or m.group(2)) + _ACCENTS.get(m.group(0)[1], "")
        ),
        value,
    )
    text = re.sub(r"\\(?:emph|textit|textbf|textsc|mathrm|text)\s*\{([^{}]*)\}", r"\1", text)
    text = re.sub(r"\\([&%$#_{}])", r"\1", text)
    text = text.replace("--", "\u2013").replace("{", "").replace("}", "")
    return _clean(text)


# ---- CSV -----------------------------------------------------------------------------------------

_COLUMNS: dict[str, tuple[str, ...]] = {
    "title": ("title", "document title", "article title"),
    "authors": ("authors", "author", "author full names"),
    "year": ("year", "publication year", "pubyear"),
    "doi": ("doi",),
    "abstract": ("abstract",),
    "venue": ("source title", "publication title", "journal/book", "journal"),
    "pmid": ("pmid",),
}
"""Header names per field, by preference: Scopus, IEEE Xplore and PubMed CSV exports."""


def parse_csv(text: str) -> list[ExportRecord]:
    """Records of a CSV export with a header row (comma or tab separated).

    Raises:
        ExportError: no title column, a row longer than the header, or a row without a title.
    """
    first = text.split("\n", 1)[0]
    delimiter = "\t" if first.count("\t") > first.count(",") else ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    try:
        header = [h.strip().casefold() for h in next(reader)]
    except StopIteration:
        return []
    columns: dict[str, int] = {}
    for key, names in _COLUMNS.items():
        for name in names:
            if name in header:
                columns[key] = header.index(name)
                break
    if "title" not in columns:
        raise ExportError("no title column in the CSV header")
    records: list[ExportRecord] = []
    try:
        rows = list(reader)
    except csv.Error as exc:
        raise ExportError(f"the CSV cannot be read: {exc}") from exc
    for row in rows:
        if not any(cell.strip() for cell in row):
            continue
        number = len(records) + 1
        if len(row) > len(header):
            raise ExportError(f"row {number} has {len(row)} cells; the header has {len(header)}")

        def cell(key: str, row: list[str] = row) -> str | None:
            at = columns.get(key)
            return row[at] if at is not None and at < len(row) else None

        pmid = _clean(cell("pmid"))
        records.append(
            _record(
                number,
                cell("title"),
                _split_authors(cell("authors") or ""),
                _year(cell("year")),
                _doi(cell("doi")),
                cell("abstract"),
                cell("venue"),
                {"pmid": pmid} if pmid else {},
            )
        )
    return records


def _split_authors(value: str) -> list[str]:
    """Authors of one CSV cell: ``;``-separated (Scopus, IEEE), else ``,``-separated (PubMed)."""
    parts = value.split(";") if ";" in value else value.split(",")
    return [re.sub(r"\s*\(\d+\)$", "", p).strip().rstrip(".") for p in parts if p.strip()]
