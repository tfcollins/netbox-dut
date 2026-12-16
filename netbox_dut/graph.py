"""DUT connection graph: classify each DUT port's link and group links by far-end device.

Pure Python, no Django: ``collect.py`` turns NetBox objects into the dataclasses below,
``build()`` turns them into a ``Diagram``, and ``render.py`` draws it. Keeping this side
free of Django lets it be unit-tested without a NetBox instance.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# --- labgrid's NetBox conventions ---------------------------------------------------------
# Mirrors labgrid-plugins adi_lg_plugins/tools/netbox/client.py (UART, JTAG, SD,
# the role slugs and _CONSOLE[...].reuse / _SDMUX.reuse name prefixes). Keep in step with it.
TARGET_ROLE = "labgrid-target"
POWER_ROLE = "labgrid-power"
CONSOLE_ROLE = "labgrid-console-server"
SDMUX_ROLE = "labgrid-sd-mux"
UART_PREFIXES = ("uart", "console", "serial")
JTAG_PREFIXES = ("jtag",)
SD_PREFIXES = ("sd",)
# Custom fields shown in the DUT box, in this order (client.py CUSTOM_FIELDS on dcim.device).
DUT_FIELDS = (
    ("carrier", "Carrier"),
    ("daughter_board", "Daughter"),
    ("boot_strategy", "Boot"),
    ("exporter_host", "Exporter"),
    ("runner_label", "Runner"),
)
EXPORTER_FIELD = "exporter_host"
# -----------------------------------------------------------------------------------------

POWER, UART, JTAG, SD, ETHERNET, HOST, OTHER = "power", "uart", "jtag", "sd", "ethernet", "host", "other"
KIND_LABELS = {
    POWER: "Power",
    UART: "UART",
    JTAG: "JTAG",
    SD: "SD mux",
    ETHERNET: "Ethernet",
    HOST: "Host (logical)",
    OTHER: "Other",
}
# Draw order, top to bottom; LEFT_KINDS go on the left of the DUT, the rest on the right.
KIND_ORDER = (POWER, SD, UART, JTAG, HOST, ETHERNET, OTHER)
LEFT_KINDS = frozenset({POWER, SD})

# Link states
CONNECTED = "connected"  # a complete path to a far-end port
PARTIAL = "partial"  # cabled, but the path stops at a pass-through (patch panel) port
MARKED = "marked"  # mark_connected: connected outside NetBox's cable model
LOGICAL = "logical"  # not a cable at all (the exporter_host custom field)
UNCONNECTED = "unconnected"


@dataclass(frozen=True)
class End:
    """A device, and optionally one of its ports."""

    device: str
    device_url: str | None = None
    port: str | None = None
    port_url: str | None = None
    role: str | None = None  # device role slug
    device_id: int | None = None
    port_id: int | None = None


@dataclass
class Link:
    """One DUT port and where its cable leads."""

    port: str
    component: str  # powerport, poweroutlet, consoleport, consoleserverport, interface, frontport, rearport
    port_url: str | None = None
    far: list[End] = field(default_factory=list)  # far-end terminations (empty: none reached)
    via: list[End] = field(default_factory=list)  # pass-through ports on the way, in order
    cable: str | None = None
    cable_url: str | None = None
    cable_color: str | None = None  # hex without '#', as NetBox stores it
    mark_connected: bool = False
    detail: str | None = None  # e.g. labgrid_serial_path of the far console server port
    # The far device's labgrid_power / labgrid_sdmux custom fields and NetBox serial, when set,
    # and "outlets": how many power outlets a far PDU has (power ports only).
    far_fields: dict = field(default_factory=dict)


@dataclass
class Dut:
    name: str
    url: str | None = None
    role: str | None = None
    device_type: str | None = None
    primary_ip: str | None = None
    custom_fields: dict = field(default_factory=dict)

    def fields(self) -> list[tuple[str, str]]:
        rows = [("Type", self.device_type)] if self.device_type else []
        if self.primary_ip:
            rows.append(("IP", self.primary_ip))
        for key, label in DUT_FIELDS:
            value = self.custom_fields.get(key)
            if value not in (None, ""):
                rows.append((label, str(value)))
        return rows


@dataclass
class Edge:
    kind: str
    state: str
    dut_port: str
    dut_port_url: str | None
    far_port: str | None
    far_port_url: str | None
    via: list[End] = field(default_factory=list)
    detail: str | None = None
    cable: str | None = None
    cable_url: str | None = None
    cable_color: str | None = None

    @property
    def via_text(self) -> str:
        return ", ".join(f"{v.device} {v.port}".strip() for v in self.via)


@dataclass
class Peer:
    """A far-end device, with every edge between it and the DUT."""

    name: str
    url: str | None
    role: str | None
    side: str  # "left" | "right"
    edges: list[Edge] = field(default_factory=list)

    @property
    def kind(self) -> str:
        return min((e.kind for e in self.edges), key=KIND_ORDER.index)

    @property
    def logical(self) -> bool:
        return all(e.state == LOGICAL for e in self.edges)


@dataclass
class Diagram:
    dut: Dut
    left: list[Peer]
    right: list[Peer]
    unconnected: list[Link]

    @property
    def peers(self) -> list[Peer]:
        return self.left + self.right

    @property
    def edges(self) -> list[tuple[Peer, Edge]]:
        return [(p, e) for p in self.peers for e in p.edges]

    @property
    def kinds(self) -> list[str]:
        present = {e.kind for _, e in self.edges}
        return [k for k in KIND_ORDER if k in present]


def _starts(name: str, prefixes: tuple[str, ...]) -> bool:
    return name.strip().lower().startswith(prefixes)


def classify(link: Link) -> str:
    """The kind of connection a DUT port carries, by labgrid's naming conventions."""
    if link.component in ("powerport", "poweroutlet"):
        return POWER
    if link.component in ("consoleport", "consoleserverport"):
        if _starts(link.port, JTAG_PREFIXES):
            return JTAG
        return UART  # every non-JTAG console link is a serial console
    if link.component == "interface":
        far_roles = {e.role for e in link.far}
        if _starts(link.port, SD_PREFIXES) or SDMUX_ROLE in far_roles:
            return SD
        return ETHERNET
    return OTHER


