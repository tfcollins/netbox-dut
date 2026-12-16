"""Step 4: what is cabled to what, one section per connection kind the setup needs."""

from __future__ import annotations

import re

from django import forms
from django.utils import timezone

from dcim.models import ConsoleServerPort, Device, DeviceType, PowerOutlet
from ipam.models import IPAddress, Prefix

from .. import lab
from ..power import (
    existing_outlet_problem,
    existing_outlet_warning,
    load_power_types,
    outlet_field,
    parse_field_value,
    plug_outlet_name,
    plug_outlet_problem,
    plug_outlet_warning,
    required_env,
)
from ..rules import (
    BOARD_NAME_RE,
    DEFAULT_PORT,
    ERROR,
    INFO,
    SERIAL_PREFIX,
    STALE_AFTER,
    WARNING,
    Message,
    check_ip,
    check_serial_path,
    jtag_options,
    ports_of_kind,
    sdmux_options,
    serial_options,
)
from ..plan import MUX_ROLE, PLUG_ROLE
from .base import (
    CREATE,
    OpenChoiceField,
    OptionSelect,
    SoftCharField,
    SoftChoiceField,
    SoftModelChoiceField,
    StepForm,
    sel,
)

ORDER = ("power", "uart", "jtag", "sd", "ethernet")
TITLES = {"power": "Power", "uart": "UART (serial console)", "jtag": "JTAG", "sd": "SD mux", "ethernet": "Ethernet"}
COMPONENT_WORDS = {"powerport": "power ports", "consoleport": "console ports", "interface": "interfaces"}
OUTLET, NEW = "outlet", "new"
NEW_MUX = "__new__"
TYPED = "__typed__"  # UART dropdown choice: the adapter is not in the scan, type its path
# The SD mux dropdown: options that add a new mux carry data-new-mux, so CSS shows the new-mux fields only then.
MUX_SELECT = {"mark": "data-new-mux", "attrs": {"class": "no-ts", "id": "dut-sd-mux"}}


def partition(disk: str) -> str:
    """The card's boot partition, named like labgrid-plugins' SDMux.partition does."""
    return f"{disk}-part1" if "/by-id/" in disk else f"{disk}1"


def plug_field(type_key: str, param: str) -> str:
    return f"power__{type_key}__{param}"


def _labelled(options):
    return [(o.value, f"{o.label} — {o.note}") for o in options]


