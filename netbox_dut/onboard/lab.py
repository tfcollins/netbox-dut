"""Read-only lab queries for the add-board wizard (NetBox ORM and the coordinator).

The forms call these and pass the results to the pure rules in ``rules.py``.
"""

from __future__ import annotations

import ipaddress
import urllib.error
import urllib.request
from datetime import datetime
from typing import NamedTuple
from urllib.parse import quote

from django.db.models import Count, Q
from django.utils import timezone

from dcim.models import (
    CableTermination,
    ConsolePortTemplate,
    ConsoleServerPort,
    Device,
    DeviceRole,
    Interface,
    InterfaceTemplate,
    PowerOutlet,
    PowerOutletTemplate,
    PowerPortTemplate,
)
from ipam.models import IPAddress, Prefix
from netbox.plugins import get_plugin_config

from netbox_dut.choices import ProposalStatusChoices
from netbox_dut.collect import SERIAL_PATH_FIELD
from netbox_dut.graph import CONSOLE_ROLE, JTAG_PREFIXES, POWER_ROLE, SDMUX_ROLE, _natural, _starts
from netbox_dut.models import HostScan, ProposedChange
from netbox_dut.onboard.rules import PortInfo

PATH_PERMS = [
    "dcim.add_device",
    "dcim.change_device",
    "dcim.add_consoleport",
    "dcim.add_consoleserverport",
    "dcim.add_powerport",
    "dcim.add_interface",
    "dcim.add_cable",
    "ipam.add_ipaddress",
    "netbox_dut.add_board",
]
COORDINATOR_TIMEOUT = 3


def device_name_taken(name: str) -> bool:
    return Device.objects.filter(name__iexact=name).exists()


def place_exists(name: str) -> bool | None:
    """True/False if the coordinator answers 200/404, None if unknown or unconfigured."""
    base = (get_plugin_config("netbox_dut", "coordinator_url") or "").rstrip("/")
    if not base:
        return None
    try:
        with urllib.request.urlopen(f"{base}/api/places/{quote(name, safe='')}", timeout=COORDINATOR_TIMEOUT) as r:
            return True if r.status == 200 else None
    except urllib.error.HTTPError as e:
        return False if e.code == 404 else None
    except Exception:
        return None


def adoption_url(name: str) -> str | None:
    p = ProposedChange.objects.filter(
        board_name=name, kind="adopt", status=ProposalStatusChoices.OPEN
    ).first()
    return p.get_absolute_url() if p else None


def _scan_for(device) -> HostScan | None:
    return (
        HostScan.objects.filter(device=device).first()
        or HostScan.objects.filter(host=device.name).first()
    )


