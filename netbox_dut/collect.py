"""NetBox objects -> ``graph`` dataclasses. The only module that touches NetBox models."""

from __future__ import annotations

from .graph import Dut, End, Link

# (Device related manager, component name used by graph.classify)
COMPONENTS = (
    ("powerports", "powerport"),
    ("poweroutlets", "poweroutlet"),
    ("consoleports", "consoleport"),
    ("consoleserverports", "consoleserverport"),
    ("interfaces", "interface"),
    ("frontports", "frontport"),
    ("rearports", "rearport"),
)
# Ports that only matter when something is plugged in (unused ones aren't "missing cables").
ONLY_IF_CABLED = frozenset({"poweroutlet", "consoleserverport", "frontport", "rearport"})
# Interfaces that never take a cable.
LOGICAL_IF_TYPES = frozenset({"virtual", "lag", "bridge"})
SERIAL_PATH_FIELD = "labgrid_serial_path"  # client.py SERIAL_PATH_FIELD, on console server ports
FAR_DEVICE_FIELDS = ("labgrid_power", "labgrid_sdmux")  # device custom fields copied to Link.far_fields


def _url(obj) -> str | None:
    try:
        return obj.get_absolute_url()
    except Exception:  # noqa: BLE001 - e.g. objects without a detail view
        return None


def _owner(term):
    """The device (or panel/circuit/...) a cable termination belongs to."""
    for attr in ("device", "power_panel", "circuit"):
        owner = getattr(term, attr, None)
        if owner is not None:
            return owner
    return None


def end_of(term) -> End:
    owner = _owner(term)
    if owner is None:  # e.g. a provider network: the object is the far end itself
        return End(device=str(term), device_url=_url(term))
    role = getattr(getattr(owner, "role", None), "slug", None)
    return End(
        device=str(owner), device_url=_url(owner), port=term.name, port_url=_url(term), role=role,
        device_id=getattr(owner, "pk", None), port_id=getattr(term, "pk", None),
    )


def _compress(ends: list[End]) -> list[End]:
    """One via entry per pass-through device: 'pp-1 3/rear' rather than two entries."""
    out: list[End] = []
    for e in ends:
        if out and out[-1].device == e.device:
            prev = out[-1]
            out[-1] = End(
                prev.device, prev.device_url, f"{prev.port}/{e.port}", prev.port_url, prev.role,
                prev.device_id, prev.port_id,
            )
        else:
            out.append(e)
    return out


def _trace(port) -> tuple[list, list]:
    """(far-end terminations, pass-through terminations) of a cabled port."""
    if not hasattr(port, "trace"):  # front/rear ports aren't path endpoints
        return [], list(port.link_peers)
    segments = port.trace()
    if not segments:
        return [], list(port.link_peers)
    path = port.path
    complete = bool(path and path.is_complete)
    far = list(segments[-1][2]) if complete else []
    middle = []
    for i, (a_terms, _cables, b_terms) in enumerate(segments):
        if i:
            middle.extend(a_terms)
        if not (complete and i == len(segments) - 1):
            middle.extend(b_terms)
    return far, middle


def link_of(port, component: str) -> Link:
    link = Link(port=port.name, component=component, port_url=_url(port), mark_connected=port.mark_connected)
    cable = port.cable
    if cable is None:
        return link
    link.cable = cable.label or f"#{cable.pk}"
    link.cable_url = _url(cable)
    link.cable_color = cable.color or None
    far, via = _trace(port)
    if component in ("frontport", "rearport"):  # first hop only: show it as the far end
        far, via = via, []
    link.far = [end_of(t) for t in far]
    link.via = _compress([end_of(t) for t in via])
    for t in far:
        serial = (getattr(t, "custom_field_data", None) or {}).get(SERIAL_PATH_FIELD)
        if serial:
            link.detail = serial
    if far:
        owner = _owner(far[0])
        if owner is not None:
            data = getattr(owner, "custom_field_data", None) or {}
            link.far_fields = {k: data[k] for k in FAR_DEVICE_FIELDS if data.get(k)}
            if getattr(owner, "serial", None):
                link.far_fields["serial"] = owner.serial
            if component == "powerport" and hasattr(owner, "poweroutlets"):  # a PDU, not a power panel
                link.far_fields["outlets"] = owner.poweroutlets.count()
    return link


def collect(device) -> tuple[Dut, list[Link]]:
    dut = Dut(
        name=str(device),
        url=_url(device),
        role=getattr(device.role, "slug", None),
        device_type=str(device.device_type) if device.device_type_id else None,
        primary_ip=str(device.primary_ip.address.ip) if device.primary_ip else None,
        custom_fields=dict(device.custom_field_data or {}),
    )
    links = []
    for manager, component in COMPONENTS:
        qs = getattr(device, manager).all().select_related("cable")
        if component == "interface":
            qs = qs.exclude(type__in=LOGICAL_IF_TYPES)
        for port in qs:
            if component in ONLY_IF_CABLED and port.cable_id is None and not port.mark_connected:
                continue
            links.append(link_of(port, component))
    return dut, links
