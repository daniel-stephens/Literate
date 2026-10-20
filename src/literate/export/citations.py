"""BibTeX and CSV export of paper records.

Ported from the prototype's ``documents/services/citation_export.py``
(``CitationExporter.export_bibtex`` and ``export_csv``). The prototype exported a Django
``Citation`` (one author string, plus volume, issue and pages). A ``PaperRecord`` has a list of
authors, a venue and ``external_ids``, and no volume or pages, so those are not invented.
"""

from __future__ import annotations

import csv
import re
from collections.abc import Sequence
from io import StringIO

from literate.core.models import PaperRecord
from literate.core.store import ProjectStore

BIBTEX_ARTIFACT = "references.bib"
CSV_ARTIFACT = "papers.csv"
CSV_COLUMNS = (
    "id",
    "title",
    "authors",
    "year",
    "venue",
    "doi",
    "url",
    "pdf_url",
    "isbn",
    "pmid",
    "arxiv_id",
    "abstract",
    "source",
    "found_via",
    "file",
)
_KEY_LIMIT = 50


def papers_to_bibtex(papers: Sequence[PaperRecord]) -> str:
    """BibTeX for ``papers``, in the order given. Empty input is an empty string.

    Text fields are TeX-escaped. ``doi``, ``url`` and ``eprint`` are left as written, with
    unbalanced braces removed so they cannot break the entry. A repeated citation key gets a
    trailing letter.
    """
    entries = [_entry(paper, key) for paper, key in zip(papers, _unique_keys(papers), strict=True)]
    if not entries:
        return ""
    return "\n\n".join(entries) + "\n"


def papers_to_csv(papers: Sequence[PaperRecord]) -> str:
    """CSV for ``papers``, in the order given, with a header row even when there are no papers.

    Authors are joined with ``"; "`` so a comma inside a name stays in one column. Fields that
    contain commas or quotes are quoted by the csv writer. A cell that starts with ``=``, ``+``,
    ``-``, ``@``, a tab or a carriage return is prefixed with ``'`` so a spreadsheet does not treat
    it as a formula. Lines end in ``\\n``.
    """
    buffer = StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for paper in papers:
        writer.writerow(_csv_row(paper))
    return buffer.getvalue()


def export_library(store: ProjectStore) -> tuple[str, str]:
    """Write ``references.bib`` and ``papers.csv`` for every paper in ``store``.

    Papers are read in store id order (sorted). Both files are replaced through the store, which
    is the only writer. Returns the BibTeX text and the CSV text.
    """
    papers = [store.read_paper(paper_id) for paper_id in store.list_papers()]
    bibtex = papers_to_bibtex(papers)
    table = papers_to_csv(papers)
    store.write_report_artifact(BIBTEX_ARTIFACT, bibtex)
    store.write_report_artifact(CSV_ARTIFACT, table)
    return bibtex, table


def citation_key(paper: PaperRecord) -> str:
    """A BibTeX key: author token, year, a short title token, then the paper id.

    Letters and digits of the id are kept in full when they fit in 50 characters; a longer id is
    cut to 50. Two ids that differ only by ``-`` or ``_`` can share this key.
    ``papers_to_bibtex`` then adds a letter so the entries stay distinct.
    """
    authors = _authors(paper)
    tokens: list[str] = []
    if authors:
        surname = authors[0].split(",")[0].split()[-1]
        tokens.append(surname)
    tokens.append(str(paper.year) if paper.year is not None else "NODATE")
    title = paper.title.strip()
    if title:
        tokens.append(title.split()[0][:5])
    stem = re.sub(r"[^A-Za-z0-9]", "", "".join(tokens))
    suffix = re.sub(r"[^A-Za-z0-9]", "", paper.id) or "ref"
    if len(suffix) >= _KEY_LIMIT:
        return suffix[:_KEY_LIMIT]
    room = _KEY_LIMIT - len(suffix)
    return stem[:room] + suffix


def citation_keys(papers: Sequence[PaperRecord]) -> dict[str, str]:
    """Each paper's BibTeX key by paper id, as :func:`papers_to_bibtex` writes them for ``papers``.

    Keys depend on the order (a repeat gets a letter), so pass the papers in the order they are
    exported: :func:`export_library` uses the store's sorted ids.
    """
    return {paper.id: key for paper, key in zip(papers, _unique_keys(papers), strict=True)}


