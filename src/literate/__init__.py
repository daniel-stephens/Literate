"""LITERATE harness: a staged, human-approved literature review agent.

The package layout follows ``docs/SPEC.md`` §3: ``core`` (project store, stage machine, settings),
``runtime`` (LLM backends; the only package allowed to import vendor SDKs), ``tools`` (the tool
registry), ``stages`` (one agent per stage), ``ingest`` (PDF text and metadata), ``export``
(reports, PRISMA, BibTeX, CSV) and ``api`` (the web API's logic, which the Django server in
``literate_server`` declares). The bibliographic database connectors (``connectors``) were taken
out in #974.
"""

import logging

QUIET_LOGGERS = ("httpx", "httpx2")
"""HTTP clients that log every request URL at INFO, query string and user info included. A local
model's address may carry a token (``connections/address.py``), and the LLM check and the OpenAI
SDK use these clients, so they log at WARNING only. The connectors set this until #974 took them
out (review of #979, R1-1); the server's ``LOGGING`` says the same."""

for _name in QUIET_LOGGERS:
    logging.getLogger(_name).setLevel(logging.WARNING)

__version__ = "0.0.1"

__all__ = ["QUIET_LOGGERS", "__version__"]
