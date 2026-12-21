"""The server's tests run against Postgres (pytest-django). Django is set up, and the tests marked
``postgres`` are skipped without a ``DATABASE_URL``, in ``tests/conftest.py``, because the API
tests of ``tests/api`` run on the server too (``tests/api/backends.py``)."""