def _state(link: Link) -> str:
    if link.far:
        return CONNECTED
    if link.via:
        return PARTIAL
    if link.mark_connected:
        return MARKED
    return UNCONNECTED


def _peer_end(link: Link, state: str) -> End:
    if state == CONNECTED:
        return link.far[0]
    if state == PARTIAL:
        return link.via[-1]
    return End(device="(outside NetBox)")  # MARKED


def build(dut: Dut, links: list[Link]) -> Diagram:
    peers: dict[str, Peer] = {}
    unconnected: list[Link] = []
    for link in links:
        state = _state(link)
        if state == UNCONNECTED:
            unconnected.append(link)
            continue
        kind = classify(link)
        end = _peer_end(link, state)
        via = link.via[:-1] if state == PARTIAL else link.via
        far_port = ", ".join(e.port for e in link.far if e.port) or (end.port if state == PARTIAL else None)
        edge = Edge(
            kind=kind,
            state=state,
            dut_port=link.port,
            dut_port_url=link.port_url,
            far_port=far_port,
            far_port_url=end.port_url if (state == PARTIAL or len(link.far) == 1) else None,
            via=via,
            detail=link.detail,
            cable=link.cable,
            cable_url=link.cable_url,
            cable_color=link.cable_color,
        )
        key = f"{state == MARKED}:{end.device}"
        peer = peers.get(key)
        if peer is None:
            peer = peers[key] = Peer(name=end.device, url=end.device_url, role=end.role, side="right")
        peer.edges.append(edge)

    # The host PC should always show: if no console cable reaches one, fall back to the
    # exporter_host custom field (an SSH target, not a NetBox device) as a logical link.
    exporter = dut.custom_fields.get(EXPORTER_FIELD)
    has_console = any(e.kind in (UART, JTAG) for p in peers.values() for e in p.edges)
    if exporter and not has_console:
        peers[f"logical:{exporter}"] = Peer(
            name=str(exporter),
            url=None,
            role=None,
            side="right",
            edges=[Edge(HOST, LOGICAL, "exporter_host", None, None, None)],
        )

    for peer in peers.values():
        peer.edges.sort(key=lambda e: (KIND_ORDER.index(e.kind), _natural(e.dut_port)))
        peer.side = "left" if peer.kind in LEFT_KINDS else "right"
    ordered = sorted(peers.values(), key=lambda p: (KIND_ORDER.index(p.kind), _natural(p.name)))
    return Diagram(
        dut=dut,
        left=[p for p in ordered if p.side == "left"],
        right=[p for p in ordered if p.side == "right"],
        unconnected=sorted(unconnected, key=lambda l: (l.component, _natural(l.port))),
    )


def _natural(text: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", text or "")]
