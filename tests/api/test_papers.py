"""Previewing papers: the library, one record, its PDF and page text, and a search run (H5-3a)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from literate.core.flow import ProjectFlow
from literate.core.models import PaperRecord, SearchRun
from literate.core.store import UnknownRecordError
from tests.api.backends import ApiBackend
from tests.ingest.pdfgen import make_pdf

HUMAN = "dana"
PDF = make_pdf([["A Study Of Long Documents", "Abstract", "Page one text."], ["Second page."]])


@pytest.fixture
def client(backend: ApiBackend, tmp_path: Path) -> TestClient:
    client = backend.client()
    created = client.post(
        "/projects", json={"slug": "demo", "name": "Demo", "review_type": "scoping"}
    )
    assert created.status_code == 201
    uploaded = client.put(
        "/projects/demo/files/study.pdf",
        params={"by": HUMAN},
        content=PDF,
        headers={"Content-Type": "application/pdf"},
    )
    assert uploaded.status_code == 200, uploaded.text
    store = ProjectFlow.open(tmp_path, "demo").store
    store.write_paper(
        PaperRecord(
            id="openalex-W1",
            title="Found by a search",
            authors=["Ada Lovelace"],
            year=2024,
            doi="10.1/x",
            abstract="What it found.",
            source="openalex",
            found_via="search:s-1",
            url="https://openalex.org/W1",
            pdf_url="https://example.org/w1.pdf",
        )
    )
    store.create_search_run(
        SearchRun(
            run_id="s-1",
            database="openalex",
            query="llm",
            hits=1,
            records=[PaperRecord(id="openalex-W1", title="Found by a search", source="openalex")],
        )
    )
    return client


def _upload_id(client: TestClient) -> str:
    papers = client.get("/projects/demo/papers").json()["papers"]
    return next(p["id"] for p in papers if p["has_pdf"])


def test_a_paper_whose_text_read_poorly_says_so_in_the_list_and_its_record(
    client: TestClient, tmp_path: Path
) -> None:
    # H13-11: the routes pass the paper's own list on, they do not make one up
    problems = ["3 pages have no text out of 4: they may be scanned images."]
    store = ProjectFlow.open(tmp_path, "demo").store
    paper_id = _upload_id(client)
    changed = {"text_problems": problems, "ocr_pages": [2, 3]}  # and the pages read by OCR
    store.write_paper(store.read_paper(paper_id).model_copy(update=changed))
    listed = {p["id"]: p for p in client.get("/projects/demo/papers").json()["papers"]}
    assert listed[paper_id]["text_problems"] == problems
    assert listed[paper_id]["ocr_pages"] == [2, 3]
    assert listed["openalex-W1"]["text_problems"] == []
    assert listed["openalex-W1"]["ocr_pages"] == []
    assert client.get(f"/projects/demo/papers/{paper_id}").json()["text_problems"] == problems


def test_list(client: TestClient) -> None:
    papers = {p["title"]: p for p in client.get("/projects/demo/papers").json()["papers"]}
    found = papers["Found by a search"]
    assert found["has_pdf"] is False and found["source"] == "openalex"
    assert found["pdf_url"] == "https://example.org/w1.pdf" and "abstract" not in found
    assert found["has_abstract"] is True
    upload = next(p for p in papers.values() if p["has_pdf"])
    assert upload["has_text"] is True and upload["pages"] == 2 and upload["found_via"] == "upload"
    # H13-11: what was wrong with the text read from the PDF (nothing here), for every paper
    assert upload["text_problems"] == [] and found["text_problems"] == []
    assert client.get(f"/projects/demo/papers/{upload['id']}").json()["text_problems"] == []


def test_one_paper(client: TestClient) -> None:
    paper = client.get("/projects/demo/papers/openalex-W1").json()
    assert paper["abstract"] == "What it found." and paper["authors"] == ["Ada Lovelace"]
    assert paper["has_pdf"] is False


def test_pdf_inline(client: TestClient) -> None:
    response = client.get(f"/projects/demo/papers/{_upload_id(client)}/pdf")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"].startswith("inline")
    assert response.headers["content-length"] == str(len(PDF))
    assert response.content == PDF


def test_the_pdf_is_closed_and_named_as_in_fastapi(
    backend: ApiBackend, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The handle ``open_file`` gave is closed once the body is sent, on the server; a name
    that needs quoting is sent as ``filename*``, an inline disposition either way."""
    from literate.api import gather

    client = backend.client()
    client.post("/projects", json={"slug": "demo", "name": "Demo", "review_type": "scoping"})
    uploaded = client.put("/projects/demo/files/my study.pdf", params={"by": HUMAN}, content=PDF)
    assert uploaded.status_code == 200, uploaded.text
    opened: list[Any] = []
    real = gather.open_file_of_paper

    def spy(*args: Any) -> Any:
        handle, name = real(*args)
        opened.append(handle)
        return handle, name

    monkeypatch.setattr(gather, "open_file_of_paper", spy)
    response = client.get(f"/projects/demo/papers/{_upload_id(client)}/pdf")
    assert response.content == PDF
    assert response.headers["content-disposition"] == "inline; filename*=utf-8''my%20study.pdf"
    assert len(opened) == 1 and opened[0].closed


