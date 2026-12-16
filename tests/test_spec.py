import json
from pathlib import Path

from netbox_dut.graph import Dut, End, Link
from netbox_dut.spec import BoardFields, SetupFields, build_spec, spec_hash

GOLDEN = Path(__file__).parent / "contract" / "board_spec_v1.json"


SERIAL = "/dev/serial/by-id/usb-Silicon_Labs_CP2108_Quad_USB_to_UART_Bridge_Controller_0A1B2C3D4E5F6A7B8C9D0E1F2A3B4C5-if00-port0"
BOOT_FILES = {
    "kuiper_release": "2023_R2_P1",
    "kuiper_bootbin": "release:zynqmp-zcu102-rev10-ad9081/m8_l4/BOOT.BIN",
    "kuiper_devicetree": "release:zynqmp-zcu102-rev10-ad9081/m8_l4/m8_l4_vcxo122p88/system.dtb",
    "kuiper_kernel": "release:zynqmp-common/Image",
}


def _full():
    """bench2-like: a ZCU102 + AD9081 on soc-sdmux, everything cabled and set (the golden board)."""
    dut = Dut(
        name="bench2",
        role="dut",
        device_type="ZCU102",
        primary_ip="192.0.2.157",
        custom_fields={"carrier": "zcu102", "daughter_board": "ad9081", "runner_label": "hw-bench"},
    )
    links = [
        Link("Power 1", "powerport",
             far=[End("pdu-homeassistant", port="Outlet 4", device_id=21, port_id=304, role="labgrid-power")],
             far_fields={"labgrid_power": {"type": "homeassistant", "entity_id": "switch.lab_outlet_4"},
                         "outlets": 8}),
        Link("Console", "consoleport",
             far=[End("console-pc", port="bench2-uart", device_id=22, port_id=412)],
             detail=SERIAL),
        Link("SD", "interface",
             far=[End("sdmux-bench2", port="DUT", device_id=23, port_id=518, role="labgrid-sd-mux")],
             far_fields={"labgrid_sdmux": {
                 "sdmux_path": "/dev/sg0",
                 "boot_partition": "/dev/disk/by-id/usb-LinuxAut_sdmux_HS-SD_MMC_000000001234-0:0-part1",
             }, "serial": "000000001234"}),
        Link("eth0", "interface", far=[End("lab-switch", port="Port 12", device_id=24, port_id=612)]),
    ]
    setup = SetupFields("soc-sdmux", "soc-sdmux", "BootFPGASoC", ["power", "uart", "sd", "ethernet"], {})
    board = BoardFields(
        setup=setup, exporter_host="bench2-host", state="active",
        extra_tags={"hdl-config": "m8_l4_vcxo122p88"},
        template_vars={},
        boot_files=dict(BOOT_FILES),
    )
    return dut, links, board


def _golden_spec():
    dut, links, board = _full()
    return build_spec(dut, links, board, device_id=42, location="lab")


def test_full_board_matches_golden():
    spec = _golden_spec()
    assert spec["missing"] == []
    assert GOLDEN.read_text() == json.dumps(spec, indent=2) + "\n"


def test_golden_hash_is_self_consistent():
    golden = json.loads(GOLDEN.read_text())
    assert golden["hash"] == spec_hash(golden)
    assert GOLDEN.read_text() == json.dumps(golden, indent=2) + "\n"


def test_sparse_prod_device():
    dut = Dut(name="bench2", role="dut", custom_fields={})
    links = [Link("Console", "consoleport", far=[End("console-pc", port="bench2-uart")])]
    spec = build_spec(dut, links, None, device_id=3, location=None)
    assert spec["missing"][:5] == ["board", "setup", "exporter_host", "carrier", "daughter_board"]
    assert spec["connections"]["uart"]["serial_path"] is None
    assert spec["connections"]["uart"]["port"] == "bench2-uart"
    assert spec["connections"]["uart"]["dut_port"] == "Console"
    assert spec["board_record"] is None
    assert spec["setup"] is None and spec["tags"] == {}
    assert "uart.serial_path" in spec["missing"]


def test_extra_tags_cannot_override_computed():
    dut = Dut(name="b", custom_fields={"carrier": "zcu102"})
    board = BoardFields(None, None, "active", {"carrier": "x", "hdl-config": "m8_l4"}, {}, {})
    spec = build_spec(dut, [], board, device_id=1, location=None)
    assert spec["tags"]["carrier"] == "zcu102"
    assert spec["tags"]["hdl-config"] == "m8_l4"


