"""The connector interface and the HTTP helper every database client uses (SPEC §3.6).

A :class:`Connector` searches one bibliographic database and returns :class:`PaperRecord`s
normalised to the library's model (id ``<source>-<source id>``, ``source`` the connector name);
H2-5 merges duplicates across sources. :class:`HttpClient` wraps ``httpx2`` with a timeout and
retries with backoff on 429 and 5xx; tests give it a mock transport, so no unit test touches the
network. A connector whose API key is missing is not built: :func:`available_connectors` reports
it as skipped with the reason.

Searching is switched off unless ``LITERATE_SEARCH=on`` (H2-16a, the owner's request of 2026-11-24:
papers come in by upload until searching is perfected). While it is off no connector is built at
all, so no code path reaches a database; every caller already treats the refusal like a missing key.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable
from urllib.parse import quote, quote_plus

import httpx2

from literate.core.models import PaperRecord

# httpx2 logs every request URL at INFO, query string included, and IEEE takes its key there.
logging.getLogger("httpx2").setLevel(logging.WARNING)

MAX_LIMIT = 100
"""Most results one search may ask for."""
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER = 60.0
"""Longest ``Retry-After`` (seconds) the client honours; a longer one is capped to this."""
_LAST_REQUEST: dict[str, float] = {}
"""Per connector, when this process last sent it a request (``clock`` time, at the send)."""
_PACING_LOCKS: dict[str, threading.Lock] = {}
"""One lock per paced connector, held while its next request waits its turn."""
_PACING_LOCKS_GUARD = threading.Lock()
USER_AGENT = "literate/0.0.1 (literature review harness)"
_ID_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")


class ConnectorError(Exception):
    """A search or fetch failed: HTTP error, timeout or an unreadable answer."""


class ConnectorUnavailableError(ConnectorError):
    """The connector cannot run here (for example its API key is not set)."""


class PaperNotFoundError(ConnectorError):
    """The database has no paper under the id that was looked up."""


@dataclass(frozen=True)
class SearchPage:
    """The records one search returned and the database's total hit count for the query."""

    records: list[PaperRecord] = field(default_factory=list)
    total: int | None = None
    """How many records match in the whole database (``None`` if it does not say)."""


def total_of(value: object) -> int | None:
    """A hit count from an API answer (an int or a digit string), or ``None``."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    text = str(value).strip() if value is not None else ""
    return int(text) if text.isdigit() else None


@runtime_checkable
class Connector(Protocol):
    """One bibliographic database."""

    name: str

    def search(self, query: str, limit: int = 10) -> list[PaperRecord]:
        """Papers matching ``query``, at most ``limit`` (1 to :data:`MAX_LIMIT`)."""
        ...

    def search_page(self, query: str, limit: int = 10) -> SearchPage:
        """:meth:`search` with the database's total hit count for ``query``."""
        ...

    def get(self, source_id: str) -> PaperRecord | None:
        """One paper by the database's own id, or ``None`` if it has none by that id."""
        ...

    def close(self) -> None:
        """Release the connection pool; the connector is not used afterwards."""
        ...

    def __enter__(self) -> Connector:
        """Use the connector in a ``with`` block; it is closed on the way out."""
        ...

    def __exit__(self, *exc: object) -> None:
        """Close the connector."""
        ...


@runtime_checkable
class CitationSource(Protocol):
    """A database that knows what a paper cites and what cites it (snowballing, H2-6)."""

    name: str

    def resolve(self, paper: PaperRecord) -> list[str]:
        """The ids to look ``paper`` up by here, best first; empty if it has none this source can
        use. A caller tries the next one when the source does not know the previous one."""
        ...

    def references(self, source_id: str, limit: int = 20) -> SearchPage:
        """The papers ``source_id`` cites (backward snowballing), at most ``limit``.

        Raises:
            PaperNotFoundError: the source has no paper under ``source_id``.
            ConnectorError: the lookup failed.
        """
        ...

    def citations(self, source_id: str, limit: int = 20) -> SearchPage:
        """The papers citing ``source_id`` (forward snowballing), at most ``limit``.

        Raises:
            PaperNotFoundError: the source has no paper under ``source_id``.
            ConnectorError: the lookup failed.
        """
        ...


