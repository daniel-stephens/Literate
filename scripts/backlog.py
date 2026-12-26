#!/usr/bin/env python3
"""The backlog as data: ``docs/backlog.yaml`` (AGENTS.md §2, step 1).

    scripts/backlog.py check                      validate the file
    scripts/backlog.py next                       the items that can start now
    scripts/backlog.py set <id> <status> [--issue N] [--pr N]

An item can start when its status is ``todo`` and every item it depends on is ``done``.
``docs/SPEC.md`` §7 keeps each item's description; this file keeps its state.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

import yaml

STATUSES = ("todo", "open", "done", "blocked")
FIELDS = {"id", "title", "milestone", "depends_on", "status", "issue", "pr", "note"}


class BacklogError(Exception):
    """A backlog file that breaks a rule."""


def load(path: Path) -> list[dict[str, Any]]:
    """The items of the backlog at ``path``, validated.

    Raises:
        BacklogError: a missing or unknown field, a repeated id, an unknown status or dependency,
            or a dependency cycle.
    """
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list) or not items:
        raise BacklogError("the file needs a non-empty 'items' list")
    return validate(items)


def validate(items: list[Any]) -> list[dict[str, Any]]:
    """Check ``items`` against the rules of :func:`load` and return them."""
    seen: dict[str, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            raise BacklogError(f"an item must be a mapping: {item!r}")
        for field in ("id", "title", "milestone", "status"):
            if not isinstance(item.get(field), str) or not item[field]:
                raise BacklogError(f"{item.get('id', item)!r}: '{field}' is required")
        unknown = set(item) - FIELDS
        if unknown:
            raise BacklogError(f"{item['id']}: unknown field(s) {sorted(unknown)}")
        if item["status"] not in STATUSES:
            raise BacklogError(f"{item['id']}: unknown status {item['status']!r}")
        if item["id"] in seen:
            raise BacklogError(f"{item['id']}: listed twice")
        if not isinstance(item.get("depends_on", []), list):
            raise BacklogError(f"{item['id']}: 'depends_on' is a list")
        for field in ("issue", "pr"):
            if item.get(field) is not None and not isinstance(item[field], int):
                raise BacklogError(f"{item['id']}: '{field}' is a number")
        seen[item["id"]] = item
    for item in seen.values():
        for dep in item.get("depends_on", []):
            if dep not in seen:
                raise BacklogError(f"{item['id']}: depends on unknown item {dep!r}")
    state: dict[str, int] = {}

    def visit(name: str, trail: tuple[str, ...]) -> None:
        if state.get(name) == 2:
            return
        if state.get(name) == 1:
            raise BacklogError("dependency cycle: " + " -> ".join((*trail, name)))
        state[name] = 1
        for dep in seen[name].get("depends_on", []):
            visit(dep, (*trail, name))
        state[name] = 2

    for name in seen:
        visit(name, ())
    return list(seen.values())


def ready(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The ``todo`` items whose dependencies are all ``done``, in file order."""
    done = {i["id"] for i in items if i["status"] == "done"}
    return [
        i
        for i in items
        if i["status"] == "todo" and all(d in done for d in i.get("depends_on", []))
    ]


def stuck(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The ``todo`` items that cannot start however the work in progress goes (#780), in file
    order: one with a ``blocked`` dependency anywhere down its chain, or one that is not ready
    and whose chain reaches no ``open`` item and no ``todo`` item that is ready."""
    by_id = {i["id"]: i for i in items}
    can_start = {i["id"] for i in ready(items)}

    def chain(item: dict[str, Any]) -> list[dict[str, Any]]:
        """Every dependency of ``item``, followed transitively, each once."""
        found: dict[str, dict[str, Any]] = {}
        todo = list(item.get("depends_on", []))
        while todo:
            dep = todo.pop()
            if dep in found or dep not in by_id:
                continue
            found[dep] = by_id[dep]
            todo.extend(by_id[dep].get("depends_on", []))
        return list(found.values())

    out = []
    for item in items:
        if item["status"] != "todo":
            continue
        deps = chain(item)
        blocked = any(d["status"] == "blocked" for d in deps)
        moving = item["id"] in can_start or any(
            d["status"] == "open" or d["id"] in can_start for d in deps
        )
        if blocked or not moving:
            out.append(item)
    return out


def set_status(path: Path, item_id: str, status: str, issue: int | None, pr: int | None) -> None:
    """Change one item's status (and issue or PR number) in place, keeping the file's layout.

    Raises:
        BacklogError: unknown item or status, or the file does not hold the item on one block.
    """
    if status not in STATUSES:
        raise BacklogError(f"unknown status {status!r}")
    if item_id not in {i["id"] for i in load(path)}:
        raise BacklogError(f"unknown item {item_id!r}")
    lines = path.read_text(encoding="utf-8").splitlines()
    pattern = rf"\s*- id: {re.escape(item_id)}\s*"
    start = next((n for n, line in enumerate(lines) if re.fullmatch(pattern, line)), None)
    if start is None:
        raise BacklogError(f"{item_id}: its '- id: {item_id}' line was not found in the file")
    end = next(
        (n for n in range(start + 1, len(lines)) if lines[n].lstrip().startswith("- id:")),
        len(lines),
    )
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    block = lines[start:end]
    indent = re.match(r"\s*", block[1] if len(block) > 1 else "    ").group()  # type: ignore[union-attr]

    def put(key: str, value: object) -> None:
        for n, line in enumerate(block):
            if line.strip().startswith(f"{key}:"):
                block[n] = f"{indent}{key}: {value}"
                return
        block.append(f"{indent}{key}: {value}")

    put("status", status)
    if issue is not None:
        put("issue", issue)
    if pr is not None:
        put("pr", pr)
    path.write_text("\n".join([*lines[:start], *block, *lines[end:]]) + "\n", encoding="utf-8")
    load(path)


def main(argv: list[str]) -> int:
    """Run one command on ``docs/backlog.yaml`` of the repository this script lives in."""
    path = Path(__file__).resolve().parents[1] / "docs" / "backlog.yaml"
    try:
        if argv == ["check"]:
            print(f"{len(load(path))} items ok")
        elif argv == ["next"]:
            for item in ready(load(path)):
                print(f"{item['id']}\t{item['milestone']}\t{item['title']}")
        elif len(argv) >= 3 and argv[0] == "set":
            extra = argv[3:]
            opts = dict(zip(extra[::2], extra[1::2], strict=True))
            if set(opts) - {"--issue", "--pr"}:
                raise BacklogError("set takes --issue N and --pr N")
            issue = int(opts["--issue"]) if "--issue" in opts else None
            set_status(path, argv[1], argv[2], issue, int(opts["--pr"]) if "--pr" in opts else None)
        else:
            sys.stderr.write(__doc__ or "")
            return 2
    except (BacklogError, ValueError) as exc:
        sys.stderr.write(f"backlog: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
