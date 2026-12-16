"""Finish checklist for the Add board wizard (pure: no Django/NetBox imports).

After Create, the Finish page lists what is left to do on the support PC and
ticks items off from the agent's check results.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FinishItem:
    key: str
    title: str
    done: bool
    detail: str
    command: str = ""
    problems: tuple[str, ...] = ()  # what keeps the item open, one line each


# As in the tutorial: the agent's NetBox URL, token and coordinator come from its environment file.
AGENT_ENV = "the agent's environment loaded (set -a; . /etc/labgrid/agent.env; set +a)"
CHECKS_RULE = (
    "Every item of checks 1 and 2 must pass; only power (not checked in phase 1) and, for a board with no chip, "
    "the catalog may stay unknown."
)


def _items(level: dict | None, *kinds: str) -> list[dict]:
    if not level:
        return []
    return [i for i in level.get("items") or [] if i.get("kind") in kinds]


def _problems(items: list[dict]) -> list[str]:
    return [i["message"] for i in items if i.get("status") != "pass" and i.get("message")]


def _with_problems(detail: str, items: list[dict]) -> str:
    msgs = _problems(items)
    return " ".join([detail, *msgs]) if msgs else detail


def accepted_unknown_kinds(has_chip: bool) -> tuple[str, ...]:
    """Kinds whose ``unknown`` result does not block Mark active (phase 1 does not check power; no chip, no catalog)."""
    return ("power",) if has_chip else ("power", "catalog")


def _blocks(i: dict, accepted: tuple[str, ...]) -> bool:
    """A drift, failure, or an unknown the rules do not accept."""
    status = i.get("status")
    return status != "pass" and not (status == "unknown" and i.get("kind") in accepted)


def _level_passes(level: dict | None, has_chip: bool) -> bool:
    items = (level or {}).get("items") or []
    accepted = accepted_unknown_kinds(has_chip)
    return bool(items) and not any(_blocks(i, accepted) for i in items)


def blocking_items(level1: dict | None, level2: dict | None, *, has_chip: bool) -> list[str]:
    """Why Mark active is locked: "<kind> <item>: <message>" per blocking item, or a check that has not run."""
    accepted = accepted_unknown_kinds(has_chip)
    out = []
    for n, level in ((1, level1), (2, level2)):
        items = (level or {}).get("items") or []
        if not items:
            out.append(f"Check {n} has not run yet.")
            continue
        for i in items:
            if _blocks(i, accepted):
                kind, name = i.get("kind") or "", i.get("item") or ""
                line = kind if name in ("", kind) else f"{kind} {name}".strip()  # not "config config"
                out.append(f"{line}: {i['message']}" if i.get("message") else f"{line}: {i.get('status')}")
    return out


def can_mark_active(level1: dict | None, level2: dict | None, *, has_chip: bool) -> bool:
    return _level_passes(level1, has_chip) and _level_passes(level2, has_chip)


def accepted_unknown_notes(level1: dict | None, level2: dict | None, *, has_chip: bool) -> list[str]:
    """One plain line per accepted-unknown kind actually present, when Mark active is unlocked."""
    if not can_mark_active(level1, level2, has_chip=has_chip):
        return []
    items = (level1 or {}).get("items", []) + (level2 or {}).get("items", [])
    unknown = {i.get("kind") for i in items if i.get("status") == "unknown"}
    notes = []
    if "power" in unknown:
        notes.append("Power is not checked yet (agent phase 1).")
    if "catalog" in unknown and not has_chip:
        notes.append("No chip, so the catalog check is skipped.")
    return notes


def _managed_items(pc: str, status: str, message: str) -> list[FinishItem]:
    """Config and place for a managed board: the agent does both, so no commands; ticked once it is in sync."""
    done = status == "in_sync"
    extra = f" ({message})" if message and status in ("pending", "failed") else ""
    return [
        FinishItem("config", "Exporter config", done, f"The agent writes it from NetBox on {pc}{extra}."),
        FinishItem("place", "Coordinator place", done, f"The agent creates it on the coordinator{extra}."),
    ]


def finish_items(
    *, board: str, pc: str, pc_has_scan: bool, level1: dict | None, level2: dict | None, has_chip: bool = True,
    managed: bool = False, apply_status: str = "not_managed", apply_message: str = "",
) -> list[FinishItem]:
    config = _items(level1, "config")
    place = _items(level1, "place")
    tags = _items(level1, "tags")
    agent = FinishItem(
        "agent",
        f"Install the agent on {pc}",
        pc_has_scan,
        f"Follow the agent install steps in the docs; this ticks when {pc} sends its first scan.",
    )
    checks_item = FinishItem(
        "checks",
        "Checks pass",
        can_mark_active(level1, level2, has_chip=has_chip),
        CHECKS_RULE,
        problems=tuple(blocking_items(level1, level2, has_chip=has_chip)),
    )
    if managed:
        return [agent, *_managed_items(pc, apply_status, apply_message), checks_item]
    return [
        agent,
        FinishItem(
            "config",
            "Write the exporter config",
            bool(config) and all(i.get("status") == "pass" for i in config),
            _with_problems(f"Run this on {pc} with {AGENT_ENV} and save the output as the board's exporter config:",
                           config),
            f"adi-lg agent render {board}",
        ),
        FinishItem(
            "place",
            "Create the coordinator place",
            any(i.get("status") == "pass" for i in place) and all(i.get("status") == "pass" for i in tags),
            _with_problems(f"Run this on {pc} with {AGENT_ENV}, then run the commands it prints:", place + tags),
            f"adi-lg agent render {board} --place-commands",
        ),
        checks_item,
    ]
