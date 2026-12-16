"""The gate for Manage (pure: no Django/NetBox imports).

A person may switch a board to "managed" (the agent deploys its exporter config) only when NetBox and the lab
already agree, so the first apply changes nothing unexpected.
"""

from __future__ import annotations

NOT_CHECKED = "The agent has not checked this board yet."


def _line(i: dict) -> str:
    kind, name = i.get("kind") or "", i.get("item") or ""
    line = kind if name in ("", kind) else f"{kind} {name}".strip()
    return f"{line}: {i['message']}" if i.get("message") else f"{line}: {i.get('status')}"


def _items(level: dict | None) -> list[dict]:
    return list((level or {}).get("items") or [])


def _new_board_item(i: dict) -> bool:
    """Items a board that is not in the lab yet shows (matched by kind, item and status, never by full message)."""
    kind, status = i.get("kind"), i.get("status")
    if kind == "config" and i.get("item") == "config":
        return status == "unknown"
    if kind == "place":
        return status == "drift" and "does not exist" in (i.get("message") or "")
    if kind == "tags":
        return status == "unknown"
    return False


def manage_blockers(level1: dict | None, level2: dict | None) -> list[str]:
    """Why Manage is refused, one line per blocking item; an empty list means the board may be managed."""
    items1 = _items(level1)
    if not items1:
        return [NOT_CHECKED]
    bad = [i for i in items1 if i.get("status") != "pass"]
    if bad:
        # New board: no deployed config (config unknown) and no place, so nothing in the lab to disagree with.
        if (all(_new_board_item(i) for i in bad)
                and any(i.get("kind") == "config" and i.get("status") == "unknown" for i in bad)
                and any(i.get("kind") == "place" for i in bad)):
            return []
        return [_line(i) for i in bad if not _new_board_item(i)] or [_line(i) for i in bad]
    coord = [i for i in _items(level2) if i.get("kind") == "coordinator"]
    if coord and all(i.get("status") == "pass" for i in coord):
        return []
    if coord:
        return [_line(i) for i in coord if i.get("status") != "pass"]
    return ["coordinator: the exporter has not been seen serving this board yet."]
