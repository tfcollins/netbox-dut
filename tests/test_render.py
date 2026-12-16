import re
import xml.etree.ElementTree as ET

from netbox_dut.graph import Dut, End, Link, build
from netbox_dut.render import render


def svg_of(dut, links):
    return render(build(dut, links))


def test_svg_parses_and_has_links_to_netbox_objects(dut, links):
    s = svg_of(dut, links)
    ET.fromstring(s)  # well-formed
    for url in ("/dcim/devices/1/", "/dcim/devices/2/", "/pp/1/", "/if/20/", "/d/3/"):
        assert f'href="{url}"' in s
    for text in ("zcu102-ad9081", "lab-pc", "pdu-1", "sdmux-2", "switch", "via pp-1 1", "eth1", "Not connected"):
        assert text in s


def test_host_pc_drawn_once(dut, links):
    s = svg_of(dut, links)
    assert len(re.findall(r">lab-pc<", s)) == 1


def test_theme_colours_only_via_css(dut, links):
    s = svg_of(dut, links)
    # no fill/stroke presentation attributes - colours come from the theme-aware stylesheet
    assert not re.search(r'\s(fill|stroke)="', s)
    assert "--tblr-bg-surface" in s and "--tblr-body-color" in s


def test_cable_colour_used_for_its_edge(dut, links):
    assert "stroke: #aa1409" in svg_of(dut, links)


def test_long_names_are_truncated_with_tooltip():
    long = "x" * 120
    s = svg_of(Dut("b"), [Link("UART", "consoleport", far=[End(long, port="p")])])
    assert "…" in s and f"<title>{long}</title>" in s


def test_many_unconnected_ports_are_capped():
    links = [Link(f"eth{i}", "interface") for i in range(40)]
    s = render(build(Dut("sw"), links))
    assert "+28 more" in s


def test_empty_device_still_renders():
    ET.fromstring(render(build(Dut("lonely"), [])))


def test_inline_svg_scales_download_is_fixed_size(dut, links):
    d = build(dut, links)
    inline, download = render(d), render(d, inline=False)
    assert 'width="100%"' in inline and "height=" not in inline.split(">", 1)[0]
    head = download.split(">", 1)[0]
    assert re.search(r'width="\d+(\.\d+)?px"', head) and re.search(r'height="\d+(\.\d+)?px"', head)


def test_vertical_runs_never_overlap(dut, links):
    s = svg_of(dut, links)
    runs = [tuple(map(float, r)) for r in re.findall(r'd="M [\d.]+ ([\d.]+) H ([\d.]+) V ([\d.]+)', s)]
    spans = [(x, min(y1, y2), max(y1, y2)) for y1, x, y2 in runs]
    for i, (x, lo, hi) in enumerate(spans):
        for x2, lo2, hi2 in spans[i + 1:]:
            assert x != x2 or hi < lo2 or hi2 < lo, (spans)


def test_edge_label_is_cable_label_or_kind(dut, links):
    links[4].cable = "C-0042"
    s = svg_of(dut, links)
    assert ">C-0042<" in s and ">Power<" in s and ">#5<" not in s


def test_edge_status_dot_drawn(dut, links):
    s = render(build(dut, links), edge_status={("uart", "UART"): "drift"})
    assert 'class="dut-st dut-st-drift"' in s
    ET.fromstring(s)


def test_no_status_no_dots(dut, links):
    s = render(build(dut, links))
    assert 'class="dut-st ' not in s
