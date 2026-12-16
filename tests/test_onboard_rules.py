import pytest
from datetime import datetime, timedelta

from netbox_dut.onboard.rules import (
    DEFAULT_PORT,
    TEMPLATE_VAR_HINTS,
    Message,
    PortInfo,
    blocking,
    check_board_name,
    check_ip,
    check_pc_name,
    check_serial_path,
    jtag_options,
    ports_of_kind,
    scan_age,
    sdmux_options,
    serial_options,
    setup_fit,
    template_var_keys,
)


def _name(name, **kw):
    args = dict(taken=False, place_exists=False, adoption_url=None)
    args.update(kw)
    return check_board_name(name, **args)


def _levels(msgs):
    return [m.level for m in msgs]


def _keys(msgs):
    return [m.key for m in msgs]


def test_board_name_taken_is_error():
    assert "error" in _levels(_name("zcu102", taken=True))


def test_board_name_pattern():
    assert "error" in _levels(_name("zcu 102"))
    assert "error" in _levels(_name(""))
    assert "error" not in _levels(_name("zcu102-ad9081-b"))


def test_board_name_uppercase_is_info():
    msgs = _name("ZCU102")
    assert "error" not in _levels(msgs)
    assert "info" in _levels(msgs)


def test_place_exists_is_warning_with_key():
    msgs = _name("zcu102", place_exists=True)
    assert [(m.level, m.key) for m in msgs if m.key == "place_exists"] == [
        ("warning", "place_exists")
    ]


def test_coordinator_unknown_is_info():
    msgs = _name("zcu102", place_exists=None)
    assert any(m.level == "info" and "coordinator" in m.text for m in msgs)
    assert "warning" not in _levels(msgs)


def test_adoption_warning_links():
    msgs = _name("zcu102", place_exists=True, adoption_url="http://x/adopt")
    adopt = [m for m in msgs if m.key == "adoption"]
    assert adopt and adopt[0].level == "warning" and adopt[0].link == "http://x/adopt"


def test_adoption_warning_without_place_check():
    for pe in (None, False):
        msgs = _name("zcu102", place_exists=pe, adoption_url="http://x/adopt")
        adopt = [m for m in msgs if m.key == "adoption"]
        assert (
            adopt
            and adopt[0].link == "http://x/adopt"
            and "apply that proposal" in adopt[0].text
        )


def test_pc_name_equal_to_board_is_error():
    assert "error" in _levels(check_pc_name("zcu102", taken=False, board_name="zcu102"))
    assert check_pc_name("lab-pc", taken=False, board_name="zcu102") == []
    assert "error" in _levels(check_pc_name("lab-pc", taken=True, board_name="zcu102"))


def test_serial_path_ttyusb_error():
    for p in ("/dev/ttyUSB0", "/dev/ttyACM1"):
        msgs = check_serial_path(p)
        assert msgs[0].level == "error"
        assert (
            msgs[0].text
            == "these numbers change across reboots; use the /dev/serial/by-id/ path"
        )


def test_serial_path_by_id_ok():
    assert check_serial_path("/dev/serial/by-id/usb-FTDI_X-if00-port0") == []


def test_serial_path_other_dev_error():
    assert _levels(check_serial_path("/dev/tty0")) == ["error"]
    assert _levels(check_serial_path("")) == ["error"]


def test_check_ip_requires_prefix_length():
    msgs = check_ip(
        "192.0.2.87", assigned_to=None, exists_unassigned=False, in_prefix=True
    )
    assert _levels(msgs) == ["error"] and "prefix" in msgs[0].text
    assert _levels(
        check_ip(
            "nonsense/24", assigned_to=None, exists_unassigned=False, in_prefix=True
        )
    ) == ["error"]


def test_ip_assigned_elsewhere_error_names_object():
    msgs = check_ip(
        "192.0.2.87/24",
        assigned_to="other-board eth0",
        exists_unassigned=False,
        in_prefix=True,
    )
    assert msgs[0].level == "error" and "other-board eth0" in msgs[0].text


def test_ip_existing_unassigned_is_info():
    msgs = check_ip(
        "192.0.2.87/24", assigned_to=None, exists_unassigned=True, in_prefix=True
    )
    assert _levels(msgs) == ["info"]


