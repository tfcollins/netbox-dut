from netbox_dut.onboard.finish import can_mark_active, finish_items


def item(kind, status="pass", message="", name="x"):
    return {"kind": kind, "item": name, "status": status, "message": message}


def lvl(*items, status=None):
    st = status or ("pass" if all(i["status"] == "pass" for i in items) else "fail")
    return {"status": st, "items": list(items)}


def by_key(items):
    return {i.key: i for i in items}


def call(**kw):
    args = dict(board="b1", pc="pc1", pc_has_scan=False, level1=None, level2=None, has_chip=True)
    args.update(kw)
    return finish_items(**args)


def test_agent_item_first_and_open_without_scan():
    items = call()
    assert [i.key for i in items] == ["agent", "config", "place", "checks"]
    assert items[0].title == "Install the agent on pc1"
    assert items[0].done is False
    assert "pc1 sends its first scan" in items[0].detail


def test_agent_item_done_with_scan():
    assert call(pc_has_scan=True)[0].done is True


def test_config_done_only_when_all_config_items_pass():
    ok = lvl(item("config"), item("config", name="Res"))
    bad = lvl(item("config"), item("config", "fail", "missing", "Res"))
    assert by_key(call(level1=ok))["config"].done is True
    assert by_key(call(level1=bad))["config"].done is False


def test_config_not_done_without_config_items():
    assert by_key(call(level1=lvl(item("place"))))["config"].done is False
    assert by_key(call())["config"].done is False


def test_place_needs_tags_too():
    good = lvl(item("place"), item("tags"))
    bad = lvl(item("place"), item("tags", "drift", "tag differs"))
    nop = lvl(item("tags"))
    assert by_key(call(level1=good))["place"].done is True
    assert by_key(call(level1=bad))["place"].done is False
    assert by_key(call(level1=nop))["place"].done is False


def test_can_mark_active_requires_both_pass():
    p = lvl(item("config"))
    f = lvl(item("config", "fail", "bad"))
    assert can_mark_active(p, p, has_chip=True) is True
    assert can_mark_active(p, f, has_chip=True) is False
    assert can_mark_active(p, None, has_chip=True) is False
    assert can_mark_active(None, p, has_chip=True) is False
    assert by_key(call(level1=p, level2=p))["checks"].done is True


def test_detail_includes_render_command():
    d = by_key(call())
    assert d["config"].command == "adi-lg agent render b1"
    assert d["config"].detail.startswith(
        "Run this on pc1 with the agent's environment loaded (set -a; . /etc/labgrid/agent.env; set +a) "
        "and save the output as the board's exporter config:"
    )
    assert d["place"].detail.startswith(
        "Run this on pc1 with the agent's environment loaded (set -a; . /etc/labgrid/agent.env; set +a), "
        "then run the commands it prints:"
    )
    assert "adi-lg agent render" not in d["config"].detail
    assert d["place"].command == "adi-lg agent render b1 --place-commands"
    assert d["agent"].command == "" and d["checks"].command == ""
    assert d["checks"].title == "Checks pass"
    assert d["checks"].detail == (
        "Every item of checks 1 and 2 must pass; only power (not checked in phase 1) and, for a board with no "
        "chip, the catalog may stay unknown."
    )


def test_failing_messages_shown():
    l1 = lvl(item("config", "fail", "no exporter file"), item("place", "drift", "place tags differ"), item("tags", "unknown", "tags unknown"), item("config"))
    d = by_key(call(level1=l1))
    assert "no exporter file" in d["config"].detail
    assert "place tags differ" in d["place"].detail
    assert "tags unknown" in d["place"].detail
    assert "no exporter file" not in d["place"].detail


def unknown(kind):
    return item(kind, "unknown", "not checked", kind)


def ok():
    return lvl(item("config"))


def test_power_unknown_is_accepted():
    l2 = lvl(item("uart"), unknown("power"), status="unknown")
    assert can_mark_active(ok(), l2, has_chip=True) is True
    assert by_key(call(level1=ok(), level2=l2))["checks"].done is True


def test_other_unknown_blocks():
    l2 = lvl(item("power", "unknown"), unknown("uart"), status="unknown")
    assert can_mark_active(ok(), l2, has_chip=True) is False


def test_drift_or_fail_blocks_even_with_accepted_unknown():
    l2 = lvl(item("uart", "drift", "x"), unknown("power"))
    assert can_mark_active(ok(), l2, has_chip=True) is False
    l1 = lvl(item("config", "fail", "x"), unknown("catalog"))
    assert can_mark_active(l1, lvl(item("uart")), has_chip=False) is False


def test_catalog_unknown_depends_on_chip():
    l1 = lvl(item("config"), unknown("catalog"), status="unknown")
    l2 = lvl(item("uart"))
    assert can_mark_active(l1, l2, has_chip=False) is True
    assert can_mark_active(l1, l2, has_chip=True) is False


def test_empty_items_never_pass():
    assert can_mark_active({"status": "pass", "items": []}, ok(), has_chip=True) is False
    assert can_mark_active(ok(), {"status": "pass", "items": []}, has_chip=True) is False


def test_checks_item_lists_what_blocks_mark_active():
    l1 = lvl(item("config"), unknown("catalog"), status="unknown")
    l2 = lvl(item("uart", "drift", "path differs", "UART"), unknown("power"), unknown("jtag"), status="drift")
    checks = by_key(call(level1=l1, level2=l2, has_chip=True))["checks"]
    assert checks.done is False
    # catalog unknown blocks with a chip; power unknown never does
    assert checks.problems == (
        "catalog: not checked",  # item named like its kind: said once
        "uart UART: path differs",
        "jtag: not checked",
    )
    assert by_key(call(level1=l1, level2=l2, has_chip=False))["checks"].problems == (
        "uart UART: path differs",
        "jtag: not checked",
    )


def test_checks_item_says_which_check_has_not_run():
    checks = by_key(call(level1=ok(), level2=None))["checks"]
    assert checks.problems == ("Check 2 has not run yet.",)
    assert by_key(call(level1=ok(), level2=ok()))["checks"].problems == ()


def test_managed_board_finish_items_have_no_commands():
    items = by_key(call(managed=True, apply_status="pending", apply_message="waiting for the agent"))
    for key in ("config", "place"):
        assert items[key].command == ""
        assert items[key].done is False
    assert "The agent writes it from NetBox" in items["config"].detail
    assert "The agent creates it" in items["place"].detail


def test_managed_in_sync_ticks_config_and_place():
    items = by_key(call(managed=True, apply_status="in_sync"))
    assert items["config"].done is True and items["place"].done is True


def test_managed_failed_shows_message():
    items = by_key(call(managed=True, apply_status="failed", apply_message="exporter did not come back"))
    assert items["config"].done is False
    assert "exporter did not come back" in items["config"].detail
    assert "exporter did not come back" in items["place"].detail


def test_unmanaged_board_keeps_commands():
    items = by_key(call())
    assert items["config"].command == "adi-lg agent render b1"
    assert items["place"].command == "adi-lg agent render b1 --place-commands"
