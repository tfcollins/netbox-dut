"""Ingest of an agent report: host scan, check results, proposed changes. See agent_report_v1.json / v2.json."""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from dcim.models import Device

from .choices import ApplyStatusChoices, CheckStatusChoices, ProposalStatusChoices
from .models import Board, CheckResult, HostScan, ProposedChange
from .proposals import REDACTED, redact, validate_ops

REPORT_VERSIONS = (1, 2)
REDACTED_NOTE = " (contains redacted values; fix by hand)"
SUMMARY_MAX = ProposedChange._meta.get_field("summary").max_length
BOARD_MAX = ProposedChange._meta.get_field("board_name").max_length
FINGERPRINT_MAX = ProposedChange._meta.get_field("fingerprint").max_length
KIND_MAX = ProposedChange._meta.get_field("kind").max_length
CHECK_STATUSES = {c[0] for c in CheckStatusChoices.CHOICES}
APPLY_STATUSES = {c[0] for c in ApplyStatusChoices.CHOICES}
APPLY_MESSAGE_MAX = Board._meta.get_field("apply_message").max_length
APPLIED_HASH_MAX = Board._meta.get_field("applied_hash").max_length


class ReportError(ValueError):
    """The report as a whole is unusable (wrong version, no host)."""


def _text(value, limit) -> str:
    return value[:limit] if isinstance(value, str) else ""


def _contains_redacted(value) -> bool:
    if isinstance(value, dict):
        return any(_contains_redacted(v) for v in value.values())
    if isinstance(value, list):
        return any(_contains_redacted(v) for v in value)
    return value == REDACTED


def _items(items) -> list[dict]:
    """Check items the UI can rely on: dicts with string kind/item/status/message; others dropped."""
    out = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        if not all(isinstance(item.get(k), str) for k in ("kind", "item", "status")):
            continue
        message = item.get("message")
        message = "" if message is None else message
        if not isinstance(message, str):
            continue
        out.append({"kind": item["kind"], "item": item["item"], "status": item["status"], "message": message})
    return out


def _valid_check(check) -> bool:
    if not isinstance(check, dict):
        return False
    board, level, status = check.get("board"), check.get("level"), check.get("status")
    return (isinstance(level, int) and not isinstance(level, bool) and 1 <= level <= 3
            and status in CHECK_STATUSES and isinstance(board, str))


def _ingest_checks(checks, devices, errors, now) -> tuple[int, int]:
    stored = skipped = 0
    for i, check in enumerate(checks):
        if not isinstance(check, dict):
            errors.append(f"checks[{i}]: not an object")
            continue
        if not _valid_check(check):
            errors.append(f"checks[{i}]: invalid board/level/status")
            continue
        board, level, status = check["board"], check["level"], check["status"]
        device = devices(board)
        if device is None:
            skipped += 1
            continue
        CheckResult.objects.update_or_create(
            device=device, level=level,
            defaults={"status": status, "items": redact(_items(check.get("items"))), "checked_at": now},
        )
        stored += 1
    return stored, skipped


# Which statuses an entry may set, by the board's managed flag. A managed board never becomes
# not_managed from a report (that entry comes from a run that read the spec before Manage); an
# unmanaged board shows its revert (pending, failed, then not_managed) but never in_sync (a run that
# read the spec before Stop managing). Either stale entry is corrected by the agent's next run.
_ACCEPTED = {
    True: {ApplyStatusChoices.IN_SYNC, ApplyStatusChoices.PENDING, ApplyStatusChoices.FAILED},
    False: {ApplyStatusChoices.PENDING, ApplyStatusChoices.FAILED, ApplyStatusChoices.NOT_MANAGED},
}


