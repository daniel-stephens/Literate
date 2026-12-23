"""The attachment routes: attach, list and remove the person's own documents."""

from __future__ import annotations

from pathlib import Path

import pytest
from starlette.testclient import TestClient

from literate.core.attachments import MAX_ATTACHMENT_BYTES
from tests.api.backends import ApiBackend
from tests.ingest.pdfgen import make_pdf


@pytest.fixture
def client(backend: ApiBackend, tmp_path: Path) -> TestClient:
    client = backend.client()
    created = client.post(
        "/projects", json={"slug": "demo", "name": "Demo", "review_type": "scoping"}
    )
    assert created.status_code == 201
    return client


def test_attach_list_and_remove(client: TestClient, backend: ApiBackend) -> None:
    pdf = client.put(
        "/projects/demo/attachments/proposal.pdf",
        params={"by": "dana"},
        content=make_pdf([["Tutoring chatbots in schools"]]),
    )
    assert pdf.status_code == 200 and pdf.json()["name"] == "proposal.pdf"
    notes = client.put(
        "/projects/demo/attachments/notes.md", params={"by": "dana"}, content=b"After 2020."
    )
    assert notes.json() == {"name": "notes.md", "chars": 11}
    listed = client.get("/projects/demo/attachments").json()["attachments"]
    assert [a["name"] for a in listed] == ["notes.md", "proposal.pdf"]
    assert backend.open("demo").list_papers() == []  # never the library
    removed = client.delete("/projects/demo/attachments/notes.md", params={"by": "dana"})
    assert removed.json() == {"removed": "notes.md"}
    assert [a["name"] for a in client.get("/projects/demo/attachments").json()["attachments"]] == [
        "proposal.pdf"
    ]
    gone = client.delete("/projects/demo/attachments/notes.md", params={"by": "dana"})
    assert gone.status_code == 404


def test_refusals(client: TestClient) -> None:
    def put(name: str, data: bytes, by: str = "dana") -> tuple[int, str]:
        sender = client if by == "dana" else client.as_user(by, "demo")
        response = sender.put(f"/projects/demo/attachments/{name}", params={"by": by}, content=data)
        return response.status_code, response.json()["detail"]

    assert put("slides.pptx", b"x") == (
        422,
        "slides.pptx is not a type that can be attached; use .pdf, .docx, .txt, .md",
    )
    code, detail = put("scan.pdf", make_pdf([[]]))
    assert code == 422 and "scanned PDF" in detail
    code, _ = put("notes.md", b"x", by="agent")
    assert code == 409
    code, detail = put("big.txt", b"x" * (MAX_ATTACHMENT_BYTES + 1))
    assert code == 422 and "larger than 20 MB" in detail
    assert client.get("/projects/demo/attachments").json() == {"attachments": []}


def test_an_attachment_over_django_s_in_memory_limit_is_read(client: TestClient) -> None:
    """Django refuses ``request.body`` over 2.5 MB; the route reads the body in chunks."""
    text = b"Tutoring chatbots in schools. " * (3 * 1024 * 1024 // 30)
    added = client.put("/projects/demo/attachments/long.txt", params={"by": "dana"}, content=text)
    assert added.status_code == 200 and added.json()["chars"] == len(text.strip())
