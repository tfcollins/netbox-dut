from pathlib import Path

import pytest

from netbox_dut.onboard.power import (
    SINGLE_OUTLET,
    existing_outlet_problem,
    existing_outlet_warning,
    labgrid_power_value,
    load_power_types,
    outlet_answer,
    outlet_field,
    plug_outlet_name,
    plug_outlet_problem,
    plug_outlet_warning,
    required_env,
)

ROOT = Path(__file__).parent.parent
CONTRACT = ROOT / "tests" / "contract" / "power_types_v1.json"
DATA = ROOT / "netbox_dut" / "data" / "power_types.json"


def test_data_matches_contract():
    assert DATA.read_bytes() == CONTRACT.read_bytes()


def test_homeassistant_fields_and_env():
    info = load_power_types()["homeassistant"]
    assert any(f.param == "entity_id" for f in info.fields)
    assert "HOMEASSISTANT_TOKEN" in info.env
    assert "HOMEASSISTANT_TOKEN" in required_env("homeassistant")


def test_labgrid_power_value():
    assert labgrid_power_value("vesync", {"outlet_names": "Bench A"}) == {
        "type": "vesync",
        "outlet_names": "Bench A",
    }


def test_labgrid_power_value_rejects_unknown_param():
    with pytest.raises(ValueError):
        labgrid_power_value("vesync", {"password": "x"})


def test_labgrid_power_value_drops_blank():
    value = labgrid_power_value("vesync", {"outlet_names": "  "})
    assert value == {"type": "vesync"}


def test_unknown_type():
    with pytest.raises(ValueError, match="unknown power type nope"):
        labgrid_power_value("nope", {})
    with pytest.raises(ValueError, match="unknown power type nope"):
        required_env("nope")


def test_choices_are_resolved_lists():
    for info in load_power_types().values():
        for f in info.fields:
            if f.choices is not None:
                assert not all(len(c) == 1 for c in f.choices), (info.key, f.param)
    model = next(f for f in load_power_types()["network-pdu"].fields if f.param == "model")
    assert model.choices and all(len(c) > 1 for c in model.choices)


def test_fields_carry_scope():
    apc = {f.param: f.scope for f in load_power_types()["apc"].fields}
    assert apc == {"address": "device", "outlet": "outlet"}
    assert outlet_field("apc").param == "outlet"
    assert outlet_field("vesync") is None  # outlet_names identifies the device: no outlet field
    for info in load_power_types().values():
        assert sum(f.scope == "outlet" for f in info.fields) <= 1
        assert all(f.scope in ("device", "outlet") for f in info.fields)


def test_labgrid_power_value_keeps_outlet_answer_out():
    # agent render reads the outlet from the NetBox outlet's name, never from labgrid_power
    assert labgrid_power_value("apc", {"address": "pdu1", "outlet": 5}) == {"type": "apc", "address": "pdu1"}


@pytest.mark.parametrize(
    ("key", "fields", "name"),
    [
        ("apc", {"address": "pdu1", "outlet": 5}, "5"),
        ("sispm", {"match": "pci-0", "index": 0}, "0"),  # the default 0, not "1"
        ("kasa", {"host": "plug1"}, SINGLE_OUTLET),  # blank: the whole plug
        ("sigrok", {"match": "pci-0", "driver": "korad"}, SINGLE_OUTLET),
        ("onewire", {"host": "ow", "path": "29.7D6913000000/PIO.0"}, "29.7D6913000000/PIO.0"),
        ("lxa-iobus", {"host": "h:8080", "node": "n", "pin": "OUT0"}, "OUT0"),
        ("ykush", {"serial": "Y1", "index": "2"}, "2"),
        ("homeassistant", {"entity_id": "switch.x"}, SINGLE_OUTLET),  # no outlet field
    ],
)
def test_plug_outlet_name_round_trips_through_outlet_answer(key, fields, name):
    assert plug_outlet_name(key, fields) == name
    field = outlet_field(key)
    if field is not None:
        value = fields.get(field.param)
        expected = "" if value is None else str(value)
        # what labgrid-plugins' client.outlet_answer reads back from a one-outlet plug
        assert outlet_answer(key, name, 1) == expected
        assert plug_outlet_problem(key, value) is None


@pytest.mark.parametrize(
    ("key", "outlet", "outlets", "value"),
    [  # labgrid-plugins tests/test_netbox_connections.py::test_outlet_answer_from_a_netbox_outlet
        ("apc", "4", 8, "4"),
        ("apc", "Outlet 4", 8, None),
        ("kasa", "2", 3, "2"),
        ("kasa", "1", 1, ""),
        ("sigrok", "CH1", 2, "CH1"),
        ("vesync", "1", 1, None),
    ],
)
def test_outlet_answer_mirrors_labgrid_plugins(key, outlet, outlets, value):
    assert outlet_answer(key, outlet, outlets) == value


