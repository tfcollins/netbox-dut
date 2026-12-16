"""Apply or dismiss a ProposedChange. A person clicks Apply; every write goes through the ORM.

Each op carries ``before``. If the live value no longer matches, nothing is written and the
proposal becomes ``stale``. Writes call ``snapshot()`` first so NetBox's change log records
the user and the old values.
"""

from __future__ import annotations

import ipaddress
import uuid
from contextlib import nullcontext
from types import SimpleNamespace

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from dcim.models import Device, Interface
from extras.models import CustomField
from ipam.models import IPAddress
from netbox.context import current_request
from netbox.context_managers import event_tracking

from .choices import BoardStateChoices, ProposalStatusChoices
from .models import Board, Setup
from .proposals import REDACTED, validate_ops

_UNSET = (None, "", {}, [])


class StaleProposal(Exception):
    """The live value differs from the op's ``before``: someone changed it since the report."""


def _same(a, b) -> bool:
    if a in _UNSET and b in _UNSET:
        return True
    return a == b


def _has_redacted(value) -> bool:
    if isinstance(value, dict):
        return any(_has_redacted(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_redacted(v) for v in value)
    return value == REDACTED


def _tracking(user):
    """Change logging needs a current request; outside a view, make a minimal one."""
    if current_request.get() is not None:
        return nullcontext()
    return event_tracking(SimpleNamespace(user=user, id=uuid.uuid4(), META={}))


def _custom_field_target(op):
    model = apps.get_model(op["model"])
    obj = model.objects.filter(pk=op["id"]).first()
    if obj is None:
        raise ValueError(f"{op['model']} {op['id']} does not exist")
    ok = CustomField.objects.filter(name=op["field"], object_types__in=[_ct(model)]).exists()
    if not ok:
        raise ValueError(f"custom field {op['field']!r} is not defined for {op['model']}")
    return obj


def _ct(model):
    from django.contrib.contenttypes.models import ContentType

    return ContentType.objects.get_for_model(model)


def _board_current(board, name):
    if name == "setup":
        return board.setup.slug if board and board.setup else None
    if name == "exporter_host":
        return board.exporter_host.name if board and board.exporter_host else None
    if board is None:
        return None
    return getattr(board, name)


def _board_device(op):
    device = Device.objects.filter(name=op["board"]).first()
    if device is None:
        raise ValueError(f"no device named {op['board']!r}")
    return device


def _ip_family_attr(address: str) -> str:
    return "primary_ip4" if ipaddress.ip_interface(address).version == 4 else "primary_ip6"


def _primary_current(device, after) -> str | None:
    ip = getattr(device, _ip_family_attr(after))
    return str(ip.address) if ip else None


def _host(value):
    """The host address alone: a spec's target_ip has no prefix, NetBox's address always has one."""
    if value in _UNSET:
        return None
    try:
        return str(ipaddress.ip_interface(value).ip)
    except ValueError:
        return value


def _check_op(op) -> None:
    """Raise StaleProposal when the live value differs; ValueError when it cannot apply."""
    kind = op["op"]
    if kind == "set_board":
        device = _board_device(op)
        board = Board.objects.filter(device=device).first()
        for name, before in op["before"].items():
            if board is None and name == "state" and before == BoardStateChoices.UNMANAGED:
                continue  # no Board yet is the same as the default "unmanaged"
            if not _same(_board_current(board, name), before):
                raise StaleProposal(f"{op['board']}: {name} changed since the report")
    elif kind == "set_custom_field":
        obj = _custom_field_target(op)
        if not _same(obj.custom_field_data.get(op["field"]), op["before"]):
            raise StaleProposal(f"{op['model']} {op['id']}: {op['field']} changed since the report")
    elif kind == "set_primary_ip":
        device = Device.objects.filter(pk=op["id"]).first()
        if device is None:
            raise ValueError(f"device {op['id']} does not exist")
        if _host(_primary_current(device, op["after"])) != _host(op["before"]):
            raise StaleProposal(f"{device.name}: primary IP changed since the report")


def _do_set_board(op, user) -> None:
    device = _board_device(op)
    board = Board.objects.filter(device=device).first()
    if board is None:
        board = Board(device=device)
    else:
        board.snapshot()
    for name, value in op["fields"].items():
        if name == "setup":
            if value:
                setup = Setup.objects.filter(slug=value).first()
                if setup is None:
                    raise ValueError(f"no setup with slug {value!r}")
            else:
                setup = None
            board.setup = setup
        elif name == "exporter_host":
            host = None
            if value:
                host = Device.objects.filter(name=value).first()
                if host is None:
                    raise ValueError(f"no device named {value!r} for exporter_host")
            board.exporter_host = host
        else:
            setattr(board, name, value if value is not None else ({} if name.endswith(("tags", "vars")) else ""))
    board.full_clean()
    board.save()


def _do_set_custom_field(op, user) -> None:
    obj = _custom_field_target(op)
    CustomField.objects.get(name=op["field"]).validate(op["after"])  # ValidationError -> ValueError below
    obj.snapshot()
    obj.custom_field_data[op["field"]] = op["after"]
    obj.save()


def _holding_interface(device, address):
    """eth0 if present, else the first non-virtual interface by name; none means we cannot proceed."""
    ifaces = Interface.objects.filter(device=device)
    iface = ifaces.filter(name="eth0").first() or ifaces.exclude(type="virtual").order_by("name").first()
    if iface is None:
        raise ValueError(f"{device.name} has no interface to hold {address}; add one in NetBox, then apply again")
    return iface


def _do_set_primary_ip(op, user) -> None:
    device = Device.objects.get(pk=op["id"])
    address = str(ipaddress.ip_interface(op["after"]))
    # Match on the host address: NetBox may hold it with another prefix length; keep that one.
    found = list(IPAddress.objects.filter(address__net_host=_host(address)))
    ip = next((c for c in found if getattr(c.assigned_object, "device_id", None) == device.pk), None)
    ip = ip or (found[0] if found else None)
    if ip is None:
        ip = IPAddress(address=address, assigned_object=_holding_interface(device, address))
        ip.full_clean()
        ip.save()
    else:
        owner = ip.assigned_object
        if owner is None:
            ip.snapshot()
            ip.assigned_object = _holding_interface(device, address)
            ip.full_clean()
            ip.save()
        elif getattr(owner, "device_id", None) != device.pk:
            raise ValueError(f"{ip.address} is already assigned to {owner}; it cannot be {device.name}'s primary IP")
    device.snapshot()
    setattr(device, _ip_family_attr(op["after"]), ip)
    device.full_clean()
    device.save()


_APPLY = {"set_board": _do_set_board, "set_custom_field": _do_set_custom_field, "set_primary_ip": _do_set_primary_ip}


def _locked(proposal):
    """The proposal's row, locked for this transaction: a second click waits, then sees the first's result."""
    return type(proposal).objects.select_for_update().get(pk=proposal.pk)


def apply_proposal(proposal, user) -> None:
    """Apply every op in one transaction, or write nothing (``ValueError`` / ``StaleProposal``)."""
    with _tracking(user):
        try:
            with transaction.atomic():
                row = _locked(proposal)
                if row.status != ProposalStatusChoices.OPEN or not row.applicable:
                    raise ValueError("only an open, applicable proposal can be applied")
                errors = validate_ops(row.ops)
                if errors:
                    raise ValueError("invalid ops: " + "; ".join(errors))
                if _has_redacted(row.ops):
                    raise ValueError("proposal contains redacted values; set them by hand in NetBox")
                for op in row.ops:
                    _check_op(op)
                for op in row.ops:
                    _APPLY[op["op"]](op, user)
                row.snapshot()
                row.status = ProposalStatusChoices.APPLIED
                row.resolved_by = user
                row.resolved_at = timezone.now()
                row.save()
        except StaleProposal:
            with transaction.atomic():
                row = _locked(proposal)
                if row.status == ProposalStatusChoices.OPEN:
                    row.snapshot()
                    row.status = ProposalStatusChoices.STALE
                    row.save(update_fields=["status", "last_updated"])
            raise
        except ValidationError as exc:
            raise ValueError("NetBox rejected the change: " + "; ".join(exc.messages)) from exc
        finally:
            proposal.refresh_from_db()


def dismiss_proposal(proposal, user) -> None:
    with _tracking(user), transaction.atomic():
        row = _locked(proposal)
        if row.status != ProposalStatusChoices.OPEN:
            raise ValueError("only an open proposal can be dismissed")
        row.snapshot()
        row.status = ProposalStatusChoices.DISMISSED
        row.resolved_by = user
        row.resolved_at = timezone.now()
        row.save()
    proposal.refresh_from_db()
