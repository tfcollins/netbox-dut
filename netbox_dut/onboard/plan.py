"""Turn the wizard draft into an ordered list of actions (pure: no Django/NetBox imports).

The Review step shows ``Action.text``; ``execute.py`` runs the actions in one transaction.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .power import labgrid_power_value, plug_outlet_name
from .rules import DEFAULT_PORT

DEVICE = "dcim.device"
SITE = "dcim.site"
POWERPORT = "dcim.powerport"
CONSOLEPORT = "dcim.consoleport"
INTERFACE = "dcim.interface"
CSPORT = "dcim.consoleserverport"
OUTLET = "dcim.poweroutlet"

PC_ROLE = "labgrid-console-server"
PLUG_ROLE = "labgrid-power"
MUX_ROLE = "labgrid-sd-mux"

_PORT_MODEL = {"powerport": POWERPORT, "consoleport": CONSOLEPORT, "interface": INTERFACE}
_KIND_ORDER = ("power", "uart", "jtag", "sd", "ethernet")


@dataclass(frozen=True)
class Ref:
    """Either an earlier action's key or an existing object (model + pk)."""

    key: str | None = None
    model: str | None = None
    pk: int | None = None


@dataclass
class Action:
    key: str
    op: str
    text: str
    args: dict = field(default_factory=dict)


def _existing(model, selection):
    return Ref(model=model, pk=selection["id"])


def _b(name):
    return f"**{name}**"