def arxiv_id(paper: PaperRecord) -> str | None:
    """The paper's arXiv id without a version suffix (``2406.10149v2`` → ``2406.10149``)."""
    value = (paper.external_ids.get("arxiv") or "").strip()
    return re.sub(r"v\d+$", "", value) or None


def check_query(query: str, limit: int) -> None:
    """Refuse an empty query or a limit outside 1..:data:`MAX_LIMIT` before any request.

    Raises:
        ValueError: what is wrong.
    """
    if not query.strip():
        raise ValueError("the query must not be empty")
    if not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_LIMIT}, got {limit}")


def record_id(source: str, source_id: str) -> str:
    """The library id for a database record: ``<source>-<id>``, unsafe characters as ``_``."""
    # Cut to the store's id length; real source ids (arXiv, PMID, DOI-like) are far shorter, so
    # two ids that only differ after 128 characters are not a case we expect to meet.
    return f"{source}-{_ID_UNSAFE.sub('_', source_id)}"[:128]


class HttpClient:
    """GET with a timeout, retries on 429/5xx with exponential backoff, and readable errors."""

    def __init__(
        self,
        connector: str,
        *,
        transport: httpx2.BaseTransport | None = None,
        timeout: float = 30.0,
        retries: int = 3,
        backoff: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
        secrets: tuple[str, ...] = (),
        min_interval: float = 0.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """``secrets`` (API keys) are replaced by ``***`` in every error message.

        ``min_interval`` is the least time, in seconds, between two requests to this connector
        from any of its clients in the process (retries included), for APIs that ask clients to
        space their requests (arXiv asks for 3 s).
        """
        self._connector = connector
        # the key as given and as it appears in a URL (percent- or plus-encoded)
        self._secrets = tuple(
            dict.fromkeys(
                form for s in secrets if s for form in (s, quote(s, safe=""), quote_plus(s))
            )
        )
        self._client = httpx2.Client(
            transport=transport,
            timeout=timeout,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
        )
        self._retries = max(0, retries)
        self._backoff = backoff
        self._sleep = sleep
        self._min_interval = max(0.0, min_interval)
        self._clock = clock

    def get(
        self,
        url: str,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        *,
        not_found_ok: bool = False,
    ) -> httpx2.Response:
        """The response to ``GET url``; retried on 429/5xx and transport errors.

        With ``not_found_ok`` a 404 is returned rather than raised (a ``get`` by an unknown id).

        Raises:
            ConnectorError: a non-retryable status, or still failing after the retries.
        """
        problem = ""
        wait_at_least = 0.0
        for attempt in range(self._retries + 1):
            if attempt:
                self._sleep(max(self._backoff * 2 ** (attempt - 1), wait_at_least))
            self._wait_turn()
            try:
                response = self._client.get(url, params=params, headers=headers)
            except httpx2.HTTPError as exc:  # timeouts and connection errors
                problem = self._redact(f"{type(exc).__name__}: {exc}")
                continue
            if response.status_code in RETRY_STATUSES:
                problem = f"HTTP {response.status_code}"
                wait_at_least = _retry_after(response)
                continue
            if response.status_code == 404 and not_found_ok:
                return response
            if response.is_error:
                raise ConnectorError(
                    self._redact(f"{self._connector}: HTTP {response.status_code} from {url}")
                )
            return response
        raise ConnectorError(
            self._redact(
                f"{self._connector}: {problem} from {url} after {self._retries + 1} attempts"
            )
        )

    def _wait_turn(self) -> None:
        """Sleep until ``min_interval`` has passed since this connector's last request was sent.

        The interval runs from send to send, so a slow answer counts toward it. The connector's
        own lock is held while sleeping, so its requests from several threads go in turn; other
        connectors are never held up.
        """
        if not self._min_interval:
            return
        with _PACING_LOCKS_GUARD:
            lock = _PACING_LOCKS.setdefault(self._connector, threading.Lock())
        with lock:
            last = _LAST_REQUEST.get(self._connector)
            if last is not None:
                wait = last + self._min_interval - self._clock()
                if wait > 0:
                    self._sleep(wait)
            _LAST_REQUEST[self._connector] = self._clock()

    def _redact(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, "***")
        return text

    def close(self) -> None:
        """Close the underlying connection pool."""
        self._client.close()

    def __enter__(self) -> HttpClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


ConnectorFactory = Callable[[Mapping[str, str], httpx2.BaseTransport | None], Connector]
"""Builds a connector from the environment; raises :class:`ConnectorUnavailableError` if not."""


def _arxiv(env: Mapping[str, str], transport: httpx2.BaseTransport | None) -> Connector:
    from literate.connectors.arxiv import ArxivConnector

    return ArxivConnector(transport=transport)


def _pubmed(env: Mapping[str, str], transport: httpx2.BaseTransport | None) -> Connector:
    from literate.connectors.pubmed import PubmedConnector

    return PubmedConnector(api_key=env.get("PUBMED_API_KEY"), transport=transport)


def _openalex(env: Mapping[str, str], transport: httpx2.BaseTransport | None) -> Connector:
    from literate.connectors.openalex import OpenAlexConnector

    return OpenAlexConnector(email=env.get("OPENALEX_EMAIL"), transport=transport)


def _semantic_scholar(env: Mapping[str, str], transport: httpx2.BaseTransport | None) -> Connector:
    from literate.connectors.semantic_scholar import SemanticScholarConnector

    return SemanticScholarConnector(
        api_key=env.get("SEMANTIC_SCHOLAR_API_KEY"), transport=transport
    )


def _crossref(env: Mapping[str, str], transport: httpx2.BaseTransport | None) -> Connector:
    from literate.connectors.crossref import CrossrefConnector

    return CrossrefConnector(email=env.get("OPENALEX_EMAIL"), transport=transport)


def _ieee(env: Mapping[str, str], transport: httpx2.BaseTransport | None) -> Connector:
    from literate.connectors.ieee import IeeeConnector

    return IeeeConnector(api_key=require_key(env, "IEEE_API_KEY"), transport=transport)


def _acm(env: Mapping[str, str], transport: httpx2.BaseTransport | None) -> Connector:
    raise ConnectorUnavailableError(
        "the ACM Digital Library has no public search API; ACM papers (10.1145 DOIs) are found "
        "through OpenAlex and Crossref"
    )


def _scopus(env: Mapping[str, str], transport: httpx2.BaseTransport | None) -> Connector:
    from literate.connectors.scopus import ScopusConnector

    return ScopusConnector(api_key=require_key(env, "SCOPUS_API_KEY"), transport=transport)


SEARCH_ENV = "LITERATE_SEARCH"
"""``on`` lets connectors be built; unset or anything else keeps searching switched off."""
SEARCH_OFF = (
    "searching is switched off: papers are added by upload "
    f"(set {SEARCH_ENV}=on to search the databases)"
)
"""Why no connector is built while searching is off. The web UI's ``pilotNote``
(``web/src/features/scoping/DirectionCards.tsx``) matches its opening words, "searching is
switched off": keep them."""


def searching_enabled() -> bool:
    """Whether ``LITERATE_SEARCH=on`` is set, which lets connectors reach the databases.

    Read from the process environment only, never from the ``env`` mapping given to
    :func:`connector_for` or :func:`available_connectors` (that mapping holds API keys): the switch
    is the server's, not a caller's."""
    return os.environ.get(SEARCH_ENV, "").strip().lower() == "on"


def _switched(factory: ConnectorFactory) -> ConnectorFactory:
    """``factory``, refusing with :data:`SEARCH_OFF` while searching is switched off."""

    def build(env: Mapping[str, str], transport: httpx2.BaseTransport | None) -> Connector:
        if not searching_enabled():
            raise ConnectorUnavailableError(SEARCH_OFF)
        return factory(env, transport)

    return build


FACTORIES: dict[str, ConnectorFactory] = {
    name: _switched(factory)
    for name, factory in (
        ("arxiv", _arxiv),
        ("pubmed", _pubmed),
        ("openalex", _openalex),
        ("semantic_scholar", _semantic_scholar),
        ("crossref", _crossref),
        ("ieee", _ieee),
        ("acm", _acm),
        ("scopus", _scopus),
    )
}
"""Every connector by name, in the order searches run; H2-3 registers its connectors here. Each
refuses to build while searching is switched off (:func:`searching_enabled`)."""


def connector_for(
    name: str, env: Mapping[str, str] | None = None, transport: httpx2.BaseTransport | None = None
) -> Connector:
    """Build the one connector called ``name`` with ``env`` (default ``os.environ``).

    Raises:
        KeyError: no connector has that name.
        ConnectorUnavailableError: it cannot run here (for example its key is not set).
    """
    if name not in FACTORIES:
        raise KeyError(f"no connector {name!r}; expected one of {', '.join(FACTORIES)}")
    return FACTORIES[name](os.environ if env is None else env, transport)


def require_key(env: Mapping[str, str], variable: str) -> str:
    """The value of ``variable`` in ``env``.

    Raises:
        ConnectorUnavailableError: it is unset or blank.
    """
    value = (env.get(variable) or "").strip()
    if not value:
        raise ConnectorUnavailableError(f"{variable} is not set")
    return value


def available_connectors(
    env: Mapping[str, str] | None = None, transport: httpx2.BaseTransport | None = None
) -> tuple[dict[str, Connector], dict[str, str]]:
    """The connectors that can run with ``env`` (default ``os.environ``), and why the rest cannot.

    The caller closes the connectors it was given (:meth:`Connector.close`).

    Returns:
        ``(connectors by name, reasons by name for the skipped ones)``.
    """
    values = os.environ if env is None else env
    ready: dict[str, Connector] = {}
    skipped: dict[str, str] = {}
    for name, factory in FACTORIES.items():
        try:
            ready[name] = factory(values, transport)
        except ConnectorUnavailableError as exc:
            skipped[name] = str(exc)
        except BaseException:
            for connector in ready.values():  # nothing to hand back: release what was built
                connector.close()
            raise
    return ready, skipped


def strip_doi(value: str | None) -> str | None:
    """A DOI without its ``https://doi.org/`` or ``doi:`` prefix, or ``None``."""
    if not value:
        return None
    doi = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", value.strip(), flags=re.IGNORECASE)
    return doi or None


def json_body(connector: str, response: httpx2.Response) -> Any:
    """The JSON of ``response``.

    Raises:
        ConnectorError: the body is not JSON.
    """
    try:
        return response.json()
    except ValueError as exc:
        raise ConnectorError(f"{connector}: the answer is not JSON: {exc}") from exc


def path_id(source_id: str) -> str:
    """``source_id`` quoted for a URL path; ``/`` and ``:`` are kept (DOIs, ``DOI:`` prefixes).

    Raises:
        ValueError: a ``.`` or ``..`` segment, which would make the URL name another endpoint.
    """
    key = source_id.strip()
    if any(segment in {".", ".."} for segment in key.split("/")):
        raise ValueError(f"an id must not contain '.' or '..' path segments, got {source_id!r}")
    return quote(key, safe="/:")


def _retry_after(response: httpx2.Response) -> float:
    """The seconds a 429/503 asks to wait (``Retry-After``), capped; 0 if absent or a date."""
    value = response.headers.get("Retry-After", "").strip()
    try:
        return min(max(float(value), 0.0), MAX_RETRY_AFTER)
    except ValueError:
        return 0.0


def parse_each(
    connector: str, items: object, parse: Callable[[dict[str, Any]], PaperRecord | None]
) -> list[PaperRecord]:
    """``parse`` applied to each item of a JSON result list; items it rejects are left out.

    Raises:
        ConnectorError: ``items`` is not a list of objects, or an item has an unexpected shape.
    """
    if not isinstance(items, list):
        raise ConnectorError(f"{connector}: expected a list of results, got {type(items).__name__}")
    papers = []
    for item in items:
        if not isinstance(item, dict):
            raise ConnectorError(
                f"{connector}: expected a result object, got {type(item).__name__}"
            )
        try:
            paper = parse(item)
        except (AttributeError, TypeError, ValueError) as exc:
            raise ConnectorError(f"{connector}: a result has an unexpected shape: {exc}") from exc
        if paper is not None:
            papers.append(paper)
    return papers
