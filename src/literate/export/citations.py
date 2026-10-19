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

    Each entry's citation key ends with the paper id, so two papers that share an author and a
    year do not share a key. Special characters in field values are escaped.
    """
    entries = [_entry(paper) for paper in papers]
    if not entries:
        return ""
    return "\n\n".join(entries) + "\n"


def papers_to_csv(papers: Sequence[PaperRecord]) -> str:
    """CSV for ``papers``, in the order given, with a header row even when there are no papers.

    Authors are joined with ``"; "`` so a comma inside a name stays in one column. Fields that
    contain commas or quotes are quoted by the csv writer. Lines end in ``\\n``.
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

    The id is never truncated off, so the 50-character cap cannot make two keys the same.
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


def _entry(paper: PaperRecord) -> str:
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
    head = f"@{_entry_type(paper)}{{{citation_key(paper)},"
    if not fields:
        return head + "\n}"
    body = ",\n".join(f"    {name} = {{{_escape_bibtex(value)}}}" for name, value in fields)
    return f"{head}\n{body}\n}}"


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


def _csv_row(paper: PaperRecord) -> list[str]:
    return [
        paper.id,
        paper.title,
        "; ".join(_authors(paper)),
        "" if paper.year is None else str(paper.year),
        paper.venue or "",
        paper.doi or "",
        paper.url or "",
        paper.pdf_url or "",
        _external(paper, "isbn") or "",
        _external(paper, "pmid") or "",
        _external(paper, "arxiv", "arxiv_id") or "",
        paper.abstract or "",
        paper.source,
        paper.found_via,
        paper.file or "",
    ]