def build_plan(draft: dict) -> list[Action]:
    board = draft["board"]
    pc = draft["pc"]
    wiring = draft.get("wiring", {})
    required = [k for k in _KIND_ORDER if k in wiring]
    board_name = board["name"]
    board_site = board["site"]

    pre: list[Action] = []  # devices: pc, board, plug, mux
    ports: list[Action] = []
    pc_ports: list[Action] = []
    cables: list[Action] = []
    tail: list[Action] = []

    def device(key, name, role, dtype, site, location=None, rack=None, serial="", cf=None):
        return Action(
            key,
            "device",
            f"Create device {_b(name)} ({dtype['label']}) at {site['label']}",
            {
                "name": name,
                "role": role,
                "device_type": _existing("dcim.devicetype", dtype),
                "site": _existing(SITE, site),
                "location": _existing("dcim.location", location) if location else None,
                "rack": _existing("dcim.rack", rack) if rack else None,
                "serial": serial,
                "custom_fields": cf or {},
            },
        )

    def port(key, dev_ref, dev_name, model, name, create, cf=None, description="", text=None):
        if text is None:
            verb = "Add" if create else "Use"
            text = f"{verb} port {_b(name)} on {_b(dev_name)}"
        return Action(
            key,
            "port",
            text,
            {
                "device": dev_ref,
                "model": model,
                "name": name,
                "create": create,
                "custom_fields": cf or {},
                "description": description,
            },
        )

    # PC
    if pc["mode"] == "new":
        pc_name = pc["name"]
        pc_ref = Ref(key="pc")
        pre.append(device("pc", pc_name, PC_ROLE, pc["device_type"], pc.get("site") or board_site))
        exporter = Ref(key="pc")
    else:
        pc_name = pc["device"]["label"]
        pc_ref = _existing(DEVICE, pc["device"])
        exporter = pc_ref

    # Board device
    cf = {"carrier": (board.get("carrier") or "").lower(), "daughter_board": (board.get("chip") or "").lower()}
    cf = {k: v for k, v in cf.items() if v}
    if board.get("runner_label"):
        cf["runner_label"] = board["runner_label"]
    pre.append(
        device(
            "board_device",
            board_name,
            board["role"],
            board["device_type"],
            board_site,
            board.get("location"),
            board.get("rack"),
            cf=cf,
        )
    )
    board_ref = Ref(key="board_device")

    def board_port(kind, model):
        w = wiring[kind]
        ports.append(port(f"port:{kind}", board_ref, board_name, model, w["port"], w["create_port"]))
        return Ref(key=f"port:{kind}"), w["port"]

    def cable(kind, a_name, b_ref, b_label):
        cables.append(
            Action(
                f"cable:{kind}",
                "cable",
                f"Cable {_b(f'{board_name} / {a_name}')} ↔ {_b(b_label)}",
                {"a": Ref(key=f"port:{kind}"), "b": b_ref},
            )
        )

    for kind in required:
        w = wiring[kind]
        if kind == "power":
            model = _PORT_MODEL[DEFAULT_PORT["power"][1]]
            _, pname = board_port("power", model)
            if w["mode"] == "outlet":
                cable("power", pname, _existing(OUTLET, w["outlet"]), w["outlet"]["label"])
            else:
                plug = w["plug"]
                fields = plug.get("fields") or {}
                settings = labgrid_power_value(plug["type"], fields)
                # The outlet answer is the outlet's name (agent render reads it back from there),
                # not part of labgrid_power: the same as labgrid-plugins' add-hardware.
                # Wiring records which outlet: one the plug's device type comes with (outlet templates,
                # never added to), or the one outlet the wizard adds when the type has none.
                outlet = plug.get("outlet") or plug_outlet_name(plug["type"], fields)
                from_type = bool(plug.get("outlet_from_type"))
                summary = ", ".join(
                    [f"power type {plug['type']}", f"outlet {outlet}"]
                    + [f"{k} {v}" for k, v in settings.items() if k != "type"]
                )
                action = device(
                    "plug", plug["name"], PLUG_ROLE, plug["device_type"], board_site, cf={"labgrid_power": settings}
                )
                action.text += f": {summary}"
                pre.append(action)
                text = (
                    f"Use outlet {_b(outlet)} of the new plug {_b(plug['name'])} (from its device type)"
                    if from_type
                    else f"Add outlet {_b(outlet)} to {_b(plug['name'])}"
                )
                action = port("plug_outlet", Ref(key="plug"), plug["name"], OUTLET, outlet, not from_type, text=text)
                action.args["plug_outlet"] = "type" if from_type else "add"  # execute checks the plug matches
                pre.append(action)
                cable("power", pname, Ref(key="plug_outlet"), f"{plug['name']} / {outlet}")
        elif kind in ("uart", "jtag"):
            _, pname = board_port(kind, CONSOLEPORT)
            if w.get("pc_port"):
                cable(kind, pname, _existing(CSPORT, w["pc_port"]), w["pc_port"]["label"])
            else:
                name = w["pc_port_name"]
                if kind == "uart":
                    cf, desc, extra = {"labgrid_serial_path": w["path"]}, w["path"], f", path `{w['path']}`"
                else:
                    # the exporter config matches the cable on labgrid_serial_path (as for a
                    # UART's device path); the description keeps the serial readable in the UI
                    desc = w.get("serial") or ""
                    cf = {"labgrid_serial_path": desc} if desc else {}
                    extra = f", serial `{desc}`" if desc else ""
                pc_ports.append(
                    port(
                        f"pc_port:{kind}",
                        pc_ref,
                        pc_name,
                        CSPORT,
                        name,
                        True,
                        cf=cf,
                        description=desc,
                        text=f"Add console server port {_b(name)} to {_b(pc_name)}{extra}",
                    )
                )
                cable(kind, pname, Ref(key=f"pc_port:{kind}"), f"{pc_name} / {name}")
        elif kind == "sd":
            _, pname = board_port("sd", INTERFACE)
            if w.get("new_mux"):
                m = w["new_mux"]
                pre.append(
                    device(
                        "mux",
                        m["name"],
                        MUX_ROLE,
                        m["device_type"],
                        board_site,
                        serial=m["serial"],
                        cf={"labgrid_sdmux": m["sdmux"]},
                    )
                )
                pre.append(
                    port(
                        "mux_dut",
                        Ref(key="mux"),
                        m["name"],
                        INTERFACE,
                        "DUT",
                        True,
                        text=f"Add interface {_b('DUT')} to {_b(m['name'])}",
                    )
                )
                cable("sd", pname, Ref(key="mux_dut"), f"{m['name']} / DUT")
            else:
                cable("sd", pname, _existing(INTERFACE, w["mux_dut"]), w["mux_dut"]["label"])
        elif kind == "ethernet":
            _, pname = board_port("ethernet", INTERFACE)
            existing = _existing("ipam.ipaddress", w["ip"]) if w.get("ip") else None
            address = w["ip"]["label"] if w.get("ip") else w["address"]
            tail.append(
                Action(
                    "ip",
                    "ip",
                    f"Assign {_b(address)} to {_b(f'{board_name} / {pname}')} as its primary IP",
                    {
                        "address": address,
                        "existing": existing,
                        "interface": Ref(key="port:ethernet"),
                        "primary_of": board_ref,
                    },
                )
            )

    setup = draft["setup"]
    tail.append(
        Action(
            "board",
            "board",
            f"Create Board record: setup {_b(setup['setup']['label'])}, "
            f"exporter host {_b(pc_name)}, state Onboarding",
            {
                "device": board_ref,
                "setup": _existing("netbox_dut.setup", setup["setup"]),
                "exporter_host": exporter,
                "template_vars": setup.get("template_vars") or {},
                "boot_files": setup.get("boot_files") or {},
            },
        )
    )
    # order: pc, board, plug(+outlet), mux(+DUT) come out of ``pre`` in that order already
    return pre + ports + pc_ports + cables + tail
