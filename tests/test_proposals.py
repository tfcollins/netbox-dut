"""Proposal op validation and secret redaction (pure, no Django)."""

from __future__ import annotations

import copy

from netbox_dut.proposals import redact, validate_ops


def test_redact_nested():
    data = {"a": {"password": "hunter2"}, "token": "t", "entity_id": "switch.x"}
    assert redact(data) == {
        "a": {"password": "<redacted>"},
        "token": "<redacted>",
        "entity_id": "switch.x",
    }


def test_redact_keeps_env_placeholders():
    data = {"url": '{{ env["HOMEASSISTANT_URL"] }}', "items": [{"api_key": "k", "n": 1}]}
    original = copy.deepcopy(data)
    out = redact(data)
    assert out["url"] == '{{ env["HOMEASSISTANT_URL"] }}'
    assert out["items"] == [{"api_key": "<redacted>", "n": 1}]
    assert data == original  # input not mutated


def test_redact_secret_keyed_env_placeholder_is_redacted():
    assert redact({"token": '{{ env["HA_TOKEN"] }}'}) == {"token": "<redacted>"}


def test_redact_leaves_scalars():
    assert redact("x") == "x"
    assert redact(3) == 3
    assert redact(None) is None


def test_validate_rejects_unknown_op():
    errs = validate_ops([{"op": "delete_everything"}])
    assert errs and "delete_everything" in errs[0]


def test_validate_rejects_field_outside_allowlist():
    errs = validate_ops(
        [{"op": "set_custom_field", "model": "dcim.device", "id": 1, "field": "name", "before": None, "after": "x"}]
    )
    assert errs
    errs = validate_ops(
        [{"op": "set_custom_field", "model": "dcim.site", "id": 1, "field": "carrier", "before": None, "after": "x"}]
    )
    assert errs


def test_validate_set_board_before_keys_must_match_fields():
    errs = validate_ops(
        [{"op": "set_board", "board": "bench1", "fields": {"state": "up", "setup": "s"}, "before": {"state": "down"}}]
    )
    assert errs
    errs = validate_ops([{"op": "set_board", "board": "bench1", "fields": {"bogus": 1}, "before": {"bogus": 0}}])
    assert errs


def test_validate_bad_ip():
    errs = validate_ops([{"op": "set_primary_ip", "id": 1, "before": None, "after": "not-an-ip"}])
    assert errs


def test_validate_accepts_each_op_shape():
    ops = [
        {"op": "set_board", "board": "bench1", "fields": {"state": "up"}, "before": {"state": "down"}},
        {"op": "set_custom_field", "model": "dcim.device", "id": 1, "field": "carrier", "before": None, "after": "zcu102"},
        {"op": "set_custom_field", "model": "dcim.consoleserverport", "id": 2, "field": "labgrid_serial_path", "before": None, "after": "/dev/ttyUSB0"},
        {"op": "set_primary_ip", "id": 1, "before": None, "after": "192.0.2.5/24"},
        {"op": "set_primary_ip", "id": 1, "before": "192.0.2.4/24", "after": "192.0.2.5"},
    ]
    assert validate_ops(ops) == []


def test_validate_primary_ip_after_must_be_string():
    for bad in (5, True, b"\n\n\n\n", None):
        errs = validate_ops([{"op": "set_primary_ip", "id": 1, "before": None, "after": bad}])
        assert errs, bad
