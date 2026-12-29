"""A project with a protocol and seed papers, gathered by upload (what ``tests/stages/test_search``
built before #973 took searching out): shared by the tests that need a library."""

from __future__ import annotations

from literate.core.flow import ProjectFlow
from literate.core.models import PaperRecord
from literate.core.protocol import Criterion, Protocol, Question, protocol_to_yaml

HUMAN = "dana"
SEEDS = [
    PaperRecord(id="p-doi", title="Something else entirely", doi="10.48550/ARXIV.2501.15089"),
    PaperRecord(id="p-title", title="PERK - long-context reasoning as test-time learning!"),
    PaperRecord(id="p-missed", title="A paper no query finds", doi="10.9/none"),
]
"""Three papers with a title (and two with a DOI)."""


def protocol() -> Protocol:
    """A small protocol: one question and one inclusion criterion."""
    return Protocol(
        review_question="How are LLMs evaluated on long-document reasoning?",
        questions=(Question(id="Q1", text="Which benchmark is used?"),),
        inclusion=(Criterion(id="I1", text="Evaluates an LLM"),),
    )


def to_upload_review(flow: ProjectFlow, seeds: list[PaperRecord]) -> None:
    """Approve the project and the protocol, write ``seeds`` and submit ``gather.upload``."""
    flow.approve("project", by=HUMAN)
    flow.start_drafting("scoping", by="scoping-agent")
    flow.store.write_version("protocol", protocol_to_yaml(protocol()))
    flow.submit("scoping", by="scoping-agent")
    flow.approve("scoping", by=HUMAN)
    flow.start_drafting("gather.upload", by=HUMAN)
    for seed in seeds:
        flow.store.write_paper(seed)
    flow.submit("gather.upload", by=HUMAN)


def to_filter(flow: ProjectFlow, seeds: list[PaperRecord]) -> None:
    """:func:`to_upload_review`, then the person approves ``gather.upload``: the two search steps
    are closed as skipped and the project is at ``filter``."""
    to_upload_review(flow, seeds)
    flow.approve("gather.upload", by=HUMAN)
