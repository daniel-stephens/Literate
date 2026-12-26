"""Records stored in a project folder (SPEC §3.1).

All models forbid unknown fields so a typo never silently becomes a new column, and validate on
assignment so a record cannot be made invalid after construction. Timestamps are timezone-aware UTC.
Files hold ``model_dump(mode="json")`` output, so every model round-trips through JSON and YAML.

Decisions, answers and LLM calls carry the protocol version they were made under (SPEC §2 rule 3).
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


def utcnow() -> datetime:
    """Current time, timezone-aware UTC."""
    return datetime.now(UTC)


class StoreModel(BaseModel):
    """Base for everything persisted by :class:`literate.core.store.ProjectStore`."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class Registration(StoreModel):
    """A review's registration (PRISMA 2020 item 24a): registry, identifier and date.

    Outside health research the usual registry is OSF Registries; PROSPERO accepts health reviews.
    """

    registry: str = Field(min_length=1)
    id: str = Field(min_length=1)
    registered_on: date


class ProjectMeta(StoreModel):
    """Contents of ``project.yaml``: identity, review type and the current stage position."""

    slug: str
    name: str
    review_type: str
    settings_bundle: str
    protocol_version: int = Field(default=0, ge=0)
    created: datetime = Field(default_factory=utcnow)
    current_stage: str = "project"
    stage_status: str = "not_started"
    registration: Registration | None = None
    """Where the protocol is registered (PRISMA 2020 item 24a); ``None``: none is recorded."""
    not_registered: bool = False
    """A person stated that the review is not registered, which item 24a asks the report to say
    (#747). ``False`` with no registration means nobody has said either way."""
    funding: str | None = Field(default=None, min_length=1)
    """Sources of support for the review (PRISMA 2020 item 25)."""
    competing_interests: str | None = Field(default=None, min_length=1)
    """The authors' competing interests (PRISMA 2020 item 26)."""


class PaperRecord(StoreModel):
    """A paper in the library: ``papers/<id>.json``.

    Minimal for now; H2-5 (normalisation and deduplication) extends it.
    """

    id: str
    title: str
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    doi: str | None = None
    abstract: str | None = None
    venue: str | None = None
    url: str | None = None
    pdf_url: str | None = None
    """Where an open-access PDF may be downloaded, when the source says so."""
    external_ids: dict[str, str] = Field(default_factory=dict)
    source: str = "upload"
    """Where the metadata came from: ``upload`` or a connector name."""
    found_via: str = "upload"
    """How the paper entered the library: ``upload``, ``search:<run_id>`` or
    ``snowball:<paper_id>``."""
    file: str | None = None
    """Name of the uploaded file under ``files/``, if any."""
    text_path: str | None = None
    """Relative path of the page-text file under ``text/``, once ingested."""
    page_count: int | None = Field(default=None, ge=0)
    text_problems: list[str] = Field(default_factory=list)
    """What is wrong with the text read from the PDF, one sentence each (H13-11,
    :func:`literate.ingest.quality.text_problems`); empty when it read well, and for a paper
    ingested before the check existed."""
    ocr_pages: list[int] = Field(default_factory=list)
    """The pages whose text was read from their picture by OCR (H13-11,
    :mod:`literate.ingest.ocr`): a scan's text is less certain than text the PDF holds."""
    added: datetime = Field(default_factory=utcnow)


class PageText(StoreModel):
    """One page of extracted text; a list of these is ``text/<paper_id>.pages.json``."""

    page: int = Field(ge=1)
    text: str


class SearchRun(StoreModel):
    """One query against one database: ``searches/<run_id>.json``."""

    run_id: str
    database: str
    query: str
    time: datetime = Field(default_factory=utcnow)
    protocol_version: int = Field(default=0, ge=0)
    status: Literal["ok", "skipped", "failed"] = "ok"
    reason: str | None = None
    """Why the run was skipped or failed (for example: no API key)."""
    hits: int = Field(default=0, ge=0)
    """How many records this run returned."""
    raw_ids: list[str] = Field(default_factory=list)
    kind: Literal["pilot", "full", "references", "citations", "import"] = "full"
    """``pilot``: a query agent's trial search for counts; ``full``: an approved query's run;
    ``references`` / ``citations``: a snowballing lookup for :attr:`seed_paper`; ``import``: the
    export of a search a person ran themselves, imported from :attr:`file` (H8-2)."""
    total: int | None = Field(default=None, ge=0)
    """The database's total hit count for the query, when it reports one."""
    by: str | None = None
    """Who ran it (an agent id or a person)."""
    plan_version: int | None = Field(default=None, ge=1)
    """The query plan a ``full`` run executes."""
    records: list[PaperRecord] = Field(default_factory=list)
    """The records a ``full`` or snowballing run returned, as the database gave them."""
    seed_paper: str | None = None
    """The library paper whose references or citations a snowballing run looked up."""
    limit: int | None = Field(default=None, ge=1)
    """The most records the run asked for; ``None`` on runs written before it was recorded."""
    file: str | None = None
    """An ``import``: the export file's name under ``files/``."""
    file_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    """An ``import``: the export file's SHA-256, proving which file was imported."""
    searched_on: date | None = None
    """An ``import``: the date the person ran the search (PRISMA-S: date of search)."""
    platform: str | None = None
    """The interface the source was searched on, e.g. Ovid or EBSCOhost (PRISMA-S)."""
    limits: str | None = None
    """Limits applied in the search, e.g. years or languages (PRISMA-S)."""
    filters: str | None = None
    """Published or own search filters applied (PRISMA-S)."""
    source_type: Literal["database", "register", "website", "other"] | None = None
    """What kind of source was searched (PRISMA 2020 item 6)."""
    records_in_file: int | None = Field(default=None, ge=0)
    """An ``import``: how many records the file held, before any deduplication."""