def test_spec_carries_managed():
    dut = Dut(name="b", custom_fields={})
    board = BoardFields(None, None, "active", managed=True)
    assert build_spec(dut, [], board, device_id=1, location=None)["managed"] is True
    assert build_spec(dut, [], None, device_id=1, location=None)["managed"] is False


def test_board_location_extra_tag_wins():
    dut = Dut(name="b", custom_fields={})
    board = BoardFields(None, None, "active", {"board-location": "bench1"})
    spec = build_spec(dut, [], board, device_id=1, location="Lab Bench")
    assert spec["tags"]["board-location"] == "bench1"
    plain = BoardFields(None, None, "active")
    assert build_spec(dut, [], plain, device_id=1, location="Lab Bench")["tags"]["board-location"] == "Lab Bench"


def test_hash_ignores_hash_field_and_key_order():
    a = {"x": 1, "y": {"b": 2, "a": 3}}
    b = {"y": {"a": 3, "b": 2}, "x": 1, "hash": "whatever"}
    assert spec_hash(a) == spec_hash(b)
    assert spec_hash(a).startswith("sha256:")
    assert spec_hash(a) != spec_hash({"x": 2, "y": {"b": 2, "a": 3}})


def test_required_ethernet_satisfied_by_ip():
    setup = SetupFields("s", "t", "soc", ["ethernet"], {})
    board = BoardFields(setup, "h", "active", {}, {}, {})
    without = build_spec(Dut(name="b"), [], board, device_id=1, location=None)
    assert "ethernet" in without["missing"]
    with_ip = build_spec(Dut(name="b", primary_ip="192.0.2.9"), [], board, device_id=1, location=None)
    assert "ethernet" not in with_ip["missing"]


def test_chip_from_daughter_board_not_device_type():
    dut = Dut(name="b", device_type="ZCU102", custom_fields={"daughter_board": "adrv9009"})
    assert build_spec(dut, [], None, device_id=1, location=None)["chip"] == "adrv9009"
    bare = Dut(name="b", device_type="ZCU102")
    spec = build_spec(bare, [], None, device_id=1, location=None)
    assert spec["chip"] is None and "daughter_board" in spec["missing"]
    assert spec["state"] is None


def test_boot_strategy_tag_prefers_setup():
    dut = Dut(name="b", custom_fields={"boot_strategy": "rpi"})
    setup = SetupFields("s", "t", "soc-sdmux", [], {})
    with_setup = build_spec(dut, [], BoardFields(setup, None, "active"), device_id=1, location=None)
    assert with_setup["tags"]["boot-strategy"] == "soc-sdmux"
    no_setup = build_spec(dut, [], BoardFields(None, None, "active"), device_id=1, location=None)
    assert no_setup["tags"]["boot-strategy"] == "rpi"


def test_connections_name_dut_port():
    dut, links, board = _full()
    links.append(Link("JTAG", "consoleport", far=[End("bench2-host", port="jtag0", device_id=25, port_id=402)]))
    conns = build_spec(dut, links, board, device_id=42, location="lab")["connections"]
    assert conns["power"][0]["dut_port"] == "Power 1"
    assert conns["power"][0]["outlets"] == 8
    assert conns["uart"]["dut_port"] == "Console"
    assert conns["jtag"]["dut_port"] == "JTAG"
    assert conns["sd"]["dut_port"] == "SD"
    assert conns["ethernet"][0] == {"dut_port": "eth0", "far": "lab-switch"}


def test_board_record_has_every_key():
    record = _golden_spec()["board_record"]
    assert record == {
        "setup": "soc-sdmux", "exporter_host": "bench2-host", "state": "active",
        "extra_tags": {"hdl-config": "m8_l4_vcxo122p88"}, "template_vars": {}, **BOOT_FILES,
    }
    bare = build_spec(Dut(name="b"), [], BoardFields(None, None, "unmanaged"), device_id=1, location=None)
    assert bare["board_record"] == {
        "setup": None, "exporter_host": None, "state": "unmanaged", "extra_tags": {}, "template_vars": {},
        "kuiper_release": "", "kuiper_bootbin": "", "kuiper_devicetree": "", "kuiper_kernel": "",
    }


def test_exporter_host_custom_field_is_not_the_exporter_host():
    dut = Dut(name="b", custom_fields={"exporter_host": "root@192.0.2.95"})
    spec = build_spec(dut, [], None, device_id=1, location=None)
    assert spec["exporter_host"] is None and "exporter_host" in spec["missing"]
