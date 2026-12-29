"""The Celery app of the Django server (SPEC §3.10 "Jobs"): stage runs and other long jobs run in
a worker process, from a Redis broker (``REDIS_URL``).

``celery -A literate_server.celery worker`` runs the worker (the ``worker`` service of the compose
files); the web processes only send it messages. Two tasks: :func:`literate_server.jobs.run`
runs a job kind of :mod:`literate.api.jobs` by name (what a job is and where it stands is in
Postgres, ``jobs``, not in the broker, so no result backend is used), and
``literate.email_feedback`` (:func:`literate_server.feedback.mail.email_feedback`, #989) emails a
feedback note to the admin.
"""

from __future__ import annotations

import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "literate_server.settings")

app = Celery("literate")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.conf.imports = (
    "literate_server.jobs",
    "literate_server.feedback.mail",
)  # the job task and start-up recovery; feedback email (#989)
