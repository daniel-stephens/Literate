"""A batch of PDFs sent one request per file reopens and submits gather.upload once (#232)."""

from __future__ import annotations

from pathlib import Path

from literate.core.flow import ProjectFlow
from tests.api.backends import ApiBackend
from tests.ingest.pdfgen import make_pdf
from tests.ingest.test_upload import HUMAN, _to_upload


def _pdf(title: str) -> bytes:
    return make_pdf([[title, "Ann Author, Bob Writer", "Abstract", "Text."]])


def test_a_batch_reopens_and_submits_the_upload_step_once(
    backend: ApiBackend, tmp_path: Path
) -> None:
    flow = ProjectFlow.create(tmp_path, "demo", "Demo", "scoping")
    _to_upload(flow)
    client = backend.client()

    def put(name: str, title: str, submit: bool | None = None) -> dict[str, object]:
        params: dict[str, object] = {"by": HUMAN}
        if submit is not None:
            params["submit"] = str(submit).lower()
        answer = client.put(
            f"/projects/demo/files/{name}",
            params=params,
            content=_pdf(title),
            headers={"Content-Type": "application/pdf"},
        )
        assert answer.status_code == 200, answer.text
        return dict(answer.json())

    first = put("a.pdf", "A Study Of Long Documents")  # an ordinary upload: submitted
    assert first["status"] == "awaiting_review" and first["submitted"] is True
    before = len(ProjectFlow.open(tmp_path, "demo").store.read("events"))
    # a batch of three while the library awaits review: only the last request submits
    one = put("b.pdf", "Another Study Of Reasoning", submit=False)
    two = put("c.pdf", "A Third Study Of Narratives", submit=False)
    assert (one["status"], two["status"]) == ("drafting", "drafting")
    assert one["submitted"] is False and two["submitted"] is False
    last = put("d.pdf", "A Fourth Study Of Tables")
    assert last["status"] == "awaiting_review" and last["submitted"] is True
    assert last["library_size"] == 4
    events = ProjectFlow.open(tmp_path, "demo").store.read("events")[before:]
    moves = [e.kind for e in events if e.kind.startswith("stage.")]
    assert moves == ["stage.reopen", "stage.submit"]  # one of each for the whole batch
