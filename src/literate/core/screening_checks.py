"""Approval checks of the screening checkpoints added by the systematic review contract (H8-0).

Approving ``filter.fulltext`` is refused while a full-text candidate (an ``include`` or ``unsure``
at title/abstract, :func:`~literate.core.decisions.fulltext_candidates`) has neither a final
full-text decision nor a record that its report was not retrieved. Without it a review could
approve full-text screening having screened nothing and go on with no included papers. H8-3 adds
its own checks (for example, a person's check of every agent decision) next to this one.
"""

from __future__ import annotations

from literate.core.decisions import FULLTEXT, final_decisions, fulltext_candidates, not_retrieved
from literate.core.gates import approval_check
from literate.core.store import ProjectStore


@approval_check(FULLTEXT)
def every_candidate_decided(store: ProjectStore, by: str) -> str | None:
    """Refuse while a full-text candidate is neither decided nor marked not retrieved."""
    decided = final_decisions(store, FULLTEXT)
    gone = not_retrieved(store)
    missing = [p for p in fulltext_candidates(store) if p not in decided and p not in gone]
    if not missing:
        return None
    shown = ", ".join(missing[:5]) + (" …" if len(missing) > 5 else "")
    return (
        f"{len(missing)} paper{'s' if len(missing) != 1 else ''} need a full-text decision or "
        f"a record that the report was not retrieved ({shown})"
    )
