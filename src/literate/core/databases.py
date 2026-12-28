"""The databases query help drafts for (#958, the owner's request of 2026-12-28: "I'm not
expecting you to connect to the databases. I just need a query for each database").

Query help writes a query in each database's own syntax for the person to run there, export and
import; it never calls a database. This module is the one place for what a person and the query
agent are told about each database: its label, how its search reads a query, its field tags and
how its results are exported. The person searches each database, never the app.

The notes describe each database's own search page as of December 2026. They guide a draft;
the person checks a query in the database before relying on it.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class DatabaseInfo(BaseModel):
    """One database on offer: what the person and the agent are told about it."""

    model_config = ConfigDict(frozen=True)

    id: str
    label: str
    syntax: str
    """How its search reads a query: operators, phrases, truncation, limits."""
    fields: tuple[str, ...] = Field(min_length=1)
    """Field tags and limits a query may use, each with what it searches."""
    export: str
    """How to export the results for "Import a database export", or why there is no export."""
    wildcard: bool = True
    """Whether a trailing ``*`` truncates; where not, the agent writes the word forms in full."""
    plain_words: bool = False
    """Whether the search reads plain words only (no AND, OR, NOT or brackets)."""
    max_query: int | None = None
    """The longest query the search reads in full, when it cuts longer ones."""


def _info(
    id: str, label: str, syntax: str, fields: tuple[str, ...], export: str, **rules: object
) -> DatabaseInfo:
    return DatabaseInfo.model_validate(
        {"id": id, "label": label, "syntax": syntax, "fields": fields, "export": export, **rules}
    )


DATABASES: dict[str, DatabaseInfo] = {
    d.id: d
    for d in (
        _info(
            "scopus",
            "Scopus",
            "AND, OR and AND NOT between field searches, brackets to group. A phrase in double "
            'quotes matches loosely ("machine learning"); in braces, exactly ({machine '
            "learning}). A trailing * truncates (predict*).",
            (
                "TITLE-ABS-KEY(…): title, abstract and keywords",
                "TITLE(…), ABS(…), KEY(…), AUTHKEY(…)",
                "PUBYEAR > 2015, PUBYEAR < 2025",
                "DOCTYPE(ar): article; DOCTYPE(re): review",
                "LANGUAGE(english)",
            ),
            "Select all results, Export, and choose RIS or CSV with the abstract included. Large "
            "result sets may have to be exported in parts (by year, for example).",
        ),
        _info(
            "web_of_science",
            "Web of Science",
            "AND, OR and NOT, brackets to group; NEAR/n finds words within n words of each "
            'other. A phrase in double quotes ("machine learning"). * truncates, $ stands for '
            "zero or one letter, ? for exactly one.",
            (
                "TS=(…): topic (title, abstract, keywords)",
                "TI=(…): title; AB=(…): abstract; AK=(…): author keywords",
                "PY=(2015-2024): publication years",
                "DT=(Article): document type",
                "LA=(English): language",
            ),
            "Export, choose RIS or BibTeX with the full record, and give the record range. Each "
            "export takes a limited number of records (1,000 at most), so export a large set in "
            "ranges.",
        ),
        _info(
            "acm",
            "ACM Digital Library",
            "In Advanced Search, AND, OR and NOT, brackets to group, phrases in double quotes; "
            "a trailing * truncates. Field searches are written as Field:(terms).",
            (
                "Title:(…)",
                "Abstract:(…)",
                "Keyword:(…): author keywords",
                "The publication date range is set in the search form, not the query",
            ),
            "Select the results (a page at a time) and Export Citations as BibTeX.",
        ),
        _info(
            "ieee",
            "IEEE Xplore",
            "In Command Search, AND, OR and NOT, brackets to group, phrases in double quotes. "
            "A trailing * truncates after at least three letters, and a query may hold only a "
            "few wildcards. Field names are written in double quotes.",
            (
                '"All Metadata":(…)',
                '"Document Title":(…)',
                '"Abstract":(…)',
                '"Author Keywords":(…)',
                "The publication years are set as a filter on the results",
            ),
            "Export, Citations, and choose RIS or BibTeX with the abstract. The export takes a "
            "limited number of records; split a large set by year.",
        ),
        _info(
            "pubmed",
            "PubMed",
            "AND, OR and NOT in capitals, brackets to group, phrases in double quotes. A "
            "trailing * truncates words of four letters or more (pred*, not bug*), and turns "
            "off the mapping to MeSH terms.",
            (
                "[tiab]: title and abstract",
                "[ti]: title; [tw]: text words",
                "[mh]: MeSH heading; [majr]: MeSH major topic",
                '"2015"[dp] : "2024"[dp]: publication dates',
                "english[la]: language",
            ),
            "Send to, Citation manager, All results: a .nbib file. PubMed sends up to 10,000 "
            "records at a time.",
        ),
        _info(
            "google_scholar",
            "Google Scholar",
            "No truncation and no brackets to rely on. OR in capitals, a phrase in double "
            "quotes, and a minus before a word to leave it out. Long queries are cut (at about "
            "256 characters), so keep the query short and search the rest in other databases.",
            (
                "intitle:word, allintitle: words: in the title",
                'author:"name"',
                'source:"journal"',
                "The year range is set in the side bar, not the query",
            ),
            "No bulk export: results are saved one at a time (Cite or My library). Add Google "
            "Scholar's papers by uploading their PDFs, or save them in a reference manager and "
            "import its RIS export.",
            wildcard=False,
            max_query=256,
        ),
        _info(
            "arxiv",
            "arXiv",
            "In Advanced Search, or as prefixed terms, AND, OR and ANDNOT, brackets to group, "
            "phrases in double quotes. A trailing * truncates (predict*).",
            (
                "ti:… title; abs:… abstract; all:… all fields",
                "au:… author",
                "cat:cs.SE: subject category",
            ),
            "No export of a result list. Upload the papers' PDFs, or save them in a reference "
            "manager and import its RIS export.",
        ),
        _info(
            "openalex",
            "OpenAlex",
            "AND, OR and NOT in capitals, brackets to group, phrases in double quotes. No *: "
            "write the other word forms in full (predict OR prediction OR predicting); it "
            "stems plurals itself.",
            (
                "Search in titles and abstracts, or full text where it has it",
                "Filters on the results page: publication year, type, language, open access",
            ),
            "From the results page, Export as RIS.",
            wildcard=False,
        ),
        _info(
            "semantic_scholar",
            "Semantic Scholar",
            "Plain words, ranked by relevance: no AND, OR, brackets or *. Give the few words "
            "that best name the topic, and write a hyphenated word with a space.",
            ("Filters on the results page: year, field of study, publication type",),
            "No bulk export of a result list. Save papers to a library and export it as "
            "BibTeX, or upload the papers' PDFs.",
            wildcard=False,
            plain_words=True,
        ),
        _info(
            "crossref",
            "Crossref",
            "Plain words, ranked by relevance: no AND, OR, brackets or *, and a work has to "
            "match a good share of the words. Give the few words that best name the topic.",
            ("Filters on the results page: publication year, type",),
            "No export of a result list from the search page. Upload the papers' PDFs, or save "
            "them in a reference manager and import its RIS export.",
            wildcard=False,
            plain_words=True,
        ),
    )
}
"""Every database query help offers, in the order a person is shown them."""


def database_label(database_id: str) -> str:
    """The label of ``database_id``, or the id itself for one not listed."""
    info = DATABASES.get(database_id)
    return info.label if info else database_id