def test_pages(client: TestClient) -> None:
    pages = client.get(f"/projects/demo/papers/{_upload_id(client)}/pages").json()["pages"]
    assert [p["page"] for p in pages] == [1, 2] and "Second page." in pages[1]["text"]


def test_missing_page_text_is_a_404(
    client: TestClient, backend: ApiBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A paper whose ``text_path`` is set but whose page text cannot be read is a 404."""
    paper_id = _upload_id(client)

    def gone(self: object, paper_id: str) -> Any:
        raise UnknownRecordError(f"no page text for {paper_id}")

    monkeypatch.setattr(type(backend.open("demo")), "read_pages", gone)
    response = client.get(f"/projects/demo/papers/{paper_id}/pages")
    assert response.status_code == 404 and paper_id in response.json()["detail"]


@pytest.mark.parametrize(
    "path",
    [
        "/projects/demo/papers/nope",
        "/projects/demo/papers/openalex-W1/pdf",  # a database record has no uploaded file
        "/projects/demo/papers/openalex-W1/pages",
        "/projects/demo/searches/s-404",
        "/projects/ghost/papers",
    ],
)
def test_not_found(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 404


def test_bad_ids_are_refused(client: TestClient) -> None:
    assert client.get("/projects/demo/papers/..%2F..%2Fproject").status_code in (404, 422)
    assert client.get("/projects/demo/papers/a.b").status_code == 422
    assert client.get("/projects/demo/searches/a.b").status_code == 422


def test_search_run_records(client: TestClient) -> None:
    run = client.get("/projects/demo/searches/s-1").json()
    assert run["database"] == "openalex"
    assert [r["title"] for r in run["records"]] == ["Found by a search"]


def test_abstract_typed_in_by_the_person(
    client: TestClient, backend: ApiBackend, tmp_path: Path
) -> None:
    store = backend.open("demo")
    paper_id = _upload_id(client)
    before = store.read_paper(paper_id)
    store.write_paper(before.model_copy(update={"abstract": None}))
    listed = {p["id"]: p for p in client.get("/projects/demo/papers").json()["papers"]}
    assert listed[paper_id]["has_abstract"] is False

    put = client.put(
        f"/projects/demo/papers/{paper_id}/abstract",
        json={"by": HUMAN, "text": "  We study agents\n that break rules.  "},
    )
    assert put.status_code == 200, put.text
    assert put.json()["abstract"] == "We study agents that break rules."
    assert put.json()["has_abstract"] is True
    assert (
        client.get(f"/projects/demo/papers/{paper_id}").json()["abstract"] == put.json()["abstract"]
    )
    listed = {p["id"]: p for p in client.get("/projects/demo/papers").json()["papers"]}
    assert listed[paper_id]["has_abstract"] is True
    event = [e for e in store.read("events") if e.kind == "paper.abstract_set"][-1]
    assert event.by == HUMAN and event.data == {
        "paper_id": paper_id,
        "chars": 33,
        "replaced": False,
    }

    again = client.put(
        f"/projects/demo/papers/{paper_id}/abstract", json={"by": HUMAN, "text": "Fixed."}
    )
    assert again.status_code == 200, again.text
    assert again.json()["abstract"] == "Fixed."
    replaced = [e for e in store.read("events") if e.kind == "paper.abstract_set"][-1]
    assert replaced.data["replaced"] is True

    # blank text, unknown paper, invalid id, missing/agent name and overlong text are refused
    assert (
        client.put(
            f"/projects/demo/papers/{paper_id}/abstract", json={"by": HUMAN, "text": "   "}
        ).status_code
        == 422
    )
    assert (
        client.put(
            "/projects/demo/papers/p-none/abstract", json={"by": HUMAN, "text": "x"}
        ).status_code
        == 422
    )
    assert (
        client.put(
            "/projects/demo/papers/a.b/abstract", json={"by": HUMAN, "text": "x"}
        ).status_code
        == 422
    )
    assert (
        client.put(
            f"/projects/demo/papers/{paper_id}/abstract", json={"by": "", "text": "x"}
        ).status_code
        == 422
    )
    assert (
        client.put(
            f"/projects/demo/papers/{paper_id}/abstract", json={"by": "filter-agent", "text": "x"}
        ).status_code
        == 422
    )
    assert (
        client.put(
            f"/projects/demo/papers/{paper_id}/abstract", json={"by": HUMAN, "text": "x" * 20_001}
        ).status_code
        == 422
    )
    assert store.read_paper(paper_id).abstract == "Fixed."
    # a refused request records nothing: still the two events of the two saves
    assert len([e for e in store.read("events") if e.kind == "paper.abstract_set"]) == 2