@pytest.mark.parametrize(
    ("key", "value", "words"),
    [
        ("kasa", "2", "whole"),  # a one-outlet plug reads as the whole strip
        ("sigrok", "CH1", "default channel group, not CH1"),  # sigrok blank: the default channel group
        ("scpi", "1,2", "give one outlet, not a list (1, 2)"),
        ("apc", -1, "whole number"),
    ],
)
def test_plug_outlet_problem_refuses_what_does_not_round_trip(key, value, words):
    problem = plug_outlet_problem(key, value)
    assert problem and words in problem


@pytest.mark.parametrize(
    ("key", "value", "name", "problem"),
    [
        ("sispm", "", "0", None),  # blank: the type's default 0, not "1"
        ("hid-relay", None, "1", None),  # default 1
        ("kasa", "", SINGLE_OUTLET, None),  # default "": the whole plug
        ("apc", "", None, "Outlet number is needed: it names the plug's outlet in NetBox."),
        ("ykush", " ", None, "Port number (1-3) is needed: it names the plug's outlet in NetBox."),
    ],
)
def test_blank_outlet_answer_uses_the_default_or_is_needed(key, value, name, problem):
    assert plug_outlet_problem(key, value) == problem
    if name is not None:
        assert plug_outlet_name(key, {outlet_field(key).param: value}) == name


# -- the round trip with the plug's true outlet count (device type outlet templates) ---------------

FOUR = ("1", "2", "3", "4")
# complete labgrid_power values: an existing outlet is checked against its device's settings
FULL = {
    "apc": {"type": "apc", "address": "pdu"},
    "kasa": {"type": "kasa", "host": "k"},
    "tasmota": {"type": "tasmota", "host": "h", "avail_topic": "a"},
    "homeassistant": {"type": "homeassistant", "entity_id": "switch.x"},
    "vesync": {"type": "vesync", "outlet_names": "x"},
    "sigrok": {"type": "sigrok", "match": "m", "driver": "d"},
}


@pytest.mark.parametrize(
    ("key", "value", "templates", "name"),
    [
        ("apc", 5, (), "5"),  # no templates: one outlet named 5 is added
        ("apc", 5, ("1", "2", "3", "4", "5", "6", "7", "8"), "5"),  # the template outlet 5
        ("kasa", "2", FOUR, "2"),  # a 4-socket strip: socket 2
        ("kasa", "", (), SINGLE_OUTLET),  # no templates: one outlet, the whole plug
        ("kasa", "", ("AC",), "AC"),  # one template outlet: the whole plug, whatever its name
        ("sispm", "", (), "0"),  # blank: the default 0
        ("sispm", "", ("0", "1", "2", "3"), "0"),
        ("homeassistant", None, (), SINGLE_OUTLET),
        ("homeassistant", None, ("Outlet",), "Outlet"),  # its only outlet
    ],
)
def test_plug_outlet_round_trips_with_the_true_count(key, value, templates, name):
    field = outlet_field(key)
    values = {} if field is None else {field.param: value}
    assert plug_outlet_problem(key, value, templates) is None
    assert plug_outlet_name(key, values, templates) == name
    if templates:
        assert name in templates
    if field is not None:
        wanted = str(value) if value not in (None, "") else (field.default or "")
        assert outlet_answer(key, name, len(templates) or 1) == wanted


def test_blank_kasa_answer_refused_for_a_multi_outlet_type():
    assert plug_outlet_problem("kasa", "", FOUR) == (
        'This device type has 4 outlets (1, 2, 3, 4), so labgrid would read outlet "1" as socket 1, not the whole '
        "strip; give the socket."
    )


def test_kasa_socket_refused_without_templates():
    problem = plug_outlet_problem("kasa", "2", ())
    assert problem and "whole device, not 2" in problem


def test_answer_naming_no_template_lists_the_template_outlets():
    problem = plug_outlet_problem("apc", 5, FOUR, device_type="APC AP7900")
    assert problem == "APC AP7900 comes with outlets 1, 2, 3, 4; give the outlet answer that names one of them."
    # natural order: 2 before 10
    problem = plug_outlet_problem("apc", 5, ("10", "2", "1"), device_type="PDU")
    assert problem.startswith("PDU comes with outlets 1, 2, 10;")


def test_comma_list_refused_with_or_without_templates():
    for templates in ((), FOUR):
        problem = plug_outlet_problem("scpi", "1,2", templates)
        assert problem and "not a list (1, 2)" in problem