def _unique_keys(papers: Sequence[PaperRecord]) -> list[str]:
    """``citation_key`` for each paper, with ``a``, ``b``, … appended to a repeat.

    The extra character replaces the end of a key that is already 50 characters, and the loop
    tries the next letter if that replacement is already taken.
    """
    used: set[str] = set()
    keys: list[str] = []
    for paper in papers:
        base = citation_key(paper)
        key = base
        n = 0
        while key in used:
            n += 1
            extra = chr(ord("a") + n - 1) if n <= 26 else str(n)
            key = base[: _KEY_LIMIT - len(extra)] + extra
        used.add(key)
        keys.append(key)
    return keys


def _authors(paper: PaperRecord) -> list[str]:
    return [author.strip() for author in paper.authors if author.strip()]


def _external(paper: PaperRecord, *keys: str) -> str | None:
    for key in keys:
        value = paper.external_ids.get(key, "").strip()
        if value:
            return value
    return None


def _entry_type(paper: PaperRecord) -> str:
    if paper.venue and paper.venue.strip():
        return "article"
    if _external(paper, "isbn"):
        return "book"
    return "misc"


def _entry(paper: PaperRecord, key: str) -> str:
    fields: list[tuple[str, str]] = []
    if paper.title.strip():
        fields.append(("title", paper.title))
    authors = _authors(paper)
    if authors:
        fields.append(("author", " and ".join(authors)))
    if paper.year is not None:
        fields.append(("year", str(paper.year)))
    if paper.venue and paper.venue.strip():
        fields.append(("journal", paper.venue))
    if paper.doi:
        fields.append(("doi", paper.doi))
    if paper.url:
        fields.append(("url", paper.url))
    isbn = _external(paper, "isbn")
    if isbn:
        fields.append(("isbn", isbn))
    pmid = _external(paper, "pmid")
    if pmid:
        fields.append(("pmid", pmid))
    arxiv = _external(paper, "arxiv", "arxiv_id")
    if arxiv:
        fields.append(("eprint", arxiv))
        fields.append(("archivePrefix", "arXiv"))
    if paper.abstract:
        fields.append(("abstract", paper.abstract))
    head = f"@{_entry_type(paper)}{{{key},"
    if not fields:
        return head + "\n}"
    body = ",\n".join(f"    {name} = {{{_field_text(name, value)}}}" for name, value in fields)
    return f"{head}\n{body}\n}}"


_VERBATIM_FIELDS = frozenset({"doi", "url", "eprint"})


_BIBTEX_ESCAPES = {
    "\\": r"\textbackslash{}",
    "{": r"\{",
    "}": r"\}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "^": r"\textasciicircum{}",
    "_": r"\_",
    "~": r"\textasciitilde{}",
}


def _escape_bibtex(text: str) -> str:
    """Escape BibTeX specials one character at a time.

    Replacements are not scanned again, so the braces in ``\\textbackslash{}`` stay literal. The
    prototype replaced the backslash first and then escaped those braces too.
    """
    return "".join(_BIBTEX_ESCAPES.get(char, char) for char in text)


def _field_text(name: str, value: str) -> str:
    """TeX-escape a field, except ``doi``, ``url`` and ``eprint``, which styles print verbatim.

    Those three are copied unchanged when their braces balance. An unbalanced brace is removed so
    it cannot swallow the rest of the entry.
    """
    if name not in _VERBATIM_FIELDS:
        return _escape_bibtex(value)
    if _braces_balanced(value):
        return value
    return value.replace("{", "").replace("}", "")


def _braces_balanced(text: str) -> bool:
    """True when every ``{`` in ``text`` has a matching ``}`` and none close early."""
    depth = 0
    for char in text:
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def _csv_row(paper: PaperRecord) -> list[str]:
    return [
        _csv_cell(paper.id),
        _csv_cell(paper.title),
        _csv_cell("; ".join(_authors(paper))),
        _csv_cell("" if paper.year is None else str(paper.year)),
        _csv_cell(paper.venue or ""),
        _csv_cell(paper.doi or ""),
        _csv_cell(paper.url or ""),
        _csv_cell(paper.pdf_url or ""),
        _csv_cell(_external(paper, "isbn") or ""),
        _csv_cell(_external(paper, "pmid") or ""),
        _csv_cell(_external(paper, "arxiv", "arxiv_id") or ""),
        _csv_cell(paper.abstract or ""),
        _csv_cell(paper.source),
        _csv_cell(paper.found_via),
        _csv_cell(paper.file or ""),
    ]


def _csv_cell(value: str) -> str:
    """Prefix a formula-like cell so a spreadsheet stores it as text."""
    if value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value
