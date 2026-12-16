"""The add-board wizard's draft, kept in the user's login session until Create.

Only JSON-safe values (str, int, bool, list, dict, None) are stored.
"""

from __future__ import annotations

import copy

KEY = "netbox_dut.add_board"
VERSION = 1
STEPS = ("board", "pc", "setup", "wiring", "review")
INPUT_STEPS = STEPS[:-1]  # steps that store answers; review only shows them


def empty() -> dict:
    return {"v": VERSION, "done": [], "stale": [], "acks": []}


def load(request) -> dict:
    """The current draft (a copy), or an empty one if none or an older version is stored."""
    draft = request.session.get(KEY)
    if not isinstance(draft, dict) or draft.get("v") != VERSION:
        return empty()
    return copy.deepcopy(draft)


def save(request, draft: dict) -> None:
    request.session[KEY] = draft
    request.session.modified = True


def clear(request) -> None:
    request.session.pop(KEY, None)
    request.session.modified = True


def invalidate_after(draft: dict, step: str) -> None:
    """Mark every completed step after ``step`` as "check again"."""
    for later in STEPS[STEPS.index(step) + 1 :]:
        if later in draft["done"] and later not in draft["stale"]:
            draft["stale"].append(later)


def store_step(draft: dict, step: str, section: dict, acks: list[str], step_ack_keys: set[str]) -> None:
    """Save one step's answers; later steps go stale if the answers changed."""
    changed = step in draft["done"] and draft.get(step) != section
    draft[step] = section
    if step not in draft["done"]:
        draft["done"].append(step)
    if step in draft["stale"]:
        draft["stale"].remove(step)
    draft["acks"] = [a for a in draft["acks"] if a not in step_ack_keys] + [a for a in acks if a in step_ack_keys]
    if changed:
        invalidate_after(draft, step)


def next_step(draft: dict) -> str:
    """The first step that is not done or must be checked again; ``review`` when all are fine."""
    for step in INPUT_STEPS:
        if step not in draft["done"] or step in draft["stale"]:
            return step
    return "review"


def reachable(draft: dict, step: str) -> bool:
    """A step can be opened once every step before it is done."""
    return all(s in draft["done"] for s in STEPS[: STEPS.index(step)])