@pytest.mark.parametrize(
    ("key", "device", "outlet", "outlets", "problem"),
    [
        ("apc", "pdu-2", "4", 8, None),
        ("apc", "pdu-2", "Outlet 4", 8,
         'labgrid can\'t read outlet "Outlet 4" of pdu-2 as an APC outlet number; rename it to 4 in NetBox, '
         "or pick another outlet."),
        ("kasa", "strip-1", "2", 4, None),
        ("kasa", "plug-1", "1", 1, None),  # the whole plug
        ("tasmota", "plug-2", "1", 1, None),  # no outlet field: the device is the switch
    ],
)
def test_existing_outlet_problem(key, device, outlet, outlets, problem):
    found = existing_outlet_problem(key, device, outlet, outlets, settings=FULL[key])
    assert (found[1] if found else None) == problem
    if found:
        assert found[0]  # the short reason shown in the greyed dropdown option


@pytest.mark.parametrize(("key", "words"), [("", "no labgrid_power type"), ("bogus", "bogus")])
def test_existing_outlet_without_a_known_power_type_is_refused(key, words):
    note, message = existing_outlet_problem(key, "pdu-9", "1", 1, settings={"type": key} if key else {})
    assert words in note and words in message and "pick another outlet" in message


# -- devices labgrid switches as a whole (no outlet field, or a one-outlet kasa/sigrok) ------------


def test_whole_device_shared_with_a_cabled_board_is_refused():
    short, message = existing_outlet_problem("tasmota", "plug-2", "1", 3, cabled=("zcu102-a", "rpi-b", "zcu102-a"),
                                             settings=FULL["tasmota"])
    assert message == ("plug-2 is a Tasmota plug (MQTT), which switches the whole device, so power-cycling this "
                       "board would also cycle zcu102-a, rpi-b. Pick an outlet on another plug.")
    assert "zcu102-a" in short
    _, message = existing_outlet_problem("homeassistant", "ha-1", "2", 2, cabled=("b1",), settings=FULL["homeassistant"])
    assert message.startswith("ha-1 is a Home Assistant switch, which switches the whole device")


@pytest.mark.parametrize(
    ("key", "outlet", "outlets", "cabled"),
    [
        ("apc", "4", 8, ("other-board",)),  # per outlet: neighbours are not cycled
        ("kasa", "2", 4, ("other-board",)),  # a strip with its sockets in NetBox
        ("tasmota", "1", 1, ()),
    ],
)
def test_per_outlet_or_lone_switch_is_not_refused(key, outlet, outlets, cabled):
    assert existing_outlet_problem(key, "dev", outlet, outlets, cabled=cabled, settings=FULL[key]) is None


@pytest.mark.parametrize(
    ("key", "outlet", "outlets", "warning"),
    [
        ("tasmota", "1", 2, ("whole_device", "plug-2 switches as a whole; anything later plugged into its other "
                             "outlets will be cycled with this board.")),
        ("vesync", "1", 1, None),  # one outlet, one switch: nothing else to cycle
        ("kasa", "3", 1, ("one_outlet", "plug-2 has one outlet in NetBox, so labgrid switches the whole device, "
                          "not socket 3. If it is a strip, add its other outlets in NetBox first.")),
        ("kasa", "1", 1, None),  # the whole-plug form, as the wizard names it
        ("kasa", "3", 4, None),  # socket 3 of a strip NetBox knows
        ("apc", "4", 8, None),
        ("sigrok", "CH1", 1, None),  # not socket-like: no warning
        ("kasa", "AC", 1, None),  # a lone outlet named AC: no "not socket AC"
        ("sigrok", "2", 1, ("one_outlet", "plug-2 has one outlet in NetBox, so labgrid uses the default channel "
                            "group, not channel group 2. If the device has more, add its other outlets in NetBox "
                            "first.")),
    ],
)
def test_existing_outlet_warning(key, outlet, outlets, warning):
    assert existing_outlet_warning(key, "plug-2", outlet, outlets) == warning


# -- review fixes: leading zeros, incomplete settings, listed templates, per-type words ------------


@pytest.mark.parametrize(("outlet", "fixed"), [("010", "10"), ("08", "8"), ("00", "0")])
def test_existing_outlet_with_leading_zero_is_refused(outlet, fixed):
    # number-type templates render the answer unquoted, and YAML reads 010 as octal 8
    short, message = existing_outlet_problem("apc", "pdu-2", outlet, 8, settings={"type": "apc", "address": "p"})
    assert message == (f'labgrid would read outlet "{outlet}" as a different number; rename it to {fixed} in NetBox, '
                       "or pick another outlet.")
    assert short


@pytest.mark.parametrize("outlet", ["0", "10"])
def test_existing_outlet_plain_numbers_are_fine(outlet):
    assert existing_outlet_problem("sispm", "s", outlet, 4, settings={"type": "sispm", "match": "m"}) is None


