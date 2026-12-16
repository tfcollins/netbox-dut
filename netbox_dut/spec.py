"""Board spec: the resolved facts for one DUT, as a plain dict a host agent consumes.

Pure Python, no Django: ``collect.py`` produces the ``Dut``/``Link`` inputs, the API layer
produces ``BoardFields`` from the plugin's Board/Setup models. The output shape is pinned by
``tests/contract/board_spec_v1.json``, which is copied byte-for-byte into labgrid-plugins
(``tests/agent/board_spec_v1.json``). Bump ``SPEC_VERSION`` when the shape changes.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from .graph import ETHERNET, JTAG, POWER, SD, UART, Dut, Link, classify

SPEC_VERSION = 1
# Tags computed from NetBox facts. Twin of the agent's COMPUTED_TAGS in labgrid-plugins; keep in step.
COMPUTED_TAGS = ("boot-strategy", "carrier", "daughter-board", "runner", "board-location")
KINDS = (POWER, UART, JTAG, SD, ETHERNET)
BOOT_FILE_FIELDS = ("kuiper_release", "kuiper_bootbin", "kuiper_devicetree", "kuiper_kernel")


@dataclass
class SetupFields:
    slug: str
    template: str
    boot_strategy: str
    required: list[str] = field(default_factory=list)
    defaults: dict = field(default_factory=dict)


@dataclass
class BoardFields:
    setup: SetupFields | None
    exporter_host: str | None
    state: str
    extra_tags: dict = field(default_factory=dict)
    template_vars: dict = field(default_factory=dict)
    boot_files: dict = field(default_factory=dict)  # BOOT_FILE_FIELDS that are set
    managed: bool = False  # the agent deploys this board's exporter config


def _board_record(board: BoardFields | None) -> dict | None:
    """The Board's own values, every key present: what an agent compares against (set_board ``before``)."""
    if board is None:
        return None
    return {
        "setup": board.setup.slug if board.setup else None,
        "exporter_host": board.exporter_host,
        "state": board.state,
        "extra_tags": dict(board.extra_tags),
        "template_vars": dict(board.template_vars),
        **{k: board.boot_files.get(k) or "" for k in BOOT_FILE_FIELDS},
    }


def spec_hash(spec: dict) -> str:
    body = {k: v for k, v in spec.items() if k != "hash"}
    text = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def _serial_end(link: Link) -> dict:
    far = link.far[0]
    return {"dut_port": link.port, "device": far.device, "port": far.port, "port_id": far.port_id, "serial_path": link.detail}


def _connections(links: list[Link]) -> dict:
    conns: dict = {"power": [], "uart": None, "jtag": None, "sd": None, "ethernet": []}
    for link in links:
        kind = classify(link)
        if kind not in KINDS:
            continue
        if kind == ETHERNET:
            conns["ethernet"].append({"dut_port": link.port, "far": link.far[0].device if link.far else None})
            continue
        if not link.far:  # a cable that reaches nothing is not a connection
            continue
        far = link.far[0]
        if kind == POWER:
            conns["power"].append({
                "dut_port": link.port,
                "device": far.device,
                "device_id": far.device_id,
                "outlet": far.port,
                "outlets": link.far_fields.get("outlets"),  # how many the far device has
                "settings": link.far_fields.get("labgrid_power"),
            })
        elif kind in (UART, JTAG):
            if conns[kind] is None:
                conns[kind] = _serial_end(link)
        elif conns["sd"] is None:
            conns["sd"] = {
                "dut_port": link.port,
                "device": far.device,
                "device_id": far.device_id,
                "serial": link.far_fields.get("serial"),
                "settings": link.far_fields.get("labgrid_sdmux"),
            }
    return conns


def _tags(cf: dict, board: BoardFields | None, location: str | None) -> dict:
    setup = board.setup if board else None
    computed = {
        "boot-strategy": setup.boot_strategy if setup else cf.get("boot_strategy"),
        "carrier": cf.get("carrier"),
        "daughter-board": cf.get("daughter_board"),
        "runner": cf.get("runner_label"),
        "board-location": location,
    }
    tags = dict(board.extra_tags) if board else {}
    tags.update({k: v for k, v in computed.items() if v not in (None, "")})
    # The one extra tag that wins: a board served from a host in another place (e.g. a NUC) says where it is.
    if board and board.extra_tags.get("board-location") not in (None, ""):
        tags["board-location"] = board.extra_tags["board-location"]
    return tags


def _connected(kind: str, conns: dict, target_ip: str | None) -> bool:
    if kind == ETHERNET:  # a board's target IP satisfies it, not a cable
        return bool(target_ip)
    return bool(conns[kind])


def build_spec(dut: Dut, links: list[Link], board: BoardFields | None, *, device_id: int, location: str | None) -> dict:
    cf = dut.custom_fields or {}
    setup = board.setup if board else None
    # The Board's exporter host only: the exporter_host custom field is an SSH login, not a NetBox device.
    exporter_host = (board.exporter_host if board else None) or None
    carrier = cf.get("carrier") or None
    daughter = cf.get("daughter_board") or None
    conns = _connections(links)

    missing = []
    for name, absent in (
        ("board", board is None),
        ("setup", setup is None),
        ("exporter_host", not exporter_host),
        ("carrier", not carrier),
        ("daughter_board", not daughter),
        ("target_ip", not dut.primary_ip),
    ):
        if absent:
            missing.append(name)
    for kind in (setup.required if setup else []):
        if not _connected(kind, conns, dut.primary_ip):
            missing.append(kind)
    if conns["uart"] and not conns["uart"]["serial_path"]:
        missing.append("uart.serial_path")
    if any(not p["settings"] for p in conns["power"]):
        missing.append("power.settings")

    spec = {
        "spec_version": SPEC_VERSION,
        "board": dut.name,
        "device_id": device_id,
        "state": board.state if board else None,
        "managed": board.managed if board else False,
        "setup": {
            "slug": setup.slug,
            "template": setup.template,
            "boot_strategy": setup.boot_strategy,
            "required": list(setup.required),
            "defaults": dict(setup.defaults),
        } if setup else None,
        "exporter_host": exporter_host,
        "carrier": carrier,
        "chip": daughter,  # device type is the carrier; daughter_board is the chip,
        "target_ip": dut.primary_ip,
        "connections": conns,
        "template_vars": dict(board.template_vars) if board else {},
        "boot_files": dict(board.boot_files) if board else {},
        "tags": _tags(cf, board, location),
        "missing": missing,
        "board_record": _board_record(board),
    }
    spec["hash"] = spec_hash(spec)
    return spec
