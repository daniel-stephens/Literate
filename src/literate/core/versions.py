"""Which adopted protocol versions a record still counts under (H1-11a).

A screening decision or an answer is recorded against the protocol version adopted when it was made
(SPEC §2 rule 3). When a later version is adopted (scoping approved again after a go-back, or an
amendment), a record still counts if what it depends on did not change:

- a screening decision depends on the criteria: it counts under every adopted version whose
  inclusion and exclusion criteria (ids and texts) are the same as the adopted one's;
- an answer depends on its question: it counts under every adopted version whose question with that
  id has the same text, answer type and categories.

Seeded samples (the calibrations, the spot check) use the earliest such version, so a change that
leaves the criteria or the questions alone does not draw a new sample.
"""

from __future__ import annotations

from typing import Any

from literate.core.protocol import Protocol, ProtocolError, protocol_from_yaml
from literate.core.store import ProjectStore, StoreError

ADOPTION_EVENTS = ("protocol.adopted",)
"""Events whose ``data.version`` is a protocol version the project adopted."""


def adopted_versions(store: ProjectStore) -> list[int]:
    """Every protocol version the project has adopted, ascending, the current one included."""
    versions = {
        int(e.data["version"])
        for e in store.read("events")
        if e.kind in ADOPTION_EVENTS and isinstance(e.data.get("version"), int)
    }
    if store.meta.protocol_version >= 1:
        versions.add(store.meta.protocol_version)
    return sorted(versions)


def _protocols(store: ProjectStore) -> dict[int, Protocol]:
    """The readable adopted versions. One that cannot be read is left out: a record made under it
    then counts only under that version itself, as before H1-11a, and the stage that reads the
    protocol in force raises its own error for it."""
    protocols: dict[int, Protocol] = {}
    for version in adopted_versions(store):
        try:
            protocols[version] = protocol_from_yaml(store.read_version("protocol", version))
        except (ProtocolError, StoreError):
            continue
    return protocols


def _criteria(protocol: Protocol) -> Any:
    return (
        tuple((c.id, c.text) for c in protocol.inclusion),
        tuple((c.id, c.text) for c in protocol.exclusion),
    )


def _question_key(protocol: Protocol, question_id: str) -> Any:
    for q in protocol.questions:
        if q.id == question_id:
            return (q.text, q.answer_type, q.categories)
    return None


def screening_versions(store: ProjectStore) -> frozenset[int]:
    """Adopted versions with the same criteria as the current one (the current one included)."""
    current = store.meta.protocol_version
    protocols = _protocols(store)
    if current not in protocols:
        return frozenset({current})
    wanted = _criteria(protocols[current])
    return frozenset(v for v, p in protocols.items() if _criteria(p) == wanted)


def question_versions(store: ProjectStore) -> dict[str, frozenset[int]]:
    """Per question of the current protocol, the adopted versions holding the same question."""
    current = store.meta.protocol_version
    protocols = _protocols(store)
    if current not in protocols:
        return {}
    out: dict[str, frozenset[int]] = {}
    for q in protocols[current].questions:
        wanted = _question_key(protocols[current], q.id)
        out[q.id] = frozenset(v for v, p in protocols.items() if _question_key(p, q.id) == wanted)
    return out


def review_versions(store: ProjectStore) -> frozenset[int]:
    """Adopted versions whose questions are all the same as the current one's."""
    current = store.meta.protocol_version
    by_question = question_versions(store)
    if not by_question:
        return frozenset({current})
    common = frozenset.intersection(*by_question.values())
    protocols = _protocols(store)
    count = len(protocols[current].questions)
    return frozenset(v for v in common if len(protocols[v].questions) == count)


def screening_base(store: ProjectStore) -> int:
    """The earliest version in :func:`screening_versions`: the seed of the screening samples."""
    return min(screening_versions(store))


def review_base(store: ProjectStore) -> int:
    """The earliest version in :func:`review_versions`: the seed of the review sample."""
    return min(review_versions(store))
