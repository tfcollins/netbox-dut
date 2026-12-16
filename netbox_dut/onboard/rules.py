"""Guardrail rules for the add-board wizard (pure: no Django/NetBox imports).

Forms call these to produce error/warning/info messages and dropdown options.
Port kinds mirror ``netbox_dut.graph.classify``.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from netbox_dut.graph import (
    ETHERNET,
    JTAG,
    JTAG_PREFIXES,
    POWER,
    SD,
    SD_PREFIXES,
    UART,
    _starts,
)

ERROR, WARNING, INFO = "error", "warning", "info"
BOARD_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
SERIAL_PREFIX = "/dev/serial/by-id/"
STALE_AFTER = timedelta(hours=1)

DEFAULT_PORT = {
    POWER: ("Power 1", "powerport"),
    UART: ("UART", "consoleport"),
    JTAG: ("JTAG", "consoleport"),
    SD: ("SD", "interface"),
    ETHERNET: ("eth0", "interface"),
}

TEMPLATE_VAR_HINTS = {
    "root_target": (
        "1",
        "JTAG target number of the ARM core cluster; 1 on ZynqMP boards",
    ),
    "microblaze_target": (
        "",
        "JTAG target of the MicroBlaze, only for designs that have one",
    ),
}


@dataclass(frozen=True)
class Message:
    level: str  # "error" | "warning" | "info"
    text: str
    key: str = ""
    link: str = ""


def blocking(messages: list[Message], acks: list[str]) -> bool:
    """True if any error, or any warning whose key has not been acknowledged."""
    return any(
        m.level == ERROR or (m.level == WARNING and m.key not in acks) for m in messages
    )


@dataclass(frozen=True)
class PortInfo:
    name: str
    component: str  # "powerport" | "consoleport" | "interface"


def ports_of_kind(ports: list[PortInfo], kind: str) -> list[PortInfo]:
    if kind == POWER:
        return [p for p in ports if p.component == "powerport"]
    if kind == UART:  # like graph.classify: every non-JTAG console port is a UART
        return [
            p
            for p in ports
            if p.component == "consoleport" and not _starts(p.name, JTAG_PREFIXES)
        ]
    if kind == JTAG:
        return [
            p
            for p in ports
            if p.component == "consoleport" and _starts(p.name, JTAG_PREFIXES)
        ]
    if kind == SD:
        return [
            p
            for p in ports
            if p.component == "interface" and _starts(p.name, SD_PREFIXES)
        ]
    if kind == ETHERNET:
        return [
            p
            for p in ports
            if p.component == "interface" and not _starts(p.name, SD_PREFIXES)
        ]
    return []


def check_board_name(
    name: str, *, taken: bool, place_exists: bool | None, adoption_url: str | None
) -> list[Message]:
    out: list[Message] = []
    if not BOARD_NAME_RE.match(name or ""):
        out.append(
            Message(
                ERROR,
                "Use letters, digits, '_', '.' or '-', starting with a letter or digit (no spaces).",
            )
        )
        return out
    if taken:
        out.append(Message(ERROR, f"A device named {name} already exists in NetBox."))
    if name != name.lower():
        out.append(
            Message(
                INFO, "Lowercase names are conventional for boards and labgrid places."
            )
        )
    if place_exists is None:
        out.append(
            Message(
                INFO,
                "Couldn't check the coordinator for an existing place with this name.",
            )
        )
    elif place_exists:
        out.append(
            Message(
                WARNING,
                f"A labgrid place named {name} already exists on the coordinator.",
                key="place_exists",
            )
        )
    if adoption_url:
        out.append(
            Message(
                WARNING,
                "The agent already found this board; apply that proposal instead.",
                key="adoption",
                link=adoption_url,
            )
        )
    return out


def check_pc_name(name: str, *, taken: bool, board_name: str) -> list[Message]:
    out: list[Message] = []
    if not BOARD_NAME_RE.match(name or ""):
        out.append(
            Message(
                ERROR,
                "Use letters, digits, '_', '.' or '-', starting with a letter or digit (no spaces).",
            )
        )
        return out
    if name == board_name:
        out.append(Message(ERROR, "The PC needs a different name from the board."))
    if taken:
        out.append(Message(ERROR, f"A device named {name} already exists in NetBox."))
    return out


def check_serial_path(path: str) -> list[Message]:
    path = (path or "").strip()
    if path.startswith(SERIAL_PREFIX) and len(path) > len(SERIAL_PREFIX):
        return []
    if path.startswith(("/dev/ttyUSB", "/dev/ttyACM")):
        return [
            Message(
                ERROR,
                "these numbers change across reboots; use the /dev/serial/by-id/ path",
            )
        ]
    return [Message(ERROR, f"The serial path must start with {SERIAL_PREFIX}")]


def check_ip(
    address: str, *, assigned_to: str | None, exists_unassigned: bool, in_prefix: bool
) -> list[Message]:
    address = (address or "").strip()
    if "/" not in address:
        return [Message(ERROR, "Include the prefix length, for example 192.0.2.87/24.")]
    try:
        ipaddress.ip_interface(address)
    except ValueError:
        return [
            Message(ERROR, f"{address} is not a valid IP address with prefix length.")
        ]
    if assigned_to:
        return [Message(ERROR, f"{address} is already assigned to {assigned_to}.")]
    out: list[Message] = []
    if exists_unassigned:
        out.append(
            Message(
                INFO,
                f"{address} already exists in NetBox, unassigned; it will be reused.",
            )
        )
    if not in_prefix:
        out.append(
            Message(
                WARNING,
                f"{address} is not inside any prefix known to NetBox.",
                key="no_prefix",
            )
        )
    return out


def scan_age(scanned_at: datetime | None, now: datetime) -> list[Message]:
    if scanned_at is None:
        return [
            Message(
                WARNING,
                "This PC has not been scanned; the lists below may be incomplete.",
                key="stale_scan",
            )
        ]
    if now - scanned_at > STALE_AFTER:
        mins = int((now - scanned_at).total_seconds() // 60)
        return [
            Message(
                WARNING,
                f"The PC scan is {mins} minutes old (over 1 hour); rescan to refresh.",
                key="stale_scan",
            )
        ]
    return []


@dataclass(frozen=True)
class Option:
    value: str
    label: str
    disabled: bool
    note: str


def _used_by_other(used_by, board: str) -> bool:
    """True if the exporter config named in ``used_by`` is not this board's.

    The config's path names the board as a whole component, with or without a YAML suffix
    (``/etc/labgrid/zcu102.yaml``, ``/etc/labgrid/exporters/zcu102/resources.yaml``); a
    longer name that merely contains it (``zcu102-ad9081-b.yaml``) is another board's.
    """
    used_by = str(used_by or "")
    if not used_by:
        return False
    parts = {re.sub(r"\.ya?ml$", "", p, flags=re.IGNORECASE).lower() for p in used_by.split("/") if p}
    return board.lower() not in parts


def _note(used_by, taken_by: str | None, board: str) -> tuple[bool, str]:
    if taken_by and taken_by != board:
        return True, f"in NetBox for {taken_by}"
    if _used_by_other(used_by, board):
        return True, f"used by {used_by}"
    if used_by:
        return False, f"used by {used_by}"
    return False, "unused"


def serial_options(
    hardware: dict, *, board: str, netbox_paths: dict[str, str]
) -> list[Option]:
    out = []
    for s in (hardware or {}).get("serial") or []:
        link = s.get("link", "")
        disabled, note = _note(s.get("used_by", ""), netbox_paths.get(link), board)
        label = (
            " ".join(
                x
                for x in (s.get("adapter", ""), s.get("serial", ""), s.get("tty", ""))
                if x
            )
            or link
        )
        out.append(Option(link, label, disabled, note))
    return out


def jtag_options(
    hardware: dict, *, board: str, netbox_jtag: dict[str, str]
) -> list[Option]:
    """JTAG cables from the scan. ``jtag_users`` is a list of exporter configs exporting a
    JTAG device, so it cannot attribute a cable; NetBox records (``netbox_jtag``) do."""
    hw = hardware or {}
    cables = hw.get("jtag") or []
    users = hw.get("jtag_users")
    users = [str(u) for u in users] if isinstance(users, (list, tuple)) else []
    others = [u for u in users if board.lower() not in u.lower()]
    all_claimed = bool(others) and len(cables) <= len(users)
    out = []
    for j in cables:
        serial = j.get("serial", "")
        owner = netbox_jtag.get(serial)
        if owner and owner != board:
            disabled, note = True, f"used by {owner}"
        elif all_claimed and not owner:
            disabled, note = False, "may be in use by " + ", ".join(others)
        else:
            disabled, note = False, "unused"
        label = (
            " ".join(x for x in (j.get("name", ""), j.get("usb_id", ""), serial) if x)
            or serial
        )
        out.append(Option(serial, label, disabled, note))
    return out


def sdmux_options(
    hardware: dict, *, board: str, netbox_muxes: dict[str, str]
) -> list[Option]:
    out = []
    for m in (hardware or {}).get("sdmuxes") or []:
        serial = m.get("serial", "")
        disabled, note = _note(m.get("used_by", ""), netbox_muxes.get(serial), board)
        label = " ".join(x for x in (serial, m.get("disk", "")) if x) or serial
        out.append(Option(serial, label, disabled, note))
    return out


def template_var_keys(required: list[str], defaults: dict) -> list[str]:
    keys = list(defaults)
    if "jtag" in required:
        keys += [k for k in TEMPLATE_VAR_HINTS if k not in keys]
    return keys


_NEED_KEY = {"jtag": "jtag", "sdmux": "sdmuxes", "vivado": "vivado"}


def setup_fit(host_needs: list[str], hardware: dict | None) -> tuple[bool | None, str]:
    if hardware is None:
        return None, "can't check PC yet (no scan)"
    missing = [
        n for n in host_needs if n in _NEED_KEY and not hardware.get(_NEED_KEY[n])
    ]
    if missing:
        return False, "PC scan found no " + ", ".join(missing)
    return True, ""