def test_new_plug_templates_with_leading_zeros_cannot_be_chosen():
    problem = plug_outlet_problem("apc", 1, ("01", "02"), device_type="PDU-Z")
    assert problem == ("PDU-Z comes with outlets 01, 02, but labgrid would read those names as different numbers "
                       "(leading zeros), so none can be chosen; rename the device type's outlet templates in "
                       "NetBox (e.g. 01 to 1), or pick another device type.")
    problem = plug_outlet_problem("apc", 1, ("1", "02"), device_type="PDU-Z")
    assert problem is None
    assert plug_outlet_name("apc", {"outlet": 1}, ("1", "02")) == "1"
    problem = plug_outlet_problem("apc", 2, ("1", "02"), device_type="PDU-Z")
    assert problem == ("PDU-Z comes with outlets 1, 02; give the outlet answer that names one of them "
                       "(02 can't be chosen: labgrid would read it as a different number).")


def test_existing_outlet_with_incomplete_settings_is_refused():
    short, message = existing_outlet_problem("apc", "pdu-1", "4", 8, settings={"type": "apc"})
    assert message == ("pdu-1's labgrid power settings lack PDU hostname or IP; fill them in on the device in "
                       "NetBox, or pick another outlet.")
    assert "PDU hostname or IP" in short
    _, message = existing_outlet_problem("sigrok", "psu", "1", 1, settings={"type": "sigrok", "match": " "})
    assert message.startswith("psu's labgrid power settings lack udev ID_PATH of the USB device and sigrok driver, "
                              "e.g. korad-kaxxxxp; fill them in")
    # settings with a default may be left out
    assert existing_outlet_problem("tasmota", "t", "1", 1,
                                   settings={"type": "tasmota", "host": "h", "avail_topic": "a"}) is None


def test_lone_template_error_lists_it():
    problem = plug_outlet_problem("kasa", "2", ("AC",), device_type="Kasa HS103")
    assert "whole device, not 2" in problem and "Kasa HS103 comes with outlet AC." in problem


def test_not_a_number_error_lists_the_templates():
    problem = plug_outlet_problem("apc", -1, FOUR, device_type="APC AP7900")
    assert "whole number" in problem and "APC AP7900 comes with outlets 1, 2, 3, 4." in problem


def test_sigrok_blank_on_a_multi_outlet_type_says_default_channel_group():
    assert plug_outlet_problem("sigrok", "", ("1", "2")) == (
        'This device type has 2 outlets (1, 2), so labgrid would read outlet "1" as channel group 1, not the '
        "default channel group; give the channel group."
    )
    problem = plug_outlet_problem("sigrok", "CH1", ())
    assert "default channel group, not CH1" in problem and "whole device" not in problem


@pytest.mark.parametrize(
    ("key", "templates", "warning"),
    [
        ("tasmota", ("1", "2"), ("whole_device", "plug-9 switches as a whole; anything later plugged into its other "
                                 "outlets will be cycled with this board.")),
        ("tasmota", ("1",), None),
        ("tasmota", (), None),
        ("kasa", FOUR, None),  # per socket
    ],
)
def test_new_plug_of_a_whole_device_type_with_several_outlets_warns(key, templates, warning):
    assert plug_outlet_warning(key, "plug-9", templates) == warning


def _delay():
    return next(f for f in load_power_types()["homeassistant"].fields if f.param == "delay")


def test_homeassistant_delay_is_optional_float():
    f = _delay()
    assert (f.kind, f.default, f.scope) == ("float", "", "device")


@pytest.mark.parametrize("text,value", [("5", 5.0), ("2.5", 2.5), ("0", 0.0), (" 1e1 ", 10.0)])
def test_parse_float_accepts_non_negative_numbers(text, value):
    from netbox_dut.onboard.power import parse_field_value

    assert parse_field_value(_delay(), text) == value


@pytest.mark.parametrize("text", ["abc", "-1", "-0.5", "nan", "inf", "-inf", "1,5", "5s"])
def test_parse_float_rejects_bad_values(text):
    from netbox_dut.onboard.power import parse_field_value

    with pytest.raises(ValueError, match="number of 0 or more"):
        parse_field_value(_delay(), text)


def test_parse_int_and_text_kinds():
    from netbox_dut.onboard.power import parse_field_value

    ints = outlet_field("apc")
    assert parse_field_value(ints, "5") == 5
    with pytest.raises(ValueError, match="whole number"):
        parse_field_value(ints, "5.5")
    assert parse_field_value(next(f for f in load_power_types()["homeassistant"].fields if f.param == "entity_id"), "switch.x") == "switch.x"
