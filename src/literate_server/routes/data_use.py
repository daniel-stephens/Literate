"""``GET /data-use``: where a project's papers and questions are sent (H12-4b, SPEC §7 H12-4).

Built from the running server's own config at each request, never from a list of hosts written
here: the model providers a project may run with (:func:`literate.api.config.server_config`'s
ready runtimes) and each one's host, the hosts of the person's own model connections and of the
connections the project named by ``?project=`` runs on or was checked against (H13-6a, H13-6c),
the databases searches go to
(the connectors that can run), where the files are kept (``LITERATE_FILES_DIR``, the database's
host and the S3 bucket of the backups, ``BACKUP_BUCKET``), and the organisation's own policy,
``LITERATE_DATA_POLICY`` (a file's path or the text itself), shown as is. Nothing here is a
secret: no key, no password, no URL with credentials.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from django.conf import settings
from django.http import HttpRequest
from ninja import NinjaAPI

from literate.api import config as api_config
from literate.api.context import ApiContext
from literate.connectors import (
    arxiv,
    crossref,
    ieee,
    openalex,
    pubmed,
    scopus,
    semantic_scholar,
)
from literate.connectors.base import searching_enabled
from literate.core.model_check import MODEL_CHECKED
from literate.core.review_config import ReviewConfigError, load_config
from literate.core.store import StoreError
from literate.core.store_api import Store
from literate.runtime import local_adapter
from literate.runtime.connection import ModelConnection
from literate_server.connections.lookup import as_connection
from literate_server.connections.models import ModelConnection as ConnectionRow
from literate_server.members import OWNER, role_of

log = logging.getLogger(__name__)

POLICY_ENV = "LITERATE_DATA_POLICY"
BUCKET_ENV = "BACKUP_BUCKET"
NO_POLICY = (
    "Your organisation's policy on sending unpublished material to a model provider has not"
    " been written yet. Ask the person who runs this server before you upload anything you may"
    " not share."
)

STAGES: tuple[tuple[str, tuple[str, ...], str], ...] = (
    (
        "Scoping",
        ("scoping",),
        "your brief, the files you add to it, your answers in the interview, and the questions"
        " and criteria it drafts; it can also read the full text of papers in the project",
    ),
    (
        "Query help",
        ("gather.query_help",),
        "your brief, the protocol, the databases you pick with their search notes, the plan's"
        " saved keywords and your own queries, and what you ask it to change; no paper and no"
        " database: you run the queries yourself",
    ),
    (
        "Gap analysis",
        ("gather.gaps",),
        "the questions and criteria, and the title, year, venue and abstract of every paper in"
        " the library (as many as fit in one message); not your brief, chat, notes or decisions",
    ),
    (
        "Screening",
        ("filter",),
        "each paper's title and abstract with the criteria, or the start of its text when it has"
        " no abstract, and the screening guide in use; outside a systematic review the agent can"
        " also read a paper's full text. Drafting a screening guide sends your decisions,"
        " reasons and notes, and your screening chat",
    ),
    (
        "Full-text screening and answers",
        ("filter.fulltext", "review"),
        "the full text of each paper (the pages of the PDFs you upload), with the questions and"
        " criteria",
    ),
    (
        "Appraisal",
        ("appraisal",),
        "the full text of every report of each study, with the appraisal tool's questions",
    ),
    (
        "Synthesis",
        ("synthesis",),
        "the answers drawn from the papers and your notes on them; it can also read the full"
        " text of papers in the project",
    ),
    (
        "Chat",
        ("chat",),
        "what you type in the chat, the documents you attach to it, and the parts of the review"
        " it is about; it can also read the full text of any paper in the project",
    ),
)
"""What each stage sends to the model provider (SPEC §3.8), as (stage, the checkpoints or agent
contexts it covers, what is sent): a fact of the code, tied to the tool allowlists by a test."""

CONNECTOR_URLS: dict[str, str] = {
    "arxiv": arxiv.API_URL,
    "pubmed": pubmed.BASE_URL,
    "openalex": openalex.API_URL,
    "semantic_scholar": semantic_scholar.API_URL,
    "crossref": crossref.API_URL,
    "ieee": ieee.API_URL,
    "scopus": scopus.API_URL,
}
"""Each database's address, from its connector's module."""

BILLING = (
    "A review's agents run on the model connection its owner chose for it, with that owner's"
    " key: the provider bills them, whoever on the review starts the run. A model check run on"
    " another of your own connections bills your key instead."
)
"""Who pays for a run (#990): the connection the review's owner chose."""
BILLING_SERVER = (
    " Without a connection chosen, runs use the server's own models, which its operator pays for."
)
"""Added when the server also offers its own models (``LITERATE_SERVER_MODELS`` on)."""

FEEDBACK = (
    "What you send with the Feedback button (its text, the page and the project you were on) is"
    " kept in this server's database for its admins to read, and so in the database's nightly"
    " backups; it is not sent to a model provider. When the server is set up for it, each note is"
    " also emailed to the server's admin, with your username and email address."
)
"""Where feedback goes (H12-5b): the server's database and its backups, never a model provider."""

POLICY_UNREADABLE = "The policy file set on the server cannot be read: ask the server's admin."
"""What the page says when the policy file cannot be read (the details go to the server's log)."""

CODEX_NOTE = (
    "the Codex CLI may take its address from its own settings on the server rather than"
    " OPENAI_BASE_URL"
)

LOCAL_NOTE = (
    "a project's own settings may name another address for this model server; the project's"
    " settings page shows it"
)
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _host(url: str) -> str:
    return urlsplit(url).hostname or url


def _runtime_url(name: str) -> str | None:
    """The address runtime ``name`` sends to: the SDKs' own base-URL variables when set, else the
    provider's address from :mod:`literate.api.config`; ``None`` for the scripted fake."""
    openai_url = os.environ.get("OPENAI_BASE_URL") or api_config.OPENAI_BASE_URL
    anthropic_url = os.environ.get("ANTHROPIC_BASE_URL") or api_config.ANTHROPIC_MODELS_URL
    return {
        "openai": openai_url,
        "codex": openai_url,
        "anthropic": anthropic_url,
        "claude_agent_sdk": anthropic_url,
        "local": local_adapter.base_url_from_env(),
    }.get(name)


def _providers(facts: dict[str, Any]) -> list[dict[str, Any]]:
    providers = []
    for runtime in facts["runtimes"]:
        url = _runtime_url(runtime["name"])
        if not runtime["ready"] or url is None:
            continue
        host = _host(url)
        models = [runtime["default_model"]] if runtime["default_model"] else []
        models += [m["id"] for m in runtime["models"] if m["id"] not in models]
        providers.append(
            {
                "runtime": runtime["name"],
                "host": host,
                "on_this_server": host in LOCAL_HOSTS,
                "default": runtime["name"] == facts["default_runtime"],
                "models": models,
                "note": {"local": LOCAL_NOTE, "codex": CODEX_NOTE}.get(runtime["name"]),
                "connection": None,
            }
        )
    return providers


CHECKED_NOTE = "a model check on this project sent titles and abstracts here"
"""Said of a connection the project's papers went to only through a model check (H13-6c)."""


def _entry(runtime: str, host: str, model: str, name: str, note: str | None) -> dict[str, Any]:
    return {
        "runtime": runtime,
        "host": host,
        "on_this_server": host in LOCAL_HOSTS,
        "default": False,
        "models": [model] if model else [],
        "note": note,
        "connection": name,
    }


def _checked(store: Store) -> dict[int, list[dict[str, Any]]]:
    """The connections the project's ``model.checked`` events used, by id: every such event's
    data, oldest first (a connection's address may have changed between checks)."""
    found: dict[int, list[dict[str, Any]]] = {}
    for event in store.read("events"):
        if event.kind == MODEL_CHECKED and event.data.get("connection") is not None:
            found.setdefault(int(event.data["connection"]), []).append(event.data)
    return found


def _recorded(pk: int, events: list[dict[str, Any]], current: str | None) -> list[dict[str, Any]]:
    """An entry for each distinct host the checks recorded for connection ``pk`` other than its
    ``current`` one (``None``: deleted): the papers went there, wherever it points now."""
    entries: list[dict[str, Any]] = []
    seen = {current}
    for data in events:
        host = data.get("connection_host")
        if not host or host in seen:
            continue
        seen.add(host)
        name = data.get("connection_name") or f"connection {pk}"
        entries.append(
            _entry(
                str(data.get("runtime") or ""),
                str(host),
                str(data.get("model") or ""),
                str(name),
                CHECKED_NOTE,
            )
        )
    return entries


def _connection_providers(ctx: ApiContext, user: Any, project: str | None) -> list[dict[str, Any]]:
    """The hosts of ``user``'s own model connections and, for a ``project`` ``user`` is a member
    of, of the one it runs on (only while that connection's owner owns the project: otherwise
    runs are refused) and of every connection a model check of it used (whoever owns it now, and
    after it is deleted: the papers went there). Once each, by name."""
    rows = {row.pk: row for row in ConnectionRow.objects.filter(owner=user)}
    notes: dict[int, str] = {}
    gone: list[dict[str, Any]] = []
    if project and role_of(user, project) is not None:
        try:
            store = ctx.store(project)
            named = load_config(store).connection
            checked = _checked(store)
        except (ReviewConfigError, StoreError, ValueError):  # no such project, unreadable config
            named, checked = None, {}
        if named is not None:
            row = ConnectionRow.objects.select_related("owner").filter(pk=named).first()
            if row is not None and role_of(row.owner, project) == OWNER:
                rows[row.pk] = row
        saved = ConnectionRow.objects.select_related("owner").in_bulk(list(checked))
        for pk, events in checked.items():
            if pk in saved:
                rows.setdefault(pk, saved[pk])
                current = as_connection(saved[pk]).host
                # only a host a check sent papers to (older events recorded none) gets the note
                sent = any(d.get("connection_host") in (None, current) for d in events)
                if sent and (pk != named or role_of(saved[pk].owner, project) != OWNER):
                    notes[pk] = CHECKED_NOTE
                gone += _recorded(pk, events, current)
            else:  # deleted since: as the events recorded it
                gone += _recorded(pk, events, None)
    found: list[ModelConnection] = [as_connection(row) for row in rows.values()]
    listed = [
        _entry(c.runtime, c.host, c.model, c.name, notes.get(pk))
        for pk, c in zip(rows, found, strict=True)
    ]
    return sorted(listed + gone, key=lambda e: (e["connection"], e["host"]))


def _policy() -> dict[str, Any]:
    value = os.environ.get(POLICY_ENV, "").strip()
    if not value:
        return {"written": False, "text": NO_POLICY, "problem": None}
    path = Path(value)
    if "\n" not in value and path.is_absolute():
        try:
            return {"written": True, "text": path.read_text(encoding="utf-8"), "problem": None}
        except (OSError, UnicodeDecodeError) as exc:
            log.error("%s names %s, which cannot be read: %s", POLICY_ENV, value, exc)
            return {"written": False, "text": NO_POLICY, "problem": POLICY_UNREADABLE}
    return {"written": True, "text": value, "problem": None}


def data_use(connections: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """The facts behind ``GET /data-use``; ``connections`` are the person's model connections'
    providers (:func:`_connection_providers`)."""
    facts = api_config.server_config()
    databases = [
        {"name": c["name"], "host": _host(CONNECTOR_URLS[c["name"]])}
        for c in facts["connectors"]
        if c["ready"] and c["name"] in CONNECTOR_URLS
    ]
    bucket = os.environ.get(BUCKET_ENV, "").strip() or None
    return {
        "providers": _providers(facts) + (connections or []),
        "stages": [{"stage": stage, "sends": sends} for stage, _, sends in STAGES],
        # Explore's pilot counts still reach the databases while the switch is on, until #974
        # takes the connectors out: say so (review of #976, R1-1)
        "search": {"enabled": searching_enabled(), "databases": databases},
        "storage": {
            "files_dir": str(settings.LITERATE_FILES_DIR),
            "database_host": settings.DATABASES["default"].get("HOST") or None,
            "backup_bucket": bucket,
        },
        "policy": _policy(),
        "feedback": FEEDBACK,
        "billing": BILLING + (BILLING_SERVER if facts["server_models"] else ""),
    }


def register(api: NinjaAPI, ctx: ApiContext) -> None:
    """Add ``GET /data-use`` (any logged-in person)."""

    @api.get("/data-use", response={200: dict[str, Any]})
    def data_use_route(request: HttpRequest, project: str | None = None) -> dict[str, Any]:
        """Where this server sends a project's papers and questions."""
        return data_use(_connection_providers(ctx, request.user, project))
