"""The connector interface and the HTTP helper every database client uses (SPEC §3.6).

A :class:`Connector` searches one bibliographic database and returns :class:`PaperRecord`s
normalised to the library's model (id ``<source>-<source id>``, ``source`` the connector name);
H2-5 merges duplicates across sources. :class:`HttpClient` wraps ``httpx2`` with a timeout and
retries with backoff on 429 and 5xx; tests give it a mock transport, so no unit test touches the
network. A connector whose API key is missing is not built: :func:`available_connectors` reports
it as skipped with the reason.
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable, Mapping
from typing import Any, Protocol, runtime_checkable

import httpx2

from literate.core.models import PaperRecord

MAX_LIMIT = 100
"""Most results one search may ask for."""
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
USER_AGENT = "literate/0.0.1 (literature review harness)"
_ID_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")


class ConnectorError(Exception):
    """A search or fetch failed: HTTP error, timeout or an unreadable answer."""


class ConnectorUnavailableError(ConnectorError):
    """The connector cannot run here (for example its API key is not set)."""


@runtime_checkable
class Connector(Protocol):
    """One bibliographic database."""

    name: str

    def search(self, query: str, limit: int = 10) -> list[PaperRecord]:
        """Papers matching ``query``, at most ``limit`` (1 to :data:`MAX_LIMIT`)."""
        ...

    def get(self, source_id: str) -> PaperRecord | None:
        """One paper by the database's own id, or ``None`` if it has none by that id."""
        ...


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
    ) -> None:
        self._connector = connector
        self._client = httpx2.Client(
            transport=transport,
            timeout=timeout,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
        )
        self._retries = max(0, retries)
        self._backoff = backoff
        self._sleep = sleep

    def get(self, url: str, params: Mapping[str, Any] | None = None) -> httpx2.Response:
        """The response to ``GET url``; retried on 429/5xx and transport errors.

        Raises:
            ConnectorError: a non-retryable status, or still failing after the retries.
        """
        problem = ""
        for attempt in range(self._retries + 1):
            if attempt:
                self._sleep(self._backoff * 2 ** (attempt - 1))
            try:
                response = self._client.get(url, params=params)
            except httpx2.HTTPError as exc:  # timeouts and connection errors
                problem = f"{type(exc).__name__}: {exc}"
                continue
            if response.status_code in RETRY_STATUSES:
                problem = f"HTTP {response.status_code}"
                continue
            if response.is_error:
                raise ConnectorError(f"{self._connector}: HTTP {response.status_code} from {url}")
            return response
        raise ConnectorError(
            f"{self._connector}: {problem} from {url} after {self._retries + 1} attempts"
        )

    def close(self) -> None:
        """Close the underlying connection pool."""
        self._client.close()


ConnectorFactory = Callable[[Mapping[str, str], httpx2.BaseTransport | None], Connector]


def available_connectors(
    env: Mapping[str, str] | None = None, transport: httpx2.BaseTransport | None = None
) -> tuple[dict[str, Connector], dict[str, str]]:
    """The connectors that can run with ``env`` (default ``os.environ``), and why the rest cannot.

    Returns:
        ``(connectors by name, reasons by name for the skipped ones)``.
    """
    from literate.connectors.arxiv import ArxivConnector
    from literate.connectors.pubmed import PubmedConnector

    values = os.environ if env is None else env
    factories: dict[str, ConnectorFactory] = {
        "arxiv": lambda e, t: ArxivConnector(transport=t),
        "pubmed": lambda e, t: PubmedConnector(api_key=e.get("PUBMED_API_KEY"), transport=t),
    }
    ready: dict[str, Connector] = {}
    skipped: dict[str, str] = {}
    for name, factory in factories.items():
        try:
            ready[name] = factory(values, transport)
        except ConnectorUnavailableError as exc:
            skipped[name] = str(exc)
    return ready, skipped
