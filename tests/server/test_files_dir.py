"""A files folder the server may not write to answers with a reason, not a bare 500 (#521 R1-1)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.api.backends import ApiBackend

pytestmark = pytest.mark.parametrize("backend", ["django"], indirect=True)


@pytest.mark.skipif(os.geteuid() == 0, reason="root may write anywhere")
def test_an_unwritable_files_folder_says_so(backend: ApiBackend, tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)  # readable, not writable: like /var/lib/literate/files on a laptop
    try:
        client = backend.client(root=locked / "files", raise_server_exceptions=False)
        response = client.post(
            "/projects", json={"slug": "demo", "name": "Demo", "review_type": "scoping"}
        )
    finally:
        locked.chmod(0o700)
    assert response.status_code == 500
    detail = response.json()["detail"]
    assert detail.startswith("The server cannot write its files: ")
    assert "LITERATE_FILES_DIR" in detail
