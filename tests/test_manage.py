from netbox_dut.manage import manage_blockers


def it(kind, status="pass", message="", name=None):
    return {"kind": kind, "item": name or kind, "status": status, "message": message}


def lvl(*items):
    return {"status": "pass" if all(i["status"] == "pass" for i in items) else "drift", "items": list(items)}


COORD = lvl(it("coordinator", message="every resource of group G is available"))
NEW_L1 = lvl(
    it("config", "unknown", "no exporter config on this host serves the place"),
    it("place", "drift", "place does not exist on the coordinator"),
    it("tags", "unknown", "no place to compare"),
    it("uart", "pass"),
)


def test_clean_check1_and_coordinator_pass_may_manage():
    assert manage_blockers(lvl(it("config"), it("place")), COORD) == []


def test_drift_blocks_with_item_lines():
    l1 = lvl(it("config"), it("place", "drift", "tags differ", name="dut-b"))
    assert manage_blockers(l1, COORD) == ["place dut-b: tags differ"]


def test_new_board_without_config_or_place_may_manage():
    assert manage_blockers(NEW_L1, None) == []


def test_new_board_with_other_drift_blocked():
    l1 = lvl(*NEW_L1["items"], it("uart", "drift", "wrong path", name="UART0"))
    assert manage_blockers(l1, None) == ["uart UART0: wrong path"]


def test_exporter_not_serving_blocks():
    l2 = lvl(it("coordinator", "fail", "resource missing"))
    assert manage_blockers(lvl(it("config")), l2) == ["coordinator: resource missing"]
    assert manage_blockers(lvl(it("config")), None) != []


def test_no_checks_blocks():
    assert manage_blockers(None, None) == ["The agent has not checked this board yet."]
    assert manage_blockers({"status": "pass", "items": []}, COORD) == ["The agent has not checked this board yet."]


def test_place_drift_other_than_missing_is_not_new_board():
    l1 = lvl(it("config", "unknown", "x"), it("place", "drift", "tags differ"))
    assert manage_blockers(l1, None) != []


def test_config_unknown_but_place_exists_is_blocked():
    l1 = lvl(it("config", "unknown", "no exporter config on this host serves the place"), it("place"))
    assert manage_blockers(l1, None) == ["config: no exporter config on this host serves the place"]


def test_config_pass_with_missing_place_is_blocked():
    l1 = lvl(it("config"), it("place", "drift", "place does not exist on the coordinator"))
    assert manage_blockers(l1, None) == ["place: place does not exist on the coordinator"]
    assert manage_blockers(l1, lvl(it("coordinator", "fail", "not serving"))) != []
