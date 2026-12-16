from netbox_dut.graph import (
    ETHERNET, HOST, JTAG, LOGICAL, MARKED, PARTIAL, POWER, SD, UART,
    Dut, End, Link, build, classify,
)


def test_classify_follows_labgrid_naming():
    assert classify(Link("power", "powerport")) == POWER
    assert classify(Link("UART", "consoleport")) == UART
    assert classify(Link("console0", "consoleport")) == UART
    assert classify(Link("JTAG", "consoleport")) == JTAG
    assert classify(Link("jtag-hs3", "consoleport")) == JTAG
    assert classify(Link("SD", "interface")) == SD
    assert classify(Link("card", "interface", far=[End("m", role="labgrid-sd-mux")])) == SD
    assert classify(Link("eth0", "interface")) == ETHERNET


def test_host_pc_is_one_node_with_uart_and_jtag_edges(dut, links):
    d = build(dut, links)
    hosts = [p for p in d.peers if p.name == "lab-pc"]
    assert len(hosts) == 1
    assert [e.kind for e in hosts[0].edges] == [UART, JTAG]
    assert hosts[0].edges[0].detail == "/dev/serial/by-id/usb-FTDI-if00"
    assert hosts[0].side == "right"


def test_power_and_sd_on_the_left_network_on_the_right(dut, links):
    d = build(dut, links)
    assert [p.name for p in d.left] == ["pdu-1", "sdmux-2"]
    assert [p.name for p in d.right] == ["lab-pc", "switch"]


def test_patch_panel_is_via_and_far_end_is_the_switch(dut, links):
    d = build(dut, links)
    (edge,) = next(p for p in d.peers if p.name == "switch").edges
    assert edge.far_port == "Gi0/12" and edge.via_text == "pp-1 1, pp-1 rear"
    assert edge.cable_color == "aa1409"


def test_unconnected_ports_are_kept_not_drawn(dut, links):
    d = build(dut, links)
    assert [l.port for l in d.unconnected] == ["eth1"]
    assert all(e.dut_port != "eth1" for _, e in d.edges)


def test_path_ending_at_patch_panel_is_partial_on_the_panel():
    d = build(Dut("b"), [Link("eth0", "interface", via=[End("pp-1", port="3")])])
    (peer,) = d.peers
    assert peer.name == "pp-1" and peer.edges[0].state == PARTIAL and peer.edges[0].far_port == "3"
    assert peer.edges[0].via == []


def test_mark_connected_without_cable():
    d = build(Dut("b"), [Link("power", "powerport", mark_connected=True)])
    (peer,) = d.peers
    assert peer.edges[0].state == MARKED and d.unconnected == []


def test_exporter_host_is_logical_when_no_console_cable(dut):
    d = build(dut, [Link("power", "powerport", far=[End("pdu", port="1")])])
    host = d.right[0]
    assert host.name == "labgrid@192.0.2.41" and host.logical and host.edges[0].kind == HOST
    assert host.edges[0].state == LOGICAL


def test_no_logical_host_when_console_cabled(dut, links):
    assert not any(p.logical for p in build(dut, links).peers)


def test_dut_fields_skip_empty(dut):
    assert dut.fields() == [("Type", "ZCU102"), ("Carrier", "zcu102"), ("Exporter", "labgrid@192.0.2.41")]