def pc_choices() -> list[tuple[int, str, datetime | None]]:
    scans = list(HostScan.objects.all())
    by_device = {s.device_id: s for s in scans if s.device_id}
    by_host = {s.host: s for s in scans}
    devices = Device.objects.filter(role__slug=CONSOLE_ROLE)
    ids = {d.pk for d in devices} | set(by_device)
    ids |= set(Device.objects.filter(name__in=list(by_host)).values_list("pk", flat=True))
    now = timezone.now()
    out = []
    for d in Device.objects.filter(pk__in=ids).order_by("name"):
        scan = by_device.get(d.pk) or by_host.get(d.name)
        label = d.name or f"device {d.pk}"
        if scan:
            mins = max(0, int((now - scan.scanned_at).total_seconds() // 60))
            out.append((d.pk, f"{label} (agent seen {mins} min ago)", scan.scanned_at))
        else:
            out.append((d.pk, f"{label} (no agent report yet)", None))
    return out


def pc_scan(device_id: int) -> tuple[dict | None, datetime | None]:
    device = Device.objects.filter(pk=device_id).first()
    scan = _scan_for(device) if device else None
    if scan is None:
        return None, None
    return scan.hardware, scan.scanned_at


def type_ports(device_type_id: int) -> list[PortInfo]:
    out = []
    for model, component in (
        (PowerPortTemplate, "powerport"),
        (ConsolePortTemplate, "consoleport"),
        (InterfaceTemplate, "interface"),
    ):
        out += [PortInfo(t.name, component) for t in model.objects.filter(device_type_id=device_type_id)]
    return out


class FreeOutlet(NamedTuple):
    pk: int
    device: str
    name: str
    ptype: str  # the device's labgrid_power type, "" when it has none
    outlets: int  # how many outlets the device has, cabled ones too (what agent render is told)
    cabled: tuple[str, ...] = ()  # what the device's cabled outlets feed: device names, or "another device"
    settings: dict | None = None  # the device's labgrid_power value

    @property
    def label(self) -> str:
        return f"{self.device} / {self.name}"


ANOTHER_DEVICE = "another device"  # a cabled outlet's far end the user cannot view (or not a device)


def _fed_devices(outlets, user) -> dict[int, str]:
    """Cabled outlet pk -> the device on the cable's other end, in two queries (not one per outlet).

    Only devices ``user`` may view are named (all when ``user`` is None); others are ANOTHER_DEVICE.
    """
    ends = {o.cable_id: (o.pk, o.cable_end) for o in outlets}
    far = {}
    for t in CableTermination.objects.filter(cable_id__in=list(ends)).values("cable_id", "cable_end", "_device_id"):
        pk, end = ends[t["cable_id"]]
        if t["cable_end"] != end and t["_device_id"] and pk not in far:
            far[pk] = t["_device_id"]
    devices = Device.objects.all() if user is None else Device.objects.restrict(user, "view")
    names = dict(devices.filter(pk__in=set(far.values())).values_list("pk", "name"))
    return {o.pk: names.get(far.get(o.pk)) or ANOTHER_DEVICE for o in outlets}


def free_outlets(user=None) -> list[FreeOutlet]:
    """Uncabled outlets on labgrid-power devices, with what the wizard checks them against."""
    qs = PowerOutlet.objects.filter(cable__isnull=True, device__role__slug=POWER_ROLE).select_related("device")
    outlets = list(qs.order_by("device__name", "name"))
    counts = dict(
        PowerOutlet.objects.filter(device_id__in={o.device_id for o in outlets})
        .values("device_id")
        .annotate(n=Count("pk"))
        .values_list("device_id", "n")
    )
    used = list(PowerOutlet.objects.filter(device_id__in=set(counts), cable__isnull=False).order_by("name"))
    fed = _fed_devices(used, user)
    cabled: dict[int, list[str]] = {}
    for c in used:
        cabled.setdefault(c.device_id, []).append(fed[c.pk])
    out = []
    for o in outlets:
        power = (o.device.custom_field_data or {}).get("labgrid_power") or {}
        power = power if isinstance(power, dict) else {}
        ptype = power.get("type", "")
        out.append(FreeOutlet(o.pk, o.device.name, o.name, ptype if isinstance(ptype, str) else "",
                              counts[o.device_id], tuple(cabled.get(o.device_id, ())), power))
    return out


def outlet_templates(device_type_id: int) -> list[str]:
    """Names of the power outlets a device type comes with (NetBox adds them to each new device)."""
    names = PowerOutletTemplate.objects.filter(device_type_id=device_type_id).values_list("name", flat=True)
    return sorted(names, key=_natural)


def _far_device_name(port) -> str:
    for peer in port.link_peers:
        device = getattr(peer, "device", None)
        if device is not None:
            return device.name
    return ""


def netbox_serial_paths() -> dict[str, str]:
    out = {}
    for p in ConsoleServerPort.objects.select_related("device"):
        path = (p.custom_field_data or {}).get(SERIAL_PATH_FIELD)
        if path:
            out[path] = out.get(path) or _far_device_name(p)
    return out


def netbox_jtag_serials() -> dict[str, str]:
    """JTAG cable USB serial -> board name.

    The serial is in the console server port's labgrid_serial_path (what the exporter config
    matches on; a UART's is a device path, never a serial) or, on ports recorded by hand or by
    wizards before 0.3.2, its description. Any device's ports count, not only console-server-role
    PCs: the wizard offers any device with an agent scan as the support PC, so a cable recorded
    on one of those is in use too.
    """
    out = {}
    for p in ConsoleServerPort.objects.all():
        field = str((p.custom_field_data or {}).get(SERIAL_PATH_FIELD) or "").strip()
        serials = {s for s in (field, (p.description or "").strip()) if s and not s.startswith("/")}
        if not serials:
            continue
        board = ""
        for peer in p.link_peers:
            device = getattr(peer, "device", None)
            if device is not None and _starts(getattr(peer, "name", "") or "", JTAG_PREFIXES):
                board = device.name
                break
        for serial in serials:
            out[serial] = out.get(serial) or board
    return out


def uncabled_pc_port(pc_id: int, path: str) -> int | None:
    for p in ConsoleServerPort.objects.filter(device_id=pc_id, cable__isnull=True):
        if (p.custom_field_data or {}).get(SERIAL_PATH_FIELD) == path:
            return p.pk
    return None


def netbox_muxes() -> dict[str, tuple[int, int | None, str]]:
    out = {}
    for mux in Device.objects.filter(role__slug=SDMUX_ROLE).exclude(serial=""):
        dut = Interface.objects.filter(device=mux, name__iexact="DUT").first()
        board = _far_device_name(dut) if dut else ""
        out[mux.serial] = (mux.pk, dut.pk if dut else None, board)
    return out


def ip_status(address: str) -> dict:
    """What NetBox knows about an address: who holds it, and which prefixes contain it."""
    status = {"assigned_to": None, "existing_id": None, "in_prefix": False, "prefixes": []}
    try:
        host = ipaddress.ip_interface(address).ip
    except ValueError:
        return status
    matches = list(IPAddress.objects.filter(address__net_host=str(host)).order_by("pk"))
    assigned = next((m for m in matches if m.assigned_object is not None), None)
    if assigned:
        status["existing_id"] = assigned.pk
        obj = assigned.assigned_object
        owner = getattr(obj, "device", None) or getattr(obj, "virtual_machine", None)
        status["assigned_to"] = f"{owner} / {obj}" if owner else str(obj)
    elif matches:
        status["existing_id"] = matches[0].pk
    prefixes = Prefix.objects.filter(prefix__net_contains_or_equals=str(host)).order_by("prefix")
    status["prefixes"] = [(p.pk, str(p.prefix)) for p in prefixes]
    status["in_prefix"] = bool(status["prefixes"])
    return status


def prefix_choices(site_id: int | None) -> list[tuple[int, str]]:
    """All prefixes, or (with a site) those scoped to that site plus unscoped ones."""
    qs = Prefix.objects.all()
    if site_id is not None:
        qs = qs.filter(Q(_site_id=site_id) | Q(scope_type__isnull=True))
    return [
        (p.pk, f"{p.prefix} ({p.description})" if p.description else str(p.prefix))
        for p in qs.order_by("prefix")
    ]


def next_free(prefix_id: int) -> str | None:
    prefix = Prefix.objects.filter(pk=prefix_id).first()
    return prefix.get_first_available_ip() if prefix else None


def role_exists(slug: str) -> bool:
    return DeviceRole.objects.filter(slug=slug).exists()


def custom_field_values(name: str) -> list[str]:
    values = set()
    for data in Device.objects.values_list("custom_field_data", flat=True):
        v = (data or {}).get(name)
        if isinstance(v, str) and v.strip():
            values.add(v)
    return sorted(values)


def missing_permissions(user, *, new_pc: bool, new_plug: bool, new_mux: bool, reuse_ip: bool = False) -> list[str]:
    """Permissions the user lacks for what the wizard will create, in a stable order.

    A new PC or mux is a Device plus ports, already covered by the always-needed set.
    Reusing an IP address that is already in NetBox (unassigned) changes it, so that needs
    ``ipam.change_ipaddress`` on top.
    """
    needed = list(PATH_PERMS)
    if new_plug:
        needed.append("dcim.add_poweroutlet")
    if reuse_ip:
        needed.append("ipam.change_ipaddress")
    return [p for p in needed if not user.has_perm(p)]
