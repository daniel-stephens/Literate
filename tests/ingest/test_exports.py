"""Parsing database exports: RIS, MEDLINE (.nbib), BibTeX and CSV (H8-2, #382).

The fixtures in ``tests/fixtures/exports/`` follow each vendor's export layout (Scopus, Web of
Science and IEEE Xplore RIS; PubMed MEDLINE; ACM BibTeX; Scopus and IEEE Xplore CSV). Their papers,
people and venues are made up; every DOI uses ``10.5555``, Crossref's prefix for examples.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from literate.ingest.exports import ExportError, detect_format, parse_export

FIXTURES = Path(__file__).parents[1] / "fixtures" / "exports"


def _parse(name: str):  # type: ignore[no-untyped-def]
    return parse_export(name, (FIXTURES / name).read_bytes())


def test_scopus_ris_with_crlf_lines() -> None:
    records = _parse("scopus.ris")
    assert len(records) == 4
    first = records[0]
    assert first.title == "Screening Prioritisation for Systematic Reviews with Active Learning"
    assert first.authors == ("Ellery, R.", "Tarrant, I.")
    assert (first.year, first.doi) == (2021, "10.5555/jra.2021.0101")
    assert first.venue == "Journal of Review Automation"
    assert first.abstract and first.abstract.startswith("Screening is the slowest step")


def test_web_of_science_ris_with_bom_wrapped_abstract_and_accession_number() -> None:
    records = _parse("wos.ris")
    assert len(records) == 4
    first = records[0]
    assert first.abstract == (
        "We benchmark six large language models as title and abstract screeners against two "
        "human reviewers on eight software engineering reviews."
    )
    assert first.external_ids == {"wos": "000955500000001"}
    assert records[1].doi is None and records[1].year == 2020  # matched later by title and year


def test_ieee_ris_with_empty_fields() -> None:
    records = _parse("ieee.ris")
    assert [r.year for r in records] == [2022, 2021, 2021]
    assert records[0].authors == ("P. Varga", "Y. Ishikawa")
    assert records[0].venue == (
        "2022 International Conference on Example Software Engineering (ICESE)"
    )
    assert records[2].abstract is None


def test_pubmed_nbib() -> None:
    records = _parse("pubmed.nbib")
    assert len(records) == 3
    first = records[0]
    assert first.title == (
        "Machine learning tools for clinical evidence synthesis: a scoping review of reported "
        "performance"
    )  # wrapped onto two lines, the closing full stop dropped
    assert first.authors == ("Moreau, Lea", "Brandt, Karl")
    assert (first.year, first.doi) == (2022, "10.5555/jesm.2022.0412")
    assert first.venue == "Journal of evidence synthesis methods"
    assert first.external_ids == {"pmid": "39900001"}
    assert first.abstract and first.abstract.endswith("with a human baseline.")
    # the DOI is read from the [doi] identifier, not the [pii] one listed first
    assert records[1].doi == "10.5555/jesm.2023.0123"


def test_acm_bibtex() -> None:
    records = _parse("acm.bib")
    assert len(records) == 3
    first = records[0]
    assert first.title == "Designing Interfaces for Human Oversight of Screening Agents"
    assert first.authors == ("Lindqvist, Maja", "Haddad, Samir", "Varga, Péter")
    assert (first.year, first.doi) == (2023, "10.5555/hfrt.2023.0031")
    assert first.venue == "Proceedings of the Conference on Human Factors in Review Tools"
    assert first.abstract and "with 12 reviewers" in first.abstract
    assert records[1].venue == "ACM Trans. Example Review Systems"
    assert records[1].abstract and "compare feature and example explanations" in records[1].abstract


def test_scopus_and_ieee_csv() -> None:
    scopus = _parse("scopus.csv")
    assert [r.year for r in scopus] == [2021, 2023, 2020]
    assert scopus[0].authors == ("Ellery R", "Tarrant I")
    assert scopus[0].venue == "Journal of Review Automation"  # "Source title", not "Source"
    ieee = _parse("ieee.csv")
    assert ieee[0].title == "Neural Ranking for Evidence Retrieval in Engineering Literature"
    assert ieee[0].authors == ("P. Varga", "Y. Ishikawa")
    assert ieee[1].doi == "10.5555/icese.2021.0017"


def test_pubmed_csv_authors_are_comma_separated() -> None:
    text = (
        "PMID,Title,Authors,Citation,First Author,Journal/Book,Publication Year,Create Date,"
        "PMCID,NIHMS ID,DOI\n"
        '39900001,"A title.","Moreau L, Brandt K.","J X. 2022",Moreau L,J Evid Synth Methods,'
        "2022,2022/08/01,,,10.5555/jesm.2022.0412\n"
    )
    (record,) = parse_export("csv-pubmed.csv", text.encode())
    assert record.authors == ("Moreau L", "Brandt K")
    assert record.external_ids == {"pmid": "39900001"}
    assert record.venue == "J Evid Synth Methods"


def test_format_from_content_when_the_extension_says_nothing() -> None:
    assert detect_format("export.txt", "\nTY  - JOUR\n") == "ris"
    assert detect_format("export.txt", "PMID- 1\n") == "nbib"
    assert detect_format("export.txt", "@article{x,\n") == "bibtex"
    assert detect_format("export.txt", "Title,Year\n") == "csv"
    with pytest.raises(ExportError, match="not a RIS"):
        detect_format("export.txt", "hello")


@pytest.mark.parametrize(
    ("name", "text", "reason"),
    [
        ("a.ris", "", "the file is empty"),
        ("a.ris", "TY  - JOUR\nTI  - A title\n", "record 1 is not closed"),
        ("a.ris", "TI  - A title\nER  - \n", "outside a record"),
        ("a.ris", "TY  - JOUR\nAU  - Someone\nER  - \n", "record 1 has no title"),
        ("a.ris", "TY  - JOUR\nTI  - A\nTY  - JOUR\nER  -\n", "before the last one ended"),
        ("a.ris", "<html>not an export</html>\n", "not a RIS field"),
        ("a.nbib", "TI  - before any PMID\n", "before the first PMID"),
        ("a.nbib", "PMID- 1\nnot a field\n", "not a MEDLINE field"),
        ("a.bib", "@article{x, title = {Unbalanced}\n", "not closed"),
        ("a.bib", "@article{x, title {No equals}}\n", "has no '='"),
        ("a.bib", "@comment{nothing here}\n", "no records found"),
        ("a.csv", "Name,Year\nx,2020\n", "no title column"),
        ("a.csv", "Title,Year\n,2020\n", "record 1 has no title"),
        ("a.csv", "Title,Year\nA,2020,extra\n", "row 1 has 3 cells"),
        ("a.csv", "Title,Year\n", "no records found"),
    ],
)
def test_a_malformed_export_is_refused_with_a_reason(name: str, text: str, reason: str) -> None:
    with pytest.raises(ExportError, match=reason) as caught:
        parse_export(name, text.encode())
    assert str(caught.value).startswith(f"{name}: ")


def test_latex_commands_are_not_read_as_letter_accents() -> None:
    text = (
        "@article{x, title = {Fa\\c{c}ade and \\url{site} with \\cdot{} sign \\cite{y}},"
        " author = {M\\\"{u}ller, A and S\\'ebastien, B}}\n"
    )
    (record,) = parse_export("a.bib", text.encode())
    assert record.title.startswith("Façade and \\urlsite")  # \url is kept, not mangled
    assert "cdot" in record.title and "\\cite" in record.title
    assert record.authors == ("Müller, A", "Sébastien, B")