def _ingest_applies(applies, host_device, devices, errors, now) -> tuple[int, int]:
    """Store apply results for boards exported by the reporting host; others count as skipped.

    Managed boards get in_sync/pending/failed; unmanaged ones the progress of Stop managing
    (pending/failed until the agent reports not_managed, which also clears the applied hash: the agent
    has forgotten the board, so a later Stop managing has nothing to wait for).
    """
    stored = skipped = 0
    for i, entry in enumerate(applies):
        if not isinstance(entry, dict):
            errors.append(f"applies[{i}]: not an object")
            continue
        name, status = entry.get("board"), entry.get("status")
        if not (isinstance(name, str) and name and status in APPLY_STATUSES):
            errors.append(f"applies[{i}]: invalid board/status")
            continue
        device = devices(name)
        board = Board.objects.filter(device=device).first() if device else None
        if board is None or host_device is None or board.exporter_host_id != host_device.pk:
            skipped += 1
            continue
        if status not in _ACCEPTED[bool(board.managed)]:
            if status == ApplyStatusChoices.NOT_MANAGED and board.applied_hash:
                # Late (Manage was pressed again meanwhile), but true: the agent reverted and forgot the board.
                # Keep the status; drop the hash so a quick Stop managing does not wait for a revert.
                board.snapshot()
                board.applied_hash = ""
                board.save()
            skipped += 1
            continue
        message = _text(entry.get("message"), APPLY_MESSAGE_MAX)
        values = {"apply_status": status, "apply_message": message}
        applied_hash = _text(entry.get("applied_hash"), APPLIED_HASH_MAX)
        if status == ApplyStatusChoices.NOT_MANAGED:
            values["applied_hash"] = ""
        elif status == ApplyStatusChoices.IN_SYNC and applied_hash:
            values["applied_hash"] = applied_hash
            if board.applied_hash != applied_hash or board.apply_status != status:
                values["applied_at"] = now
        # Save only on a real change: every save writes a change-log row, and agents report every 5 minutes.
        changed = {k: v for k, v in values.items() if getattr(board, k) != v}
        if changed:
            board.snapshot()
            for k, v in changed.items():
                setattr(board, k, v)
            board.save()
        stored += 1
    return stored, skipped


def _ingest_proposal(prop, i, host, devices, errors, counts) -> tuple[str, str] | None:
    """Upsert one proposal; returns (board, fingerprint) when it is part of this report."""
    if not isinstance(prop, dict):
        errors.append(f"proposals[{i}]: not an object")
        return None
    board, fingerprint = prop.get("board"), prop.get("fingerprint")
    if not (isinstance(board, str) and board and isinstance(fingerprint, str) and fingerprint):
        errors.append(f"proposals[{i}]: 'board' and 'fingerprint' must be non-empty strings")
        return None
    if len(board) > BOARD_MAX or len(fingerprint) > FINGERPRINT_MAX:
        errors.append(
            f"proposals[{i}]: 'board' longer than {BOARD_MAX} or 'fingerprint' longer than {FINGERPRINT_MAX} characters"
        )
        return None
    ops = prop.get("ops", [])
    problems = validate_ops(ops)
    if problems:
        errors.append(f"proposals[{i}] ({board}/{fingerprint}): {'; '.join(problems)}")
        return None
    found, netbox, ops = redact(prop.get("found") or {}), redact(prop.get("netbox") or {}), redact(ops)
    applicable = bool(prop.get("applicable"))
    summary = _text(prop.get("summary"), SUMMARY_MAX)
    if _contains_redacted(ops):
        applicable = False
        summary = summary[: SUMMARY_MAX - len(REDACTED_NOTE)] + REDACTED_NOTE
    device = devices(board)
    values = {
        "device_id": device.pk if device else None, "host": host, "summary": summary, "found": found,
        "netbox": netbox, "ops": ops, "applicable": applicable, "kind": _text(prop.get("kind"), KIND_MAX),
        "status": ProposalStatusChoices.OPEN,
    }
    row, created = ProposedChange.objects.get_or_create(board_name=board, fingerprint=fingerprint, defaults=values)
    if created:
        counts["created"] += 1
    elif row.status in (ProposalStatusChoices.OPEN, ProposalStatusChoices.OBSOLETE):
        # An obsolete row whose problem reappears is the same proposal again: reopen it.
        # Save only on a real change: every save writes a change-log row, and agents report every 5 minutes.
        changed = {k: v for k, v in values.items() if getattr(row, k) != v}
        if changed:
            row.snapshot()
            for k, v in changed.items():
                setattr(row, k, v)
            row.save()
            counts["updated"] += 1
    return board, fingerprint  # dismissed/applied/stale rows are left alone


