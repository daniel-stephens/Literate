"""Approval checks registered per checkpoint (H8-0, contract C10).

Each H8 track registers the checks that must pass before its checkpoint can be approved, from its
own module, instead of adding a branch to :meth:`literate.core.flow.ProjectFlow.approve`. A check
takes the project store and the approver and returns ``None`` when approval may go ahead, or the
reason it may not; :func:`blocking_reason` runs them in the order of :data:`CHECK_MODULES`, then
in registration order.

Modules holding checks are listed in :data:`CHECK_MODULES` and imported the first time checks run,
so a check is registered whether or not its module was imported elsewhere. A module registers its
checks once per process, into this dict: a test must never replace :data:`APPROVAL_CHECKS`; it
replaces one checkpoint's list instead (``monkeypatch.setitem(APPROVAL_CHECKS, "project", [])``).
"""

from __future__ import annotations

import importlib
from collections.abc import Callable

from literate.core.store_api import Store

Check = Callable[[Store, str], str | None]
"""``check(store, by)``: ``None`` to allow approval, else the reason it is refused."""

APPROVAL_CHECKS: dict[str, list[Check]] = {}
"""Checks per checkpoint, in registration order."""

CHECK_MODULES: tuple[str, ...] = (
    "literate.core.fulltext",  # H8-3: every sought report settled
    "literate.core.screening_checks",  # H8-0: every full-text candidate decided
    "literate.core.dual",  # H8-4
    "literate.core.appraisal",  # H8-5: every judgement confirmed or overridden by a person
    "literate.core.synthesis_plan",  # H8-6: an approved synthesis plan; certainty in the report
    "literate.core.synthesis",  # H8-11: the report cites the included papers
)
"""Modules that register checks when imported, in the order their checks run (the most specific
reason first); each H8 track adds its own line."""

_loaded = False


def approval_check(checkpoint: str) -> Callable[[Check], Check]:
    """Decorator: register ``check`` for ``checkpoint``. Registering the same function twice is a
    no-op, so re-importing a module does not run its check twice."""

    def register(check: Check) -> Check:
        checks = APPROVAL_CHECKS.setdefault(checkpoint, [])
        if check not in checks:
            checks.append(check)
        return check

    return register


def _load() -> None:
    global _loaded
    if not _loaded:
        for module in CHECK_MODULES:
            importlib.import_module(module)
        _loaded = True


def _module_order(check: Check) -> int:
    """Checks run in :data:`CHECK_MODULES` order, whichever module was imported first (a check
    from elsewhere, a test's, runs after them); ``sorted`` keeps registration order within one."""
    module = getattr(check, "__module__", "")
    return CHECK_MODULES.index(module) if module in CHECK_MODULES else len(CHECK_MODULES)


def blocking_reason(store: Store, checkpoint: str, by: str) -> str | None:
    """The first reason a registered check gives for refusing to approve ``checkpoint``, or
    ``None`` when every check passes (or none is registered)."""
    _load()
    for check in sorted(APPROVAL_CHECKS.get(checkpoint, []), key=_module_order):
        reason = check(store, by)
        if reason is not None:
            return reason
    return None
