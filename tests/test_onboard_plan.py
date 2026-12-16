from netbox_dut.onboard.plan import Action, Ref, build_plan

PATH = "/dev/serial/by-id/usb-FTDI_X-if00-port0"


def sel(i, label):
    return {"id": i, "label": label}


def base_draft(**wiring):
    return {
        "v": 1,
        "board": {
            "name": "zcu102-ad9081-b",
            "device_type": sel(1, "ZCU102"),
            "role": "dut",
            "carrier": "ZCU102",
            "chip": "ZynqMP",
            "site": sel(2, "Lab"),
            "location": None,
            "rack": None,
            "runner_label": "",
        },
        "pc": {"mode": "existing", "device": sel(3, "lab-pc-4"), "name": "", "device_type": None, "site": None},
        "setup": {"setup": sel(4, "zynqmp-jtag"), "required": list(wiring), "template_vars": {"a": "1"}, "boot_files": {"bin": "x"}},
        "wiring": wiring,
    }


def by_key(plan):
    return {a.key: a for a in plan}


def uart(**kw):
    d = {"port": "UART", "create_port": False, "path": PATH, "pc_port": None, "pc_port_name": "zcu102-b-uart"}
    d.update(kw)
    return d


def test_existing_pc_free_outlet_scanned_uart():
    draft = base_draft(
        power={"port": "Power 1", "create_port": True, "mode": "outlet", "outlet": sel(9, "pdu-2 / 3"), "plug": None},
        uart=uart(),
    )
    plan = build_plan(draft)
    keys = by_key(plan)
    assert "pc" not in keys
    assert keys["cable:power"].args["b"] == Ref(model="dcim.poweroutlet", pk=9)
    assert keys["cable:power"].args["a"] == Ref(key="port:power")
    assert keys["pc_port:uart"].args["custom_fields"] == {"labgrid_serial_path": PATH}
    assert keys["pc_port:uart"].args["device"] == Ref(model="dcim.device", pk=3)
    assert keys["board_device"].args["custom_fields"] == {"carrier": "zcu102", "daughter_board": "zynqmp"}
    assert keys["board_device"].args["role"] == "dut"


def test_new_pc_new_plug_typed_path():
    draft = base_draft(
        power={
            "port": "Power 1",
            "create_port": True,
            "mode": "new",
            "outlet": None,
            "plug": {
                "name": "lab-plug-4",
                "device_type": sel(7, "HA plug"),
                "type": "homeassistant",
                "fields": {"entity_id": "switch.lab_plug_4"},
            },
        },
        uart=uart(),
    )
    draft["pc"] = {"mode": "new", "device": None, "name": "lab-pc-9", "device_type": sel(8, "Mini PC"), "site": sel(5, "Annex")}
    plan = build_plan(draft)
    keys = by_key(plan)
    assert keys["pc"].args["role"] == "labgrid-console-server"
    assert keys["pc"].args["site"] == Ref(model="dcim.site", pk=5)
    assert keys["plug"].args["role"] == "labgrid-power"
    assert keys["plug"].args["site"] == Ref(model="dcim.site", pk=2)
    assert keys["plug"].args["custom_fields"]["labgrid_power"] == {"type": "homeassistant", "entity_id": "switch.lab_plug_4"}
    assert keys["plug_outlet"].args["name"] == "1"
    assert keys["plug_outlet"].args["device"] == Ref(key="plug")
    assert keys["cable:power"].args["b"] == Ref(key="plug_outlet")
    assert keys["pc_port:uart"].args["device"] == Ref(key="pc")
    assert [a.key for a in plan].index("pc") == 0


def test_new_pc_site_falls_back_to_board_site():
    draft = base_draft(uart=uart())
    draft["pc"] = {"mode": "new", "device": None, "name": "p", "device_type": sel(8, "Mini PC"), "site": None}
    assert by_key(build_plan(draft))["pc"].args["site"] == Ref(model="dcim.site", pk=2)


