"""Which adopted protocol versions a record still counts under (H1-11a).

A screening decision or an answer is recorded against the protocol version adopted when it was made
(SPEC §2 rule 3). When a later version is adopted (scoping approved again after a go-back, or an
amendment), a record still counts if what it depends on did not change:

- a screening decision depends on the criteria: it counts under every adopted version whose
  inclusion and exclusion criteria (ids and texts) are the same as the adopted one's;
- an answer depends on its question: it counts under every adopted version whose question with that
  id has the same text, answer type and categories.

Seeded samples use an earlier version where that keeps a calibration blind: the screening samples
the earliest version with the same criteria, and the review sample the base of a chain of adopted
versions that each share a question with an earlier one (:func:`review_base`). A person's carried-
over answers on papers outside the old sample were mostly given after seeing the agent's, so a new
review sample could pick them up and inflate the agreement; keeping the sample means a changed
question is answered afresh on papers already calibrated blind.
"""

from __future__ import annotations

from typing import TypeAlias

from literate.core.protocol import Protocol, ProtocolError, protocol_from_yaml
from literate.core.store import ProjectStore, StoreError

ADOPTION_EVENTS = ("protocol.adopted", "protocol.amended")
"""Events whose ``data.version`` is a protocol version the project adopted."""


CriteriaKey: TypeAlias = tuple[tuple[tuple[str, str], ...], tuple[tuple[str, str], ...]]
QuestionKey: TypeAlias = tuple[str, str, tuple[str, ...], str] | None


def adopted_versions(store: ProjectStore) -> list[int]:
    """Every protocol version the project has adopted, ascending, the current one included.

    An adoption is known from its event, from ``project.yaml`` (the version in force), or from a
    decision or answer recorded under it (records are only made under an adopted version), so an
    adoption whose event failed to be written (``ProjectFlow.approve`` tolerates that) still counts.
    """
    versions = {
        int(e.data["version"])
        for e in store.read("events")
        if e.kind in ADOPTION_EVENTS and isinstance(e.data.get("version"), int)
    }
    versions |= {d.protocol_version for d in store.read("decisions") if d.protocol_version >= 1}
    versions |= {a.protocol_version for a in store.read("answers") if a.protocol_version >= 1}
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


def _criteria(protocol: Protocol) -> CriteriaKey:
    return (
        tuple((c.id, c.text) for c in protocol.inclusion),
        tuple((c.id, c.text) for c in protocol.exclusion),
    )


def _question_key(protocol: Protocol, question_id: str) -> QuestionKey:
    for q in protocol.questions:
        if q.id == question_id:
            return q.record_key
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
    return _question_versions(store.meta.protocol_version, _protocols(store))


def _question_versions(current: int, protocols: dict[int, Protocol]) -> dict[str, frozenset[int]]:
    if current not in protocols:
        return {}
    out: dict[str, frozenset[int]] = {}
    for q in protocols[current].questions:
        wanted = _question_key(protocols[current], q.id)
        out[q.id] = frozenset(v for v, p in protocols.items() if _question_key(p, q.id) == wanted)
    return out


def review_versions(store: ProjectStore) -> frozenset[int]:
    """Adopted versions whose extract questions (the ones the review calibration compares) are all
    the same as the current one's; gap questions have no per-paper answers and do not count."""
    current = store.meta.protocol_version
    protocols = _protocols(store)
    if current not in protocols:
        return frozenset({current})
    extract = {q.id for q in protocols[current].extract_questions}
    by_question = {
        q: versions
        for q, versions in _question_versions(current, protocols).items()
        if q in extract
    }
    common = frozenset.intersection(*by_question.values())
    count = len(extract)
    return frozenset(v for v in common if len(protocols[v].extract_questions) == count)


def screening_base(store: ProjectStore) -> int:
    """The earliest version in :func:`screening_versions`: the seed of the screening samples."""
    return min(screening_versions(store))


def review_base(store: ProjectStore) -> int:
    """The seed of the review sample, kept along a chain of amendments.

    Walking the adopted versions in order, a version that shares at least one extract question
    (same id, text, answer type, categories and kind) with an earlier one takes the earliest base
    among those versions; one that shares none is its own base. So the sample stays the papers
    calibrated blind for as long as any answer carried over from them still counts.
    """
    current = store.meta.protocol_version
    return review_bases(store).get(current, current)


def review_bases(store: ProjectStore) -> dict[int, int]:
    """:func:`review_base` of every adopted version, by version.

    Two lines of versions can merge: v1 {Q1} and v2 {Q2} have their own samples, and v3 {Q1, Q2}
    takes base 1. A person's answers recorded under v2 were not given blind on v1's sample, so the
    review calibration counts only answers recorded under a version with the current base (#268).
    """
    protocols = _protocols(store)
    keys = {
        version: {(q.id, _question_key(p, q.id)) for q in p.extract_questions}
        for version, p in protocols.items()
    }
    base: dict[int, int] = {}
    for version in sorted(protocols):
        shared = [base[earlier] for earlier in base if keys[version] & keys[earlier]]
        base[version] = min(shared, default=version)
    return base