def test_ip_outside_prefixes_warning():
    msgs = check_ip(
        "192.0.2.87/24", assigned_to=None, exists_unassigned=False, in_prefix=False
    )
    assert [(m.level, m.key) for m in msgs] == [("warning", "no_prefix")]


def test_scan_age_stale_after_one_hour():
    now = datetime(2026, 1, 1, 12, 0)
    assert scan_age(now - timedelta(minutes=59), now) == []
    msgs = scan_age(now - timedelta(minutes=61), now)
    assert [(m.level, m.key) for m in msgs] == [("warning", "stale_scan")]


def test_scan_age_none_is_warning():
    msgs = scan_age(None, datetime(2026, 1, 1))
    assert msgs and msgs[0].level == "warning"


def test_ports_of_kind_multiple_console_ports():
    ports = [
        PortInfo("UART0", "consoleport"),
        PortInfo("UART1", "consoleport"),
        PortInfo("Console", "consoleport"),
        PortInfo("JTAG", "consoleport"),
        PortInfo("Power 1", "powerport"),
        PortInfo("SD", "interface"),
        PortInfo("eth0", "interface"),
    ]
    assert [p.name for p in ports_of_kind(ports, "uart")] == [
        "UART0",
        "UART1",
        "Console",
    ]
    assert [p.name for p in ports_of_kind(ports, "jtag")] == ["JTAG"]
    assert [p.name for p in ports_of_kind(ports, "power")] == ["Power 1"]
    assert [p.name for p in ports_of_kind(ports, "sd")] == ["SD"]
    assert [p.name for p in ports_of_kind(ports, "ethernet")] == ["eth0"]
    assert DEFAULT_PORT["uart"] == ("UART", "consoleport")


def _hw(**kw):
    hw = {"serial": [], "jtag": [], "sdmuxes": [], "vivado": []}
    hw.update(kw)
    return hw


def _ser(link, used_by=""):
    return {
        "link": link,
        "tty": "/dev/ttyUSB0",
        "adapter": "FTDI",
        "serial": "X",
        "used_by": used_by,
    }


def test_serial_option_used_by_other_board_disabled():
    hw = _hw(
        serial=[
            _ser("/dev/serial/by-id/a", "/etc/labgrid/zcu102.yaml"),
            _ser("/dev/serial/by-id/b"),
        ]
    )
    opts = serial_options(hw, board="vcu118", netbox_paths={})
    assert [(o.value, o.disabled) for o in opts] == [
        ("/dev/serial/by-id/a", True),
        ("/dev/serial/by-id/b", False),
    ]
    assert "used by /etc/labgrid/zcu102.yaml" in opts[0].note
    assert opts[1].note == "unused"


def test_scan_option_used_by_same_board_is_free():
    hw = _hw(serial=[_ser("/dev/serial/by-id/a", "/etc/labgrid/zcu102.yaml")])
    opts = serial_options(hw, board="zcu102", netbox_paths={})
    assert opts[0].disabled is False


def test_serial_option_in_netbox_for_other_board_disabled():
    hw = _hw(serial=[_ser("/dev/serial/by-id/a")])
    assert serial_options(hw, board="b", netbox_paths={"/dev/serial/by-id/a": "other"})[
        0
    ].disabled
    assert not serial_options(
        hw, board="other", netbox_paths={"/dev/serial/by-id/a": "other"}
    )[0].disabled


def _cables():
    return [
        {"name": "Digilent", "usb_id": "1:2", "serial": "S1"},
        {"name": "X", "usb_id": "1:3", "serial": "S2"},
    ]


def test_jtag_netbox_disables_only_named_cable():
    opts = jtag_options(
        _hw(jtag=_cables()), board="zcu102", netbox_jtag={"S1": "other", "S2": "zcu102"}
    )
    assert [(o.value, o.disabled, o.note) for o in opts] == [
        ("S1", True, "used by other"),
        ("S2", False, "unused"),
    ]
    assert jtag_options({}, board="x", netbox_jtag={}) == []