def test_sd_existing_vs_new_mux():
    sd = {"port": "SD", "create_port": False, "mux": sel(6, "mux-1"), "mux_dut": sel(11, "mux-1 / DUT"), "new_mux": None}
    keys = by_key(build_plan(base_draft(sd=sd)))
    assert keys["cable:sd"].args["b"] == Ref(model="dcim.interface", pk=11)
    assert "mux" not in keys

    new = {
        "name": "mux-2",
        "device_type": sel(12, "USB-SD-Mux"),
        "serial": "000000000123",
        "sdmux": {"id": "x"},
    }
    sd = {"port": "SD", "create_port": False, "mux": None, "mux_dut": None, "new_mux": new}
    plan = build_plan(base_draft(sd=sd))
    keys = by_key(plan)
    assert keys["mux"].args["serial"] == "000000000123"
    assert keys["mux"].args["role"] == "labgrid-sd-mux"
    assert keys["mux"].args["custom_fields"] == {"labgrid_sdmux": {"id": "x"}}
    assert keys["mux_dut"].args["name"] == "DUT"
    assert keys["mux_dut"].args["model"] == "dcim.interface"
    assert keys["cable:sd"].args["b"] == Ref(key="mux_dut")


def eth(ip):
    return {"port": "eth0", "create_port": False, "address": "192.0.2.87/22", "ip": ip}


def test_ip_reuse():
    keys = by_key(build_plan(base_draft(ethernet=eth(sel(21, "192.0.2.87/22")))))
    assert keys["ip"].args["existing"] == Ref(model="ipam.ipaddress", pk=21)
    keys = by_key(build_plan(base_draft(ethernet=eth(None))))
    assert keys["ip"].args["existing"] is None
    assert keys["ip"].args["address"] == "192.0.2.87/22"
    assert keys["ip"].args["interface"] == Ref(key="port:ethernet")
    assert keys["ip"].args["primary_of"] == Ref(key="board_device")


def test_board_action_last_and_points_at_pc():
    plan = build_plan(base_draft(uart=uart(), ethernet=eth(None)))
    last = plan[-1]
    assert last.key == "board" and last.op == "board"
    assert last.args["exporter_host"] == Ref(model="dcim.device", pk=3)
    assert last.args["setup"] == Ref(model="netbox_dut.setup", pk=4)
    assert last.args["template_vars"] == {"a": "1"}
    assert plan[-2].key == "ip"
    draft = base_draft(uart=uart())
    draft["pc"] = {"mode": "new", "device": None, "name": "p", "device_type": sel(8, "Mini PC"), "site": None}
    assert build_plan(draft)[-1].args["exporter_host"] == Ref(key="pc")


def test_texts_are_plain_language():
    draft = base_draft(uart=uart(), ethernet=eth(None))
    draft["board"]["name"] = "zcu102-ad9081-b"
    plan = build_plan(draft)
    texts = {a.key: a.text for a in plan}
    assert texts["board_device"] == "Create device **zcu102-ad9081-b** (ZCU102) at Lab"
    assert texts["pc_port:uart"] == f"Add console server port **zcu102-b-uart** to **lab-pc-4**, path `{PATH}`"
    assert texts["cable:uart"] == "Cable **zcu102-ad9081-b / UART** ↔ **lab-pc-4 / zcu102-b-uart**"
    assert texts["ip"] == "Assign **192.0.2.87/22** to **zcu102-ad9081-b / eth0** as its primary IP"
    assert texts["board"] == "Create Board record: setup **zynqmp-jtag**, exporter host **lab-pc-4**, state Onboarding"


def test_reused_pc_port_not_created():
    keys = by_key(build_plan(base_draft(uart=uart(pc_port=sel(30, "lab-pc-4 / old-uart")))))
    assert "pc_port:uart" not in keys
    assert keys["cable:uart"].args["b"] == Ref(model="dcim.consoleserverport", pk=30)


