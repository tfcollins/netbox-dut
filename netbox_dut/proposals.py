"""Proposal ops: validation and secret redaction.

Pure Python, no Django. A host agent posts "proposed changes" as a list of ops; a person
applies them in NetBox. ``validate_ops`` checks each op against an allowlist, and
``redact`` strips secret values before anything is stored. Report ingest and apply
both build on this module.
"""

from __future__ import annotations

import ipaddress
import re
from typing import Any

# Twin of labgrid-plugins adi_lg_plugins/agent/redact.py (SECRET_KEY, redact): keep in step.
SECRET_KEY = re.compile(r"(?i)(pass(word)?|token|secret|credential|api[_-]?key)")
REDACTED = "<redacted>"

BOARD_FIELDS = frozenset(
    {
        "setup",
        "exporter_host",
        "state",
        "extra_tags",
        "template_vars",
        "kuiper_release",
        "kuiper_bootbin",
        "kuiper_devicetree",
        "kuiper_kernel",
    }
)
LABGRID_FIELDS = frozenset(
    {
        "carrier",
        "daughter_board",
        "boot_strategy",
        "exporter_host",
        "runner_label",
        "labgrid_power",
        "labgrid_sdmux",
        "labgrid_serial_path",
    }
)
CF_MODELS = frozenset({"dcim.device", "dcim.consoleserverport"})


def redact(value: Any) -> Any:
    """Return a copy with the values of secret-looking keys replaced by ``"<redacted>"``.

    Recurses into dicts and lists; other values are returned as is. A secret-keyed value
    is redacted even when it is an ``{{ env["X"] }}`` placeholder.
    """
    if isinstance(value, dict):
        return {
            k: REDACTED if isinstance(k, str) and SECRET_KEY.search(k) else redact(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _validate_op(op: Any) -> list[str]:
    if not isinstance(op, dict):
        return ["op is not an object"]
    kind = op.get("op")
    if kind == "set_board":
        errs = []
        if not isinstance(op.get("board"), str) or not op["board"]:
            errs.append("set_board: 'board' must be a non-empty string")
        fields, before = op.get("fields"), op.get("before")
        if not isinstance(fields, dict) or not isinstance(before, dict):
            errs.append("set_board: 'fields' and 'before' must be objects")
            return errs
        bad = sorted(set(fields) - BOARD_FIELDS)
        if bad:
            errs.append(f"set_board: fields not allowed: {', '.join(map(str, bad))}")
        if set(fields) != set(before):
            errs.append("set_board: 'before' keys must match 'fields' keys")
        return errs
    if kind == "set_custom_field":
        errs = []
        if op.get("model") not in CF_MODELS:
            errs.append(f"set_custom_field: model not allowed: {op.get('model')!r}")
        if not _is_int(op.get("id")):
            errs.append("set_custom_field: 'id' must be an integer")
        if op.get("field") not in LABGRID_FIELDS:
            errs.append(f"set_custom_field: field not allowed: {op.get('field')!r}")
        for key in ("before", "after"):
            if key not in op:
                errs.append(f"set_custom_field: missing '{key}'")
        return errs
    if kind == "set_primary_ip":
        errs = []
        if not _is_int(op.get("id")):
            errs.append("set_primary_ip: 'id' must be an integer")
        if "before" not in op or not (op["before"] is None or isinstance(op["before"], str)):
            errs.append("set_primary_ip: 'before' must be a string or null")
        after = op.get("after")
        try:
            if not isinstance(after, str):
                raise TypeError
            ipaddress.ip_interface(after)
        except (ValueError, TypeError):
            errs.append(f"set_primary_ip: 'after' is not an IP address string: {after!r}")
        return errs
    return [f"unknown op: {kind!r}"]


def validate_ops(ops: list[dict]) -> list[str]:
    """Return error strings for ``ops``; an empty list means every op is valid."""
    if not isinstance(ops, list):
        return ["ops is not a list"]
    return [f"ops[{i}]: {e}" for i, op in enumerate(ops) for e in _validate_op(op)]