DecisionValue = Literal["include", "exclude", "unsure"]
Verdict = Literal["met", "not_met", "unclear"]
"""How one criterion applies to a paper; for an exclusion criterion ``met`` means it excludes."""


MAX_CHECK_REASON = 500
"""Most characters of a :class:`CriterionCheck` reason (and of the agent's overall reason)."""


class CriterionCheck(StoreModel):
    """One line of a screening checklist: a protocol criterion, its verdict and why."""

    id: str = Field(pattern=r"^[IE][1-9]\d*$")
    verdict: Verdict
    reason: str = Field(min_length=1, max_length=MAX_CHECK_REASON)


MAX_DECISION_NOTE = 2000
"""Longest note a person may add to a screening decision, in characters (H3-4a)."""


class Decision(StoreModel):
    """A screening decision in ``decisions.jsonl``; always carries its criterion and reason."""

    paper_id: str
    stage: str
    decision: DecisionValue
    criterion: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)
    by: str
    protocol_version: int = Field(default=0, ge=0)
    time: datetime = Field(default_factory=utcnow)
    checks: list[CriterionCheck] = Field(default_factory=list)
    """The per-criterion checklist the decision was derived from (agent screening, H3-1)."""
    note: str | None = Field(default=None, min_length=1, max_length=MAX_DECISION_NOTE)
    """A person's own thinking on the paper, beyond the reason (H3-4a); never on an agent's."""
    guide_version: int | None = Field(default=None, ge=1)
    """The adopted screening guide the agent read when it decided (H3-4a); ``None`` for none."""
    blind: bool = False
    """A person's decision made without seeing the agent's verdict on the paper (H8-4). Set by
    the server, never by a client."""
    role: Literal["screen", "adjudicate"] = "screen"
    """``adjudicate``: a person settling a disagreement between a blind decision and the agent's
    on this paper and stage (H8-4); the adjudicator may be a second named person."""

    @model_validator(mode="after")
    def _no_agent_note(self) -> Decision:
        if self.note is not None and self.by.endswith("-agent"):
            raise ValueError(f"a note is a person's; {self.by!r} cannot add one")
        if self.by.endswith("-agent") and (self.blind or self.role != "screen"):
            raise ValueError(f"blind and adjudicate are a person's; {self.by!r} cannot set them")
        return self


QuoteCheck = Literal["exact", "fuzzy", "wrong_page", "not_found"]


class Answer(StoreModel):
    """An answer to one question for one paper in ``answers.jsonl``.

    A found answer always carries its quote and page number (SPEC §2 rule 2). A question the paper
    does not report is an answer with ``found: false`` and no quote or page, so the papers-by-
    questions grid is complete.
    """

    paper_id: str
    question_id: str
    answer: str
    found: bool = True
    quote: str | None = Field(default=None, min_length=1)
    page: int | None = Field(default=None, ge=1)
    quote_check: QuoteCheck | None = None
    """Result of the automatic quote check; ``None`` until it has run, and for not reported."""
    by: str
    verified_by: str | None = None
    protocol_version: int = Field(default=0, ge=0)
    time: datetime = Field(default_factory=utcnow)

    @model_validator(mode="after")
    def _quote_when_found(self) -> Answer:
        if self.found and (self.quote is None or self.page is None):
            raise ValueError("a found answer needs a quote and a page (rule 2)")
        if not self.found and (self.quote is not None or self.page is not None):
            raise ValueError("a not reported answer has no quote or page")
        if not self.found and self.quote_check is not None:
            raise ValueError("a not reported answer has no quote check")
        return self


