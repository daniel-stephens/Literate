"""Who did what on the server (H12-4b, SPEC §7 H12-4): one row per event in the ``activity``
table, for an admin to read with ``python -m literate_server activity``.

What is recorded, and what never is, is in ``decisions/550.md``: the time, the username, the client
address, the kind of event, the project, the method and route, and the status. Never a request
body, a password, an API key or a paper's text. Rows are append-only from the app; only
``pruneactivity`` removes those older than ``LITERATE_ACTIVITY_DAYS``.
"""