def test_jtag_serial_in_serial_path_and_description():
    # the exporter config matches the cable on labgrid_serial_path; before 0.3.2 the wizard
    # kept the serial only in the description and every board needed the field set by hand
    jtag = {"port": "JTAG", "create_port": True, "serial": "210299A", "pc_port": None, "pc_port_name": "z-jtag"}
    keys = by_key(build_plan(base_draft(jtag=jtag)))
    assert keys["pc_port:jtag"].args["custom_fields"] == {"labgrid_serial_path": "210299A"}
    assert keys["pc_port:jtag"].args["description"] == "210299A"
    assert keys["port:jtag"].args["create"] is True
    assert keys["port:jtag"].args["model"] == "dcim.consoleport"


def test_only_required_kinds_planned():
    plan = build_plan(base_draft(uart=uart()))
    assert [a.key for a in plan] == ["board_device", "port:uart", "pc_port:uart", "cable:uart", "board"]
    assert all(isinstance(a, Action) for a in plan)


def test_runner_label_included_when_set():
    draft = base_draft(uart=uart())
    draft["board"]["runner_label"] = "zcu102-x"
    assert by_key(build_plan(draft))["board_device"].args["custom_fields"]["runner_label"] == "zcu102-x"


def _plug(type_key, fields):
    return {
        "port": "Power 1",
        "create_port": True,
        "mode": "new",
        "outlet": None,
        "plug": {"name": "zcu102-ad9081-b-power", "device_type": sel(7, "PDU"), "type": type_key, "fields": fields},
    }


def test_new_apc_plug_outlet_named_after_the_outlet_answer():
    keys = by_key(build_plan(base_draft(power=_plug("apc", {"address": "pdu1", "outlet": 5}))))
    # agent render reads the outlet from the NetBox outlet name, so it must be "5", and
    # labgrid_power holds only the device fields
    assert keys["plug"].args["custom_fields"]["labgrid_power"] == {"type": "apc", "address": "pdu1"}
    assert keys["plug_outlet"].args["name"] == "5"
    assert "**5**" in keys["plug_outlet"].text
    # Review shows the plug's power type and settings (no secrets exist: only env var names)
    assert keys["plug"].text.endswith("power type apc, outlet 5, address pdu1")


def test_new_sispm_plug_default_outlet_zero():
    keys = by_key(build_plan(base_draft(power=_plug("sispm", {"match": "pci-0000:00:14.0-usb-0:2", "index": 0}))))
    assert keys["plug_outlet"].args["name"] == "0"
    assert keys["plug"].args["custom_fields"]["labgrid_power"] == {"type": "sispm", "match": "pci-0000:00:14.0-usb-0:2"}


def test_new_plug_without_outlet_field_keeps_outlet_one():
    keys = by_key(build_plan(base_draft(power=_plug("homeassistant", {"entity_id": "switch.x"}))))
    assert keys["plug_outlet"].args["name"] == "1"
    assert keys["plug"].text.endswith("power type homeassistant, outlet 1, entity_id switch.x")


def test_new_plug_uses_its_device_types_outlet():
    power = _plug("kasa", {"host": "strip1", "outlets": "2"})
    power["plug"].update(outlet="2", outlet_from_type=True)
    keys = by_key(build_plan(base_draft(power=power)))
    out = keys["plug_outlet"]
    assert out.args["name"] == "2"
    assert out.args["create"] is False  # never added: the device type made it
    assert out.args["plug_outlet"] == "type"
    assert out.text == "Use outlet **2** of the new plug **zcu102-ad9081-b-power** (from its device type)"
    assert keys["cable:power"].args["b"] == Ref(key="plug_outlet")


def test_new_plug_without_templates_adds_its_outlet():
    power = _plug("apc", {"address": "pdu1", "outlet": 5})
    power["plug"].update(outlet="5", outlet_from_type=False)
    out = by_key(build_plan(base_draft(power=power)))["plug_outlet"]
    assert (out.args["name"], out.args["create"], out.args["plug_outlet"]) == ("5", True, "add")
    assert out.text == "Add outlet **5** to **zcu102-ad9081-b-power**"


def test_jtag_without_serial_sets_no_custom_field():
    jtag = {"port": "JTAG", "create_port": True, "serial": "", "pc_port": None, "pc_port_name": "z-jtag"}
    keys = by_key(build_plan(base_draft(jtag=jtag)))
    assert keys["pc_port:jtag"].args["custom_fields"] == {}
