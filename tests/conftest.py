import pytest

from netbox_dut.graph import Dut, End, Link

HOST = End("lab-pc", "/dcim/devices/2/", "ttyUSB0", "/dcim/console-server-ports/7/", "labgrid-console-server")


@pytest.fixture
def dut():
    return Dut(
        name="zcu102-ad9081",
        url="/dcim/devices/1/",
        role="labgrid-target",
        device_type="ZCU102",
        custom_fields={"carrier": "zcu102", "exporter_host": "labgrid@192.0.2.41", "boot_strategy": ""},
    )


@pytest.fixture
def links():
    return [
        Link("power", "powerport", "/pp/1/", far=[End("pdu-1", "/d/3/", "3", "/po/3/", "labgrid-power")], cable="#5"),
        Link("UART", "consoleport", "/cp/1/", far=[HOST], detail="/dev/serial/by-id/usb-FTDI-if00"),
        Link("JTAG", "consoleport", "/cp/2/", far=[End("lab-pc", "/dcim/devices/2/", "ttyUSB1", "/csp/8/", "labgrid-console-server")]),
        Link("SD", "interface", "/if/1/", far=[End("sdmux-2", "/d/4/", "DUT", "/if/9/", "labgrid-sd-mux")]),
        Link(
            "eth0",
            "interface",
            "/if/2/",
            far=[End("switch", "/d/5/", "Gi0/12", "/if/20/")],
            via=[End("pp-1", "/d/6/", "1", "/fp/1/"), End("pp-1", "/d/6/", "rear", "/rp/1/")],
            cable_color="aa1409",
        ),
        Link("eth1", "interface", "/if/3/"),
    ]