def test_jtag_users_list_all_claimed_is_soft_note():
    hw = _hw(jtag=_cables(), jtag_users=["/etc/labgrid/a.yaml", "/etc/labgrid/b.yaml"])
    opts = jtag_options(hw, board="zcu102", netbox_jtag={"S1": "other"})
    assert [o.disabled for o in opts] == [True, False]
    assert opts[1].note == "may be in use by /etc/labgrid/a.yaml, /etc/labgrid/b.yaml"
    hw["jtag_users"] = [
        "/etc/labgrid/a.yaml"
    ]  # fewer users than cables: not all claimed
    assert jtag_options(hw, board="zcu102", netbox_jtag={})[0].note == "unused"
    hw["jtag_users"] = ["/etc/labgrid/zcu102.yaml", "/etc/labgrid/b.yaml"]
    assert jtag_options(hw, board="zcu102", netbox_jtag={})[0].note.startswith(
        "may be in use by /etc/labgrid/b"
    )


def test_sdmux_options():
    hw = _hw(
        sdmuxes=[
            {"serial": "M1", "sg": "", "disk": "", "used_by": ""},
            {"serial": "M2", "sg": "", "disk": "", "used_by": "other"},
            {"serial": "M3", "sg": "", "disk": "", "used_by": ""},
        ]
    )
    opts = sdmux_options(hw, board="zcu102", netbox_muxes={"M3": "someone"})
    assert [(o.value, o.disabled) for o in opts] == [
        ("M1", False),
        ("M2", True),
        ("M3", True),
    ]


def test_blocking_requires_ack_for_warnings():
    w = Message("warning", "w", key="k")
    assert blocking([w], []) is True
    assert blocking([w], ["k"]) is False
    assert blocking([Message("info", "i")], []) is False
    assert blocking([Message("error", "e", key="k")], ["k"]) is True


def test_template_var_hints_exact():
    assert TEMPLATE_VAR_HINTS == {
        "root_target": (
            "1",
            "JTAG target number of the ARM core cluster; 1 on ZynqMP boards",
        ),
        "microblaze_target": (
            "",
            "JTAG target of the MicroBlaze, only for designs that have one",
        ),
    }


def test_template_var_keys():
    assert template_var_keys([], {"a": "1"}) == ["a"]
    assert template_var_keys(["jtag"], {"a": "1"}) == [
        "a",
        "root_target",
        "microblaze_target",
    ]
    assert template_var_keys(["jtag"], {"root_target": "1"}) == [
        "root_target",
        "microblaze_target",
    ]


def test_setup_fit_missing_jtag():
    ok, reason = setup_fit(["jtag", "vivado"], _hw(vivado=[{"path": "p", "xsdb": "x"}]))
    assert ok is False and "jtag" in reason
    assert (
        setup_fit(
            ["jtag", "sdmux"], _hw(jtag=[{"serial": "s"}], sdmuxes=[{"serial": "m"}])
        )[0]
        is True
    )


def test_setup_fit_no_scan_is_none():
    ok, reason = setup_fit(["jtag"], None)
    assert ok is None and "can't check" in reason


@pytest.mark.parametrize(
    ("used_by", "board", "disabled"),
    [
        ("/etc/labgrid/zcu102.yaml", "zcu102", False),
        ("/etc/labgrid/exporters/zcu102-ad9081-b/resources.yaml", "zcu102-ad9081-b", False),
        ("/etc/labgrid/exporters/ZCU102-AD9081-B/resources.yaml", "zcu102-ad9081-b", False),
        # a longer board name that merely contains this one is another board's config
        ("/etc/labgrid/zcu102-ad9081-b.yaml", "zcu102", True),
        ("/etc/labgrid/exporters/zcu102-ad9081-b/resources.yaml", "zcu102", True),
        ("/etc/labgrid/exporters/zcu102-ad9081-b/resources.yaml", "ad9081", True),
    ],
)
def test_used_by_matches_the_board_name_exactly(used_by, board, disabled):
    hw = _hw(serial=[_ser("/dev/serial/by-id/a", used_by)])
    assert serial_options(hw, board=board, netbox_paths={})[0].disabled is disabled