class WiringStepForm(StepForm):
    STEP = "wiring"
    ACK_KEYS = frozenset({"no_prefix", "whole_device", "one_outlet"})

    # -- building ------------------------------------------------------------------------

    def build(self):
        d = self.draft
        self.board = d["board"]
        self.board_name = self.board["name"]
        self.pc = d["pc"]
        self.pc_id = self.pc["device"]["id"] if self.pc["mode"] == "existing" else None
        self.pc_name = self.pc["device"]["label"] if self.pc_id else self.pc["name"]
        setup = d["setup"]
        self.kinds = [k for k in ORDER if k in setup["required"]]
        self.optional = [k for k in ORDER if k in (setup.get("optional") or []) and k not in self.kinds]
        self.ports = lab.type_ports(self.board["device_type"]["id"])
        hardware, scanned_at = lab.pc_scan(self.pc_id) if self.pc_id else (None, None)
        fresh = scanned_at is not None and timezone.now() - scanned_at <= STALE_AFTER
        self.scan = hardware if hardware is not None and fresh else None
        self.scan_expired = hardware is not None and not fresh
        if self.scan_expired:
            self.note(Message(INFO, f"{self.pc_name}'s agent scan is now older than an hour, so the lists below "
                              "are typed in; pick again."))
        self.device_types = DeviceType.objects.restrict(self.user, "view").order_by("manufacturer__name", "model")
        for kind in self.kinds + self.optional:
            if kind in self.optional:
                self.fields[f"{kind}_use"] = forms.BooleanField(
                    label=f"Wire {TITLES[kind]} too",
                    required=False,
                    help_text="Optional for this setup; tick to record this connection as well.",
                )
            self.build_port(kind)
            getattr(self, f"build_{kind}")()

    def build_port(self, kind):
        default, component = DEFAULT_PORT[kind]
        names = [p.name for p in ports_of_kind(self.ports, kind)]
        choices = [(n, n) for n in names] + [(CREATE, f"Add a port named {default}")]
        self.fields[f"{kind}_port"] = OpenChoiceField(
            label="Board port",
            choices=choices,
            initial=names[0] if names else CREATE,
            help_text=f"The board's {TITLES[kind]} port: the device type's {COMPONENT_WORDS[component]} of this "
            f"kind, or a new one named {default}. Existing ports are never renamed.",
        )
        if not names:
            self.note(
                Message(INFO, f"The device type has no {TITLES[kind]} port; the wizard will add one named {default}."),
                f"{kind}_info",
            )

    def build_power(self):
        visible = set(PowerOutlet.objects.restrict(self.user, "view").values_list("pk", flat=True))
        self.outlets = {o.pk: o for o in lab.free_outlets(self.user) if o.pk in visible}
        # outlets labgrid could not switch from their NetBox name: shown greyed with the reason
        self.outlet_problems = {
            pk: problem for pk, o in self.outlets.items()
            if (problem := existing_outlet_problem(o.ptype, o.device, o.name, o.outlets, settings=o.settings,
                                               cabled=o.cabled))
        }
        groups: dict[str, list] = {}
        for pk, o in self.outlets.items():
            note = self.outlet_problems.get(pk, (None,))[0]
            groups.setdefault(f"{o.device} ({o.ptype or 'no power type'})", []).append(
                (pk, f"{o.label} — {note}" if note else o.label))
        self.fields["power_mode"] = SoftChoiceField(
            label="Power from",
            choices=((OUTLET, "A free outlet already in NetBox"), (NEW, "A new plug")),
            initial=OUTLET if self.outlets else NEW,
            widget=forms.RadioSelect,
            help_text="One power connection per board: a free PDU/plug outlet, or a new plug.",
        )
        self.fields["power_outlet"] = SoftChoiceField(
            label="Outlet",
            choices=[("", "---------")] + list(groups.items()),
            widget=OptionSelect(disabled=[str(pk) for pk in self.outlet_problems]),
            help_text="Outlets on labgrid-power devices with no cable yet, grouped by device and power type. "
            "Greyed ones labgrid could not switch (e.g. a name it cannot read as the outlet number).",
        )
        self.fields["power_plug_name"] = SoftCharField(
            label="Plug name",
            initial=f"{self.board_name}-power",
            help_text="Name of the new plug device. If its device type comes with outlets, the board is cabled "
            "to the one the outlet answer below names; otherwise the plug gets one outlet, named after the answer "
            "(1 if the type has none or it is left blank).",
        )
        self.fields["power_plug_device_type"] = SoftModelChoiceField(
            label="Plug device type",
            queryset=self.device_types,
            help_text="The plug's model, e.g. a smart plug type. Its outlets (if it has any) are the plug's "
            "outlets; the wizard never adds one next to them.",
        )
        types = load_power_types()
        self.fields["power_plug_type"] = SoftChoiceField(
            label="Power type",
            choices=[("", "---------")] + [(k, t.label) for k, t in types.items()],
            widget=forms.Select(attrs={"class": "no-ts", "id": "dut-power-type"}),
            help_text="How labgrid switches the plug. Only its settings go into NetBox, never passwords or tokens.",
        )
        self.power_types = []
        for key, t in types.items():
            names = []
            for f in t.fields:
                name = plug_field(key, f.param)
                extra = " Required." if f.default is None else (f" Default {f.default}." if f.default else " Optional.")
                if f.scope == "outlet":
                    # agent render reads this back from the outlet's name, as for add-hardware's plugs
                    kw = dict(label=f"Outlet: {f.prompt}", help_text="Names the plug's outlet in NetBox, which "
                              "labgrid reads it from (not stored in labgrid_power): one of the device type's outlets "
                              f"if it has any.{extra}")
                else:
                    kw = dict(label=f.prompt, help_text=f"Stored as {f.param} in labgrid_power.{extra}")
                # required (asterisk) only when there is no default; checked in clean() for the chosen type
                soft = f.default is None
                char, choice = (SoftCharField, SoftChoiceField) if soft else (forms.CharField, OpenChoiceField)
                if f.default is not None:
                    kw["required"] = False
                if f.choices:
                    self.fields[name] = choice(choices=[("", "---------")] + [(c, c) for c in f.choices], **kw)
                else:
                    self.fields[name] = char(initial=f.default or "", **kw)
                names.append(name)
            self.power_types.append({"key": key, "label": t.label, "fields": names, "env": required_env(key)})

    def build_uart(self):
        options = []
        if self.scan is not None:
            options = serial_options(self.scan, board=self.board_name, netbox_paths=lab.netbox_serial_paths())
        typed_help = (f"The adapter's stable path on the PC: run `ls {SERIAL_PREFIX}` there and pick the board's "
                      "port, e.g. /dev/serial/by-id/usb-FTDI_..-if01-port0.")
        if options:
            self.uart_options = {o.value: o for o in options}
            self.fields["uart_path"] = SoftChoiceField(
                label="Serial adapter",
                choices=[("", "---------")] + _labelled(options) + [(TYPED, "Not plugged in yet — type its path")],
                widget=OptionSelect(disabled=[o.value for o in options if o.disabled]),
                help_text="USB serial adapters the agent found on the PC. Greyed ones belong to another board. "
                "If the board's adapter is not listed, choose the last entry and type its path below.",
            )
            self.fields["uart_path_typed"] = forms.CharField(
                label="Typed serial path",
                max_length=200,
                required=False,
                help_text="Only if you chose \"Not plugged in yet\" above. " + typed_help,
            )
            if not self.is_bound and self.initial.get("uart_path") != TYPED:
                self.initial["uart_path_typed"] = ""  # the path was picked from the list
        else:
            self.uart_options = None
            self.fields["uart_path_typed"] = SoftCharField(label="Serial path", max_length=200, help_text=typed_help)

    def build_jtag(self):
        cables = (self.scan or {}).get("jtag") or []
        if self.scan is not None and cables:
            options = jtag_options(self.scan, board=self.board_name, netbox_jtag=lab.netbox_jtag_serials())
            self.jtag_options = {o.value: o for o in options}
            self.fields["jtag_serial"] = OpenChoiceField(
                label="JTAG cable",
                required=False,
                choices=[("", "Not listed / not plugged in yet")] + _labelled(options),
                widget=OptionSelect(
                    disabled=[o.value for o in options if o.disabled]
                ),
                help_text="JTAG cables the agent found on the PC. The USB serial is kept on the PC's port.",
            )
        else:
            self.jtag_options = None
            self.fields["jtag_serial"] = forms.CharField(
                label="JTAG cable USB serial",
                max_length=100,
                required=False,
                help_text="Optional: the cable's USB serial (lsusb -v or the cable label), so it can be told apart.",
            )

    def build_sd(self):
        visible = set(Device.objects.restrict(self.user, "view").values_list("pk", flat=True))
        self.nb_muxes = {s: v for s, v in lab.netbox_muxes().items() if v[0] in visible}
        self.mux_names = dict(
            Device.objects.filter(pk__in=[v[0] for v in self.nb_muxes.values()]).values_list("pk", "name")
        )
        options = []
        if self.scan is not None:
            options = sdmux_options(
                self.scan, board=self.board_name, netbox_muxes={s: v[2] for s, v in self.nb_muxes.items()}
            )
        new_choice = (NEW_MUX, "A new SD mux — type its details below")
        if options:
            self.sd_options = {o.value: o for o in options}
            labelled = [
                (o.value, f"{o.label} — {o.note}"
                 + (f" (in NetBox: {self.mux_names[self.nb_muxes[o.value][0]]})" if o.value in self.nb_muxes else
                    " (new: will be added to NetBox)"))
                for o in options
            ]
            self.fields["sd_mux"] = SoftChoiceField(
                label="SD mux",
                choices=[("", "---------")] + labelled + [new_choice],
                widget=OptionSelect(
                    disabled=[o.value for o in options if o.disabled],
                    marked=[o.value for o in options if o.value not in self.nb_muxes] + [NEW_MUX],
                    **MUX_SELECT,
                ),
                help_text="USB SD muxes the agent found on the PC. One already in NetBox is cabled to its DUT "
                "interface; a new one is added. Not listed? Choose the last entry and type its details.",
            )
        else:
            self.sd_options = None
            self.fields["sd_mux"] = SoftChoiceField(
                label="SD mux",
                choices=[("", "---------")]
                + [(s, f"{self.mux_names[v[0]]} (serial {s})" + (f" — used by {v[2]}" if v[2] else ""))
                   for s, v in self.nb_muxes.items()]
                + [new_choice],
                widget=OptionSelect(marked=[NEW_MUX], **MUX_SELECT),
                help_text="SD muxes already in NetBox, or a new one.",
            )
        typed = "Only for a new mux you type in: "
        self.fields["sd_serial"] = SoftCharField(
            label="New mux USB serial",
            max_length=50,
            help_text=typed + "its USB serial; it becomes the device's serial number.",
        )
        self.fields["sd_sdmux_path"] = SoftCharField(
            label="New mux control device",
            max_length=200,
            help_text=typed + "the /dev/sg* device that switches it, on the PC.",
        )
        self.fields["sd_boot_partition"] = SoftCharField(
            label="New mux boot partition",
            max_length=200,
            help_text=typed + "the card's boot partition through it, e.g. /dev/disk/by-id/usb-..-part1.",
        )
        self.fields["sd_mux_name"] = SoftCharField(
            label="New mux name",
            initial=f"{self.board_name}-sdmux",
            help_text="Only used if the mux is new: the name of its device in NetBox.",
        )
        self.fields["sd_mux_device_type"] = SoftModelChoiceField(
            label="New mux device type",
            queryset=self.device_types,
            help_text="Only used if the mux is new: its model.",
        )

    def build_ethernet(self):
        site = self.board["site"]["id"]
        visible = set(Prefix.objects.restrict(self.user, "view").values_list("pk", flat=True))
        self.fields["ethernet_address"] = SoftCharField(
            label="IP address",
            max_length=64,
            help_text="The board's address with prefix length, e.g. 192.0.2.87/24. It becomes the primary IP.",
        )
        self.fields["ethernet_prefix"] = forms.ChoiceField(
            label="Prefix",
            required=False,
            choices=[("", "---------")] + [(pk, label) for pk, label in lab.prefix_choices(site) if pk in visible],
            help_text="Pick a prefix, then Next free fills in its first available address.",
        )

    # -- draft round trip ----------------------------------------------------------------

    @classmethod
    def data_from_draft(cls, draft):
        w = draft.get("wiring")
        if not w:
            return {}
        data = {}
        for kind, v in w.items():
            data[f"{kind}_use"] = True
            data[f"{kind}_port"] = CREATE if v.get("create_port") else v.get("port")
        if "power" in w:
            p = w["power"]
            data["power_mode"] = p["mode"]
            if p["mode"] == OUTLET:
                data["power_outlet"] = str(p["outlet"]["id"])
            else:
                plug = p["plug"]
                data.update(
                    power_plug_name=plug["name"],
                    power_plug_device_type=plug["device_type"]["id"],
                    power_plug_type=plug["type"],
                )
                for param, value in (plug.get("fields") or {}).items():
                    data[plug_field(plug["type"], param)] = str(value)
        if "uart" in w:
            u = w["uart"]
            # The path also goes in the typed box: if the PC's scan expires the dropdown becomes that box,
            # and the user should not have to type the path again (build_uart blanks it when not needed).
            data.update(uart_path=TYPED if u.get("typed") else u["path"], uart_path_typed=u["path"])
        if "jtag" in w:
            data["jtag_serial"] = w["jtag"].get("serial", "")
        if "sd" in w:
            sd = w["sd"]
            if sd.get("new_mux"):
                m = sd["new_mux"]
                data.update(
                    sd_mux=m["serial"] if m.get("from_scan") else NEW_MUX,
                    sd_mux_name=m["name"],
                    sd_mux_device_type=m["device_type"]["id"],
                    sd_serial=m["serial"],
                    sd_sdmux_path=m["sdmux"].get("sdmux_path", ""),
                    sd_boot_partition=m["sdmux"].get("boot_partition", ""),
                )
            else:
                data["sd_mux"] = sd.get("mux_serial", "")
        if "ethernet" in w:
            e = w["ethernet"]
            data["ethernet_address"] = e["ip"]["label"] if e.get("ip") else e["address"]
        return data

    # -- validation ----------------------------------------------------------------------

    def used_kinds(self):
        cd = self.cleaned_data
        return self.kinds + [k for k in self.optional if cd.get(f"{k}_use")]

    def clean(self):
        cd = super().clean()
        self.out = {}
        for kind in self.used_kinds():
            port = cd.get(f"{kind}_port")
            if port not in dict(self.fields[f"{kind}_port"].choices):
                self.err(f"{kind}_port", "Pick one of the board's ports, or add a new one."
                         if not port else f"The board's device type has no port named {port}; pick another.")
                continue
            create = port == CREATE
            section = {"port": DEFAULT_PORT[kind][0] if create else port, "create_port": create}
            getattr(self, f"clean_{kind}_section")(cd, section)
            self.out[kind] = section
        return cd

    def err(self, field, text):
        self.note(Message(ERROR, text), field)

    def name_problem(self, field, name, what):
        if not name:
            return self.err(field, f"Type a name for the {what}.")
        if not BOARD_NAME_RE.match(name):
            return self.err(field, "Use letters, digits, '_', '.' or '-', starting with a letter or digit (no spaces).")
        if name in (self.board_name, self.pc_name) or lab.device_name_taken(name):
            return self.err(field, f"A device named {name} already exists or is being added; pick another name.")

    def clean_power_section(self, cd, s):
        mode = cd.get("power_mode")
        s.update(mode=mode, outlet=None, plug=None)
        if mode == OUTLET:
            raw = cd.get("power_outlet")
            pk = int(raw) if raw and re.fullmatch(r"\d+", str(raw), re.ASCII) else None
            if pk is None:
                return self.err("power_outlet", "Pick a free outlet, or choose a new plug.")
            if pk not in self.outlets:
                return self.err("power_outlet", "That outlet is no longer free; pick another.")
            if pk in self.outlet_problems:
                return self.err("power_outlet", self.outlet_problems[pk][1])
            o = self.outlets[pk]
            if warning := existing_outlet_warning(o.ptype, o.device, o.name, o.outlets):
                # labgrid switches more than this outlet: fine for a plug only this board uses, once understood
                self.note(Message(WARNING, warning[1], key=warning[0]), "power_outlet")
            s["outlet"] = {"id": pk, "label": o.label}
            return
        if mode != NEW:
            return self.err("power_mode", "Choose where the board's power comes from.")
        if not lab.role_exists(PLUG_ROLE):
            self.err("power_mode", f"Device role '{PLUG_ROLE}' does not exist in NetBox; an administrator must "
                     "create it before a new plug can be added.")
        if lab.missing_permissions(self.user, new_pc=False, new_plug=True, new_mux=False):
            self.err("power_mode", "Adding a plug needs the dcim.add_poweroutlet permission, which you do not have.")
        name = (cd.get("power_plug_name") or "").strip()
        self.name_problem("power_plug_name", name, "plug")
        dtype = cd.get("power_plug_device_type")
        if not dtype:
            self.err("power_plug_device_type", "Pick the plug's device type.")
        key = cd.get("power_plug_type")
        types = load_power_types()
        if key not in types:
            return self.err("power_plug_type", "Pick the power type.")
        fields, outlet_ok = {}, True
        for f in types[key].fields:
            name_f = plug_field(key, f.param)
            value = (cd.get(name_f) or "").strip() or (f.default or "")
            if not value:
                if f.default is None:
                    self.err(name_f, f"{f.prompt} is needed for {types[key].label}.")
                    outlet_ok = outlet_ok and f.scope != "outlet"
                continue
            try:
                value = parse_field_value(f, value)
            except ValueError as e:
                self.err(name_f, f"{f.prompt} must be {e}.")
                outlet_ok = outlet_ok and f.scope != "outlet"
                continue
            fields[f.param] = value
        if not dtype:
            return
        # The outlet answer must come back from the outlet the board is cabled to, with the plug's true
        # outlet count: the device type's outlet templates (NetBox adds them all), or the one the wizard adds.
        templates = lab.outlet_templates(dtype.pk)
        field = outlet_field(key)
        if outlet_ok:
            value = fields.get(field.param, "") if field else None
            if problem := plug_outlet_problem(key, value, templates, device_type=str(dtype)):
                return self.err(plug_field(key, field.param) if field else "power_plug_device_type", problem)
        outlet = plug_outlet_name(key, fields, templates)
        if warning := plug_outlet_warning(key, name, templates):
            self.note(Message(WARNING, warning[1], key=warning[0]), "power_plug_device_type")
        s["plug"] = {"name": name, "device_type": sel(dtype), "type": key, "fields": fields,
                     "outlet": outlet, "outlet_from_type": bool(templates)}

    def pc_port_section(self, kind, s, path=None):
        """Reuse an uncabled PC port with this path, or name a new one; refuse a name clash."""
        s.update(pc_port=None, pc_port_name=f"{self.board_name}-{kind}")
        if not self.pc_id:
            return
        if path:
            pk = lab.uncabled_pc_port(self.pc_id, path)
            if pk:
                port = ConsoleServerPort.objects.get(pk=pk)
                s["pc_port"] = sel(port, f"{self.pc_name} / {port.name}")
                self.note(Message(INFO, f"Reuses the PC's console server port {port.name}, which has this path."),
                          f"{kind}_info")
                return
        if ConsoleServerPort.objects.filter(device_id=self.pc_id, name=s["pc_port_name"]).exists():
            self.err(f"{kind}_port", f"{self.pc_name} already has a port named {s['pc_port_name']}; "
                     "free or rename it in NetBox first.")

    def clean_uart_section(self, cd, s):
        choice = cd.get("uart_path") or ""
        typed = self.uart_options is None or choice == TYPED
        path = (cd.get("uart_path_typed") if typed else choice) or ""
        path = path.strip()
        s.update(path=path, typed=typed)
        if not typed:
            option = self.uart_options.get(path)
            if option is None:
                return self.err("uart_path", "Pick the board's serial adapter, or choose to type its path.")
            if option.disabled:
                return self.err("uart_path", f"That adapter is {option.note}; pick another.")
        else:
            problems = check_serial_path(path)
            if problems:
                return self.note_all(problems, "uart_path_typed")
            owner = lab.netbox_serial_paths().get(path)
            if owner and owner != self.board_name:
                return self.err("uart_path_typed", f"This path is already cabled to {owner} in NetBox.")
        self.pc_port_section("uart", s, path)

    def clean_jtag_section(self, cd, s):
        serial = (cd.get("jtag_serial") or "").strip()
        s["serial"] = serial
        if self.jtag_options is not None and serial:
            option = self.jtag_options.get(serial)
            if option is None:
                return self.err("jtag_serial", "Pick a cable from the list.")
            if option.disabled:
                return self.err("jtag_serial", f"That cable is {option.note}; pick another.")
        elif serial:
            owner = lab.netbox_jtag_serials().get(serial)
            if owner and owner != self.board_name:
                return self.err("jtag_serial", f"This cable is already used by {owner} in NetBox.")
        self.pc_port_section("jtag", s)

    def clean_sd_section(self, cd, s):
        value = cd.get("sd_mux") or ""
        s.update(mux=None, mux_dut=None, new_mux=None, mux_serial="")
        if not value:
            return self.err("sd_mux", "Pick the SD mux.")
        if self.sd_options is not None and value != NEW_MUX:
            option = self.sd_options.get(value)
            if option is None:
                return self.err("sd_mux", "Pick an SD mux from the list.")
            if option.disabled:
                return self.err("sd_mux", f"That mux is {option.note}; pick another.")
        elif value != NEW_MUX and value not in self.nb_muxes:
            return self.err("sd_mux", "Pick an SD mux from the list.")
        if value in self.nb_muxes:
            pk, dut_pk, owner = self.nb_muxes[value]
            name = self.mux_names[pk]
            if dut_pk is None:
                return self.err("sd_mux", f"SD mux {name} has no DUT interface in NetBox; add one first.")
            if owner and owner != self.board_name:
                return self.err("sd_mux", f"SD mux {name} is already cabled to {owner}.")
            s.update(mux={"id": pk, "label": name}, mux_dut={"id": dut_pk, "label": f"{name} / DUT"}, mux_serial=value)
            return
        name = (cd.get("sd_mux_name") or "").strip()
        self.name_problem("sd_mux_name", name, "SD mux")
        if name and name == ((self.out.get("power") or {}).get("plug") or {}).get("name"):
            self.err("sd_mux_name", "The new plug already uses this name; pick another.")
        dtype = cd.get("sd_mux_device_type")
        if not dtype:
            self.err("sd_mux_device_type", "Pick the new mux's device type.")
        if not lab.role_exists(MUX_ROLE):
            self.err("sd_mux", f"Device role '{MUX_ROLE}' does not exist in NetBox; an administrator must create it "
                     "before a new SD mux can be added.")
        if value != NEW_MUX:
            entry = next(m for m in self.scan.get("sdmuxes") or [] if m.get("serial") == value)
            serial, sdmux, from_scan = value, {"sdmux_path": entry.get("sg", ""),
                                               "boot_partition": partition(entry.get("disk", ""))}, True
        else:
            serial = (cd.get("sd_serial") or "").strip()
            sdmux = {"sdmux_path": (cd.get("sd_sdmux_path") or "").strip(),
                     "boot_partition": (cd.get("sd_boot_partition") or "").strip()}
            from_scan = False
            for field, val in (("sd_serial", serial), ("sd_sdmux_path", sdmux["sdmux_path"]),
                               ("sd_boot_partition", sdmux["boot_partition"])):
                if not val:
                    self.err(field, "Needed for a new SD mux.")
            if serial in self.nb_muxes:
                self.err("sd_serial", f"SD mux {self.mux_names[self.nb_muxes[serial][0]]} already has this serial; "
                         "pick it from the list.")
        if dtype:
            s["new_mux"] = {"name": name, "device_type": sel(dtype), "serial": serial, "sdmux": sdmux,
                            "from_scan": from_scan}

    def clean_ethernet_section(self, cd, s):
        address = (cd.get("ethernet_address") or "").strip()
        s.update(address=address, ip=None)
        if not address:
            return self.err("ethernet_address", "Type the board's IP address with prefix length.")
        status = lab.ip_status(address)
        exists_unassigned = bool(status["existing_id"]) and not status["assigned_to"]
        problems = check_ip(address, assigned_to=status["assigned_to"], exists_unassigned=exists_unassigned,
                            in_prefix=status["in_prefix"])
        self.note_all(problems, "ethernet_address")
        if exists_unassigned and not any(m.level == ERROR for m in problems):
            ip = IPAddress.objects.restrict(self.user, "view").filter(pk=status["existing_id"]).first()
            if ip is None:
                return self.err("ethernet_address", f"{address} exists in NetBox but you cannot view it.")
            if "ipam.change_ipaddress" in lab.missing_permissions(
                self.user, new_pc=False, new_plug=False, new_mux=False, reuse_ip=True
            ):
                return self.err("ethernet_address", f"{address} is already in NetBox; assigning it to the board "
                                "needs the ipam.change_ipaddress permission, which you do not have.")
            s["ip"] = sel(ip, str(ip.address))
            s["address"] = str(ip.address)

    def to_draft(self):
        return self.out

    # -- template helpers ----------------------------------------------------------------

    @property
    def general_messages(self):
        """Only messages not tied to a section; sections show their own."""
        return [m for f, m in self.notes if f is None]

    def sections(self):
        out = []
        for kind in self.kinds + self.optional:
            names = [n for n in self.fields if n.split("_")[0] == kind]
            out.append({
                "kind": kind,
                "title": TITLES[kind],
                "optional": kind in self.optional,
                "fields": {n: self[n] for n in names},
                "messages": [m for f, m in self.notes if f and f.split("_")[0] == kind and m.level != ERROR],
            })
        return out

    @property
    def power_type_keys(self):
        return [t["key"] for t in getattr(self, "power_types", [])]

    def plug_types(self):
        return [dict(t, bound=[self[n] for n in t["fields"]]) for t in self.power_types]