@transaction.atomic
def ingest_report(payload: dict) -> dict:
    if not isinstance(payload, dict) or payload.get("report_version") not in REPORT_VERSIONS:
        raise ReportError(f"unsupported report_version (expected one of {', '.join(map(str, REPORT_VERSIONS))})")
    host = payload.get("host")
    if not isinstance(host, str) or not host.strip():
        raise ReportError("'host' must be a non-empty string")
    host = host.strip()[:200]
    # The NetBox device the agent selected its boards by (AGENT_HOST_DEVICE), when the report says;
    # else the host name. The scan and the apply results are tied to it.
    host_device = payload.get("host_device")
    host_device = host_device.strip()[:200] if isinstance(host_device, str) and host_device.strip() else host
    now = timezone.now()

    cache: dict[str, Device | None] = {}

    def devices(name):
        if name not in cache:
            cache[name] = Device.objects.filter(name=name).first()
        return cache[name]

    hardware, configs = payload.get("hardware"), payload.get("configs")
    HostScan.objects.update_or_create(
        host=host,
        defaults={
            "device": devices(host_device),
            "agent_version": _text(payload.get("agent_version"), 50),
            "scanned_at": now,
            "hardware": redact(hardware if isinstance(hardware, dict) else {}),
            "configs": redact(configs if isinstance(configs, list) else []),
        },
    )

    errors: list[str] = []
    checks = payload.get("checks") or []
    proposals = payload.get("proposals") or []
    checks_n, skipped = _ingest_checks(checks if isinstance(checks, list) else [], devices, errors, now)

    applies = payload.get("applies") or []
    applies_n, applies_skipped = _ingest_applies(
        applies if isinstance(applies, list) else [], devices(host_device), devices, errors, now
    )
    skipped += applies_skipped

    counts = {"created": 0, "updated": 0, "obsoleted": 0}
    reported: dict[str, set[str]] = {}
    statuses: dict[str, set[str]] = {}  # board -> statuses of its valid checks in this report
    for c in checks if isinstance(checks, list) else []:
        if isinstance(c, dict) and isinstance(c.get("board"), str):
            reported.setdefault(c["board"], set())
            if _valid_check(c):
                statuses.setdefault(c["board"], set()).add(c["status"])
    for i, prop in enumerate(proposals if isinstance(proposals, list) else []):
        key = _ingest_proposal(prop, i, host, devices, errors, counts)
        if key:
            reported.setdefault(key[0], set()).add(key[1])
        elif isinstance(prop, dict) and isinstance(prop.get("board"), str):
            # A rejected proposal must not obsolete the row it would have updated.
            reported.setdefault(prop["board"], set())
            if isinstance(prop.get("fingerprint"), str):
                reported[prop["board"]].add(prop["fingerprint"])

    for board, fingerprints in reported.items():
        if statuses.get(board) == {CheckStatusChoices.UNKNOWN}:
            continue  # the agent could not look at this board this time: absence proves nothing
        counts["obsoleted"] += ProposedChange.objects.filter(
            host=host, board_name=board, status=ProposalStatusChoices.OPEN
        ).exclude(fingerprint__in=fingerprints).update(status=ProposalStatusChoices.OBSOLETE)

    return {"checks": checks_n, "applies": applies_n, "skipped": skipped, "proposals": counts, "errors": errors}
