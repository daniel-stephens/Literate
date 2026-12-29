"""LITERATE harness: a staged, human-approved literature review agent.

The package layout follows ``docs/SPEC.md`` §3: ``core`` (project store, stage machine, settings),
``runtime`` (LLM backends; the only package allowed to import vendor SDKs), ``tools`` (the tool
registry), ``stages`` (one agent per stage), ``ingest`` (PDF text and metadata), ``export``
(reports, PRISMA, BibTeX, CSV) and ``api`` (the web API's logic, which the Django server in
``literate_server`` declares). The bibliographic database connectors (``connectors``) were taken
out in #974.
"""

__version__ = "0.0.1"

__all__ = ["__version__"]