class ChatMessage(StoreModel):
    """A project chat message in ``chat.jsonl``."""

    role: Literal["user", "agent", "system"]
    text: str
    stage: str | None = None
    time: datetime = Field(default_factory=utcnow)
    quote: str | None = None
    """For the scoping agent's restatement of an answer: the person's own words it restates,
    exactly as they wrote them (H9-1d)."""
    why: str | None = None
    """For the scoping agent's question: why the answer matters for the review."""
    example: str | None = None
    """For the scoping agent's question: a sample answer showing the kind of detail that helps."""
    edited_from: str | None = None
    """Only in the chat as shown (never written): the first wording of an answer the person
    changed later; ``text`` is then the new one."""


class Event(StoreModel):
    """A stage transition, job, tool call summary or error in ``events.jsonl``."""

    kind: str
    stage: str | None = None
    by: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    time: datetime = Field(default_factory=utcnow)


class CostRecord(StoreModel):
    """One LLM call in ``costs.jsonl``."""

    runtime: str
    model: str
    """The model that answered, as the provider names it (a dated model, where it says)."""
    requested_model: str | None = None
    """The model name the call asked for, when the runtime knows the provider may answer with
    another (H13-12: :mod:`literate.core.model_changes`); ``None`` in older records."""
    tokens_in: int = Field(ge=0)
    tokens_out: int = Field(ge=0)
    usd: float = Field(ge=0.0)
    stage: str | None = None
    prompt_hash: str
    protocol_version: int = Field(default=0, ge=0)
    price_source: Literal["table", "fallback", "free"] = "table"
    """``fallback`` when the model was not in the price table and the conservative rate was used;
    ``free`` for a model run on the person's own machine (the ``local`` runtime)."""
    time: datetime = Field(default_factory=utcnow)


class Retrieval(StoreModel):
    """Whether a report's full text was obtained, in ``retrievals.jsonl`` (H8-3).

    PRISMA 2020 counts reports *not retrieved* before assessment, apart from exclusions: a
    not-retrieved report is neither assessed nor excluded. A paper with page text counts as
    retrieved without a record; the newest record per paper wins.
    """

    paper_id: str
    status: Literal["retrieved", "not_retrieved"]
    reason: str = Field(min_length=1, max_length=1000)
    by: str
    time: datetime = Field(default_factory=utcnow)


class Study(StoreModel):
    """A study and the reports of it, in ``studies.jsonl`` (H8-3, H8-5).

    PRISMA 2020 counts studies and reports apart: one study may have several reports (a preprint,
    a conference and a journal version). A paper with no record is its own study (``study_id`` is
    its paper id); the newest record per ``study_id`` wins. The study's design lives here so that
    appraisal and certainty read the same value.
    """

    study_id: str = Field(min_length=1)
    report_ids: list[str] = Field(min_length=1)
    primary_report: str
    design: str | None = Field(default=None, min_length=1)
    design_reason: str | None = Field(default=None, min_length=1)
    by: str
    time: datetime = Field(default_factory=utcnow)

    @model_validator(mode="after")
    def _consistent(self) -> Study:
        if len(set(self.report_ids)) != len(self.report_ids):
            raise ValueError("report_ids has duplicates")
        if self.primary_report not in self.report_ids:
            raise ValueError("primary_report must be one of report_ids")
        if (self.design is None) != (self.design_reason is None):
            raise ValueError("a design needs its reason, and a reason its design")
        return self


class Appraisal(StoreModel):
    """One criterion of a quality appraisal of one study, in ``appraisals.jsonl`` (H8-5).

    The tool file (``skills/appraisal/<tool>.yaml``) says which answers need a quote; ``quote``
    and ``page`` are set together or not at all, and a quote carries its :data:`QuoteCheck`.
    A person's record that ``confirms`` an agent's names that record's ``id``.
    """

    id: str = Field(min_length=1)
    study_id: str = Field(min_length=1)
    paper_id: str
    """The report the judgement was read from (the study's primary report if none is quoted)."""
    tool: str = Field(min_length=1)
    tool_version: str = Field(min_length=1)
    category: str | None = None
    """The tool's study category the criterion belongs to, for tools that have categories."""
    item_id: str = Field(min_length=1)
    judgement: str = Field(min_length=1)
    reason: str = Field(min_length=1, max_length=2000)
    quote: str | None = Field(default=None, min_length=1)
    page: int | None = Field(default=None, ge=1)
    quote_check: QuoteCheck | None = None
    by: str
    protocol_version: int = Field(default=0, ge=0)
    time: datetime = Field(default_factory=utcnow)
    confirms: str | None = None
    reports: list[str] | None = None
    """The study's report ids when the judgement was made (#772): after a relink changes them the
    judgement is no longer the study's. ``None`` in records made before #772."""

    @model_validator(mode="after")
    def _quote_and_page(self) -> Appraisal:
        if (self.quote is None) != (self.page is None):
            raise ValueError("quote and page are set together or not at all")
        if self.quote is None and self.quote_check is not None:
            raise ValueError("a quote check needs a quote")
        return self
