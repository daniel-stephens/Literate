"""Every route that takes a file or a large body refuses a wrong type and a body over its limit,
with a message naming the limit (H12-4a); ``docs/DEPLOY.md`` lists the same routes."""

from __future__ import annotations

import base64
import re
from pathlib import Path

import pytest
from django.conf import settings

from literate.api import gather
from literate.api.gather import MAX_EXPORT_BASE64, MAX_UPLOAD_BYTES
from literate.core.attachments import MAX_ATTACHMENT_BYTES
from literate.core.flow import ProjectFlow
from tests.api.backends import ApiBackend, ApiClient
from tests.api.test_imports_api import _body
from tests.ingest.test_upload import HUMAN, _to_upload

pytestmark = pytest.mark.postgres

DEPLOY = Path(__file__).resolve().parents[2] / "docs" / "DEPLOY.md"
ROUTES = {
    ("PUT", "/api/projects/{slug}/files/{name}"),
    ("PUT", "/api/projects/{slug}/attachments/{name}"),
    ("POST", "/api/projects/{slug}/imports"),
    ("ANY", "every other JSON body"),
}
"""The routes that take a file or a large body, as ``docs/DEPLOY.md`` lists them."""


@pytest.fixture
def client(backend: ApiBackend, tmp_path: Path) -> ApiClient:
    _to_upload(ProjectFlow.create(tmp_path, "demo", "Demo", "scoping"))
    return backend.client()


def _refused(answer: object, *words: str) -> None:
    status, detail = answer.status_code, answer.json()["detail"]  # type: ignore[attr-defined]
    assert status in (413, 422), (status, detail)
    for word in words:
        assert word in detail, detail


def test_the_pdf_upload_takes_only_a_pdf_of_at_most_50_mb(
    client: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert MAX_UPLOAD_BYTES == 50 * 1024 * 1024
    url = f"/projects/demo/files/paper.pdf?by={HUMAN}"
    _refused(client.put(url, content=b"PK\x03\x04 a zip"), "paper.pdf is not a PDF")
    # the cap itself is checked with a small one, not 50 MB built in memory (#546)
    monkeypatch.setattr(gather, "MAX_UPLOAD_BYTES", 1024 * 1024)
    _refused(client.put(url, content=b"%PDF" + b"x" * 1024 * 1024), "larger than 1 MB")
    under = client.put(url, content=b"%PDF" + b"x" * 1024)
    assert "larger than" not in under.text  # a small file is not refused for its size


def test_an_attachment_is_a_pdf_docx_txt_or_md_of_at_most_20_mb(client: ApiClient) -> None:
    assert MAX_ATTACHMENT_BYTES == 20 * 1024 * 1024
    url = "/projects/demo/attachments/{}?by=" + HUMAN
    _refused(client.put(url.format("run.exe"), content=b"MZ"), "use .pdf, .docx, .txt, .md")
    _refused(client.put(url.format("a.pdf"), content=b"not a pdf"), "a.pdf cannot be read")
    big = b"x" * (MAX_ATTACHMENT_BYTES + 1)
    _refused(client.put(url.format("big.txt"), content=big), "larger than 20 MB")


def test_an_import_is_a_known_export_format_of_at_most_20_mb(client: ApiClient) -> None:
    binary = base64.b64encode(b"\x00\x01\x02 no format here").decode()
    _refused(
        client.post("/projects/demo/imports", json=_body(file="x.bin", content_base64=binary)),
        "not a RIS, MEDLINE (.nbib), BibTeX or CSV export",
    )
    over = _body(content_base64="A" * (MAX_EXPORT_BASE64 + 4))  # under Django's body limit
    _refused(client.post("/projects/demo/imports", json=over), "larger than 20 MB")


def test_every_other_json_body_is_json_under_the_servers_limit(client: ApiClient) -> None:
    limit = settings.DATA_UPLOAD_MAX_MEMORY_SIZE
    url = "/projects/demo/notes/p1"
    not_json = client.put(url, content=b"\x00\x01", headers={"Content-Type": "application/json"})
    _refused(not_json, "Cannot parse request body")
    big = client.put(url, json={"by": HUMAN, "text": "x" * limit})
    _refused(big, f"larger than the server's limit of {limit} bytes")


def test_docs_list_every_route_with_its_limit() -> None:
    text = DEPLOY.read_text(encoding="utf-8")
    section = text.split("### Upload limits", 1)[1].split("\n## ", 1)[0]
    rows = re.findall(r"^\| (\w+) \| ([^|]+?) \|", section, flags=re.MULTILINE)
    listed = {(method, path.strip("` ")) for method, path in rows if method != "Method"}
    assert listed == ROUTES
