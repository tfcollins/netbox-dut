import copy
import json
from pathlib import Path

from django.contrib.contenttypes.models import ContentType
from django.urls import reverse

from dcim.models import (
    Cable, ConsolePort, ConsoleServerPort, Device, DeviceRole, DeviceType, Manufacturer, PowerOutlet, PowerPort, Site,
)
from core.models import ObjectChange
from utilities.testing import APITestCase

from users.constants import TOKEN_PREFIX
from users.models import Token

from netbox_dut.models import Board, CheckResult, HostScan, ProposedChange, Setup

GOLDEN = json.loads((Path(__file__).resolve().parents[2] / "tests/contract/agent_report_v1.json").read_text())
SERIAL = "/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_A50285BI-if00-port0"
FP_APPLICABLE = GOLDEN["proposals"][0]["fingerprint"]  # set-serial-path
FP_INFO = GOLDEN["proposals"][1]["fingerprint"]  # missing-connection, not applicable


def _site_type():
    site, _ = Site.objects.get_or_create(name="s", slug="s")
    mfr, _ = Manufacturer.objects.get_or_create(name="m", slug="m")
    dtype, _ = DeviceType.objects.get_or_create(manufacturer=mfr, model="t", slug="t")
    return site, dtype


def make_device(name, role_slug="dut"):
    site, dtype = _site_type()
    role, _ = DeviceRole.objects.get_or_create(name=role_slug, slug=role_slug)
    return Device.objects.create(name=name, site=site, device_type=dtype, role=role)


def url(view, **kw):
    return reverse(f"plugins-api:netbox_dut-api:{view}", kwargs=kw)


class AgentApiTests(APITestCase):
    model = HostScan
    user_permissions = ("dcim.view_device", "netbox_dut.report_hostscan")

    def post_report(self, payload=None):
        return self.client.post(
            url("report"), copy.deepcopy(payload or GOLDEN), format="json", **self.header
        )

    # --- spec endpoint -------------------------------------------------

    def test_spec_endpoint_sparse_device(self):
        dev = make_device("bench2")
        console = make_device("console-pc", "console-server")
        csp = ConsoleServerPort.objects.create(device=console, name="bench2-uart")
        cp = ConsolePort.objects.create(device=dev, name="Console")
        Cable(a_terminations=[cp], b_terminations=[csp]).save()
        resp = self.client.get(url("spec", name="bench2"), **self.header)
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.data["missing"][0], "board")
        self.assertEqual(resp.data["spec_version"], 1)
        self.assertEqual(resp.data["board"], "bench2")
        self.assertEqual(resp.data["tags"]["board-location"], "s")
        self.assertIsNone(resp.data["board_record"])

    def test_spec_ignores_exporter_host_custom_field(self):
        dev = make_device("bench2")
        dev.custom_field_data = {"exporter_host": "root@192.0.2.95"}
        dev.save()
        resp = self.client.get(url("spec", name="bench2"), **self.header)
        self.assertIsNone(resp.data["exporter_host"])
        self.assertIn("exporter_host", resp.data["missing"])

    def test_spec_resolves_far_ids_and_settings(self):
        dev = make_device("bench2")
        console = make_device("console-pc", "console-server")
        csp = ConsoleServerPort.objects.create(
            device=console, name="bench2-uart", custom_field_data={"labgrid_serial_path": SERIAL}
        )
        cp = ConsolePort.objects.create(device=dev, name="Console")
        Cable(a_terminations=[cp], b_terminations=[csp]).save()
        pdu = make_device("pdu-1", "pdu")
        pdu.custom_field_data = {"labgrid_power": {"model": "tasmota", "host": "192.0.2.9"}}
        pdu.save()
        PowerOutlet.objects.create(device=pdu, name="Outlet 1")
        PowerOutlet.objects.create(device=pdu, name="Outlet 2")
        outlet = PowerOutlet.objects.create(device=pdu, name="Outlet 3")
        pp = PowerPort.objects.create(device=dev, name="Power 1")
        Cable(a_terminations=[pp], b_terminations=[outlet]).save()

        resp = self.client.get(url("spec", name="bench2"), **self.header)
        self.assertEqual(resp.status_code, 200, resp.content)
        conns = resp.data["connections"]
        self.assertEqual(conns["uart"]["port_id"], csp.pk)
        self.assertEqual(conns["uart"]["serial_path"], SERIAL)
        self.assertEqual(conns["power"][0]["settings"], {"model": "tasmota", "host": "192.0.2.9"})
        self.assertEqual(conns["power"][0]["device_id"], pdu.pk)
        self.assertEqual(conns["power"][0]["outlet"], "Outlet 3")
        self.assertEqual(conns["power"][0]["outlets"], 3)
        self.assertEqual(conns["uart"]["dut_port"], "Console")
        self.assertNotIn("uart.serial_path", resp.data["missing"])

    def test_spec_uses_board_when_present(self):
        dev = make_device("bench2")
        host = make_device("bench3", "server")
        Board.objects.create(
            device=dev, setup=Setup.objects.get(slug="soc-sdmux"), exporter_host=host, state="active"
        )
        resp = self.client.get(url("spec", name="bench2"), **self.header)
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertNotIn("board", resp.data["missing"])
        self.assertEqual(resp.data["exporter_host"], "bench3")
        self.assertEqual(resp.data["state"], "active")
        self.assertTrue(resp.data["hash"].startswith("sha256:"))
        self.assertEqual(resp.data["board_record"]["setup"], "soc-sdmux")
        self.assertEqual(resp.data["board_record"]["exporter_host"], "bench3")
        self.assertEqual(resp.data["board_record"]["kuiper_release"], "")

    def test_spec_endpoint_404_for_non_dut(self):
        make_device("server1", "server")
        self.assertEqual(self.client.get(url("spec", name="server1"), **self.header).status_code, 404)
        self.assertEqual(self.client.get(url("spec", name="nope"), **self.header).status_code, 404)

    def test_spec_requires_view_device(self):
        make_device("bench2")
        self.remove_permissions("dcim.view_device")
        self.assertEqual(self.client.get(url("spec", name="bench2"), **self.header).status_code, 403)

    # --- report endpoint -----------------------------------------------

    def test_report_requires_permission(self):
        self.remove_permissions("netbox_dut.report_hostscan")
        resp = self.post_report()
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(ProposedChange.objects.count(), 0)

    def _read_only_header(self):
        token = Token.objects.create(user=self.user, write_enabled=False)
        return {"HTTP_AUTHORIZATION": f"Bearer {TOKEN_PREFIX}{token.key}.{token.token}"}

    def test_report_rejects_read_only_token(self):
        make_device("bench2")
        resp = self.client.post(url("report"), copy.deepcopy(GOLDEN), format="json", **self._read_only_header())
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(ProposedChange.objects.count(), 0)
        self.assertFalse(HostScan.objects.exists())

    def test_spec_allows_read_only_token(self):
        make_device("bench2")
        resp = self.client.get(url("spec", name="bench2"), **self._read_only_header())
        self.assertEqual(resp.status_code, 200, resp.content)

    def test_report_requires_authentication(self):
        resp = self.client.post(url("report"), GOLDEN, format="json")
        self.assertIn(resp.status_code, (401, 403))

    def test_report_upserts_proposals(self):
        dev = make_device("bench2")
        r1 = self.post_report()
        self.assertEqual(r1.status_code, 200, r1.content)
        self.assertEqual(r1.data["checks"], 2)
        self.assertEqual(r1.data["proposals"], {"created": 2, "updated": 0, "obsoleted": 0})
        r2 = self.post_report()
        self.assertEqual(r2.data["proposals"], {"created": 0, "updated": 0, "obsoleted": 0})
        self.assertEqual(ProposedChange.objects.count(), 2)
        self.assertEqual(
            sorted(ProposedChange.objects.values_list("fingerprint", flat=True)),
            sorted([FP_APPLICABLE, FP_INFO]),
        )
        self.assertEqual(CheckResult.objects.filter(device=dev).count(), 2)
        scan = HostScan.objects.get(host="bench2")
        self.assertEqual(scan.device, dev)
        self.assertEqual(scan.agent_version, GOLDEN["agent_version"])
        self.assertEqual(scan.hardware, GOLDEN["hardware"])
        self.assertEqual(Board.objects.count(), 0)
        applicable = ProposedChange.objects.get(fingerprint=FP_APPLICABLE)
        self.assertTrue(applicable.applicable)
        self.assertEqual(applicable.status, "open")
        self.assertEqual(applicable.device, dev)
        self.assertFalse(ProposedChange.objects.get(fingerprint=FP_INFO).applicable)

    def _proposal_changes(self):
        ct = ContentType.objects.get_for_model(ProposedChange)
        return ObjectChange.objects.filter(changed_object_type=ct).count()

    def test_repeat_report_writes_no_changelog(self):
        make_device("bench2")
        self.post_report()
        after_first = self._proposal_changes()
        for _ in range(2):
            resp = self.post_report()
            self.assertEqual(resp.data["proposals"]["updated"], 0)
        self.assertEqual(self._proposal_changes(), after_first)

    def test_report_updates_open_proposal_text(self):
        make_device("bench2")
        self.post_report()
        changed = copy.deepcopy(GOLDEN)
        changed["proposals"][1]["summary"] = "new summary"
        changed["host"] = "bench2"
        self.post_report(changed)
        self.assertEqual(ProposedChange.objects.get(fingerprint=FP_INFO).summary, "new summary")

    def test_report_skips_checks_for_unknown_board(self):
        resp = self.post_report()  # no device named bench2
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.data["checks"], 0)
        self.assertEqual(resp.data["skipped"], 2)
        self.assertEqual(CheckResult.objects.count(), 0)
        self.assertEqual(Board.objects.count(), 0)
        self.assertEqual(ProposedChange.objects.count(), 2)

    def test_dismissed_stays_dismissed(self):
        make_device("bench2")
        self.post_report()
        ProposedChange.objects.update(status="dismissed")
        resp = self.post_report()
        self.assertEqual(resp.data["proposals"]["created"], 0)
        self.assertEqual(resp.data["proposals"]["updated"], 0)
        self.assertEqual(set(ProposedChange.objects.values_list("status", flat=True)), {"dismissed"})

    def test_missing_fingerprint_marks_obsolete(self):
        make_device("bench2")
        self.post_report()
        fewer = copy.deepcopy(GOLDEN)
        fewer["proposals"] = fewer["proposals"][:1]
        resp = self.post_report(fewer)
        self.assertEqual(resp.data["proposals"]["obsoleted"], 1)
        self.assertEqual(ProposedChange.objects.get(fingerprint=FP_INFO).status, "obsolete")
        self.assertEqual(ProposedChange.objects.get(fingerprint=FP_APPLICABLE).status, "open")

    def test_obsolete_reopens_when_fingerprint_returns(self):
        make_device("bench2")
        self.post_report()
        fewer = copy.deepcopy(GOLDEN)
        fewer["proposals"] = fewer["proposals"][:1]
        self.post_report(fewer)
        fp = GOLDEN["proposals"][1]["fingerprint"]
        self.assertEqual(ProposedChange.objects.get(fingerprint=fp).status, "obsolete")
        resp = self.post_report()
        self.assertEqual(resp.data["proposals"], {"created": 0, "updated": 1, "obsoleted": 0})
        self.assertEqual(ProposedChange.objects.get(fingerprint=fp).status, "open")

    def test_all_unknown_checks_do_not_obsolete(self):
        make_device("bench2")
        self.post_report()
        blind = copy.deepcopy(GOLDEN)
        blind["proposals"] = []
        for check in blind["checks"]:
            check["status"] = "unknown"
            for item in check["items"]:
                item["status"] = "unknown"
        resp = self.post_report(blind)
        self.assertEqual(resp.data["proposals"]["obsoleted"], 0)
        self.assertEqual(set(ProposedChange.objects.values_list("status", flat=True)), {"open"})

    def test_overlong_board_or_fingerprint_is_an_error(self):
        make_device("bench2")
        payload = copy.deepcopy(GOLDEN)
        payload["proposals"][0]["fingerprint"] = "f" * 101
        payload["proposals"][1]["board"] = "b" * 201
        resp = self.post_report(payload)
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(len(resp.data["errors"]), 2)
        self.assertEqual(ProposedChange.objects.count(), 0)

    def test_bad_check_items_are_dropped(self):
        dev = make_device("bench2")
        console = make_device("console-pc", "console-server")
        csp = ConsoleServerPort.objects.create(device=console, name="bench2-uart")
        cp = ConsolePort.objects.create(device=dev, name="Console")
        Cable(a_terminations=[cp], b_terminations=[csp]).save()
        payload = copy.deepcopy(GOLDEN)
        payload["checks"][0]["items"] = [
            "not an object",
            {"kind": ["uart"], "item": "Console", "status": "drift", "message": "x"},
            {"kind": "uart", "item": "Console", "status": "drift", "message": 7},
            {"kind": "uart", "item": "Console", "status": "drift"},
        ]
        resp = self.post_report(payload)
        self.assertEqual(resp.status_code, 200, resp.content)
        items = CheckResult.objects.get(device=dev, level=payload["checks"][0]["level"]).items
        self.assertEqual(items, [{"kind": "uart", "item": "Console", "status": "drift", "message": ""}])
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(f"/dcim/devices/{dev.pk}/connections/").status_code, 200)

    def test_obsolete_is_scoped_to_host_and_board(self):
        make_device("bench2")
        self.post_report()
        other = ProposedChange.objects.create(board_name="bench1", host="bench2", fingerprint="x", status="open")
        other_host = ProposedChange.objects.create(board_name="bench2", host="bench3", fingerprint="y", status="open")
        fewer = copy.deepcopy(GOLDEN)
        fewer["proposals"] = []
        self.post_report(fewer)
        other.refresh_from_db()
        other_host.refresh_from_db()
        self.assertEqual(other.status, "open")  # board not named in this report
        self.assertEqual(other_host.status, "open")  # different host
        self.assertEqual(ProposedChange.objects.filter(board_name="bench2", host="bench2", status="obsolete").count(), 2)

    def test_report_redacts_again(self):
        make_device("bench2")
        payload = copy.deepcopy(GOLDEN)
        payload["proposals"][1]["found"] = {"password": "hunter2", "nested": [{"api_key": "hunter2"}]}
        payload["proposals"][1]["netbox"] = {"token": "hunter2"}
        resp = self.post_report(payload)
        self.assertEqual(resp.status_code, 200, resp.content)
        row = ProposedChange.objects.get(fingerprint=FP_INFO)
        self.assertNotIn("hunter2", json.dumps([row.found, row.netbox, row.ops, row.summary]))
        self.assertEqual(row.found["password"], "<redacted>")

    def test_redacted_ops_not_applicable(self):
        make_device("bench2")
        payload = copy.deepcopy(GOLDEN)
        payload["proposals"][0]["ops"][0]["after"] = {"host": "192.0.2.9", "password": "hunter2"}
        resp = self.post_report(payload)
        self.assertEqual(resp.status_code, 200, resp.content)
        row = ProposedChange.objects.get(fingerprint=FP_APPLICABLE)
        self.assertFalse(row.applicable)
        self.assertTrue(row.summary.endswith(" (contains redacted values; fix by hand)"))
        self.assertNotIn("hunter2", json.dumps(row.ops))

    def test_report_rejects_invalid_ops(self):
        make_device("bench2")
        payload = copy.deepcopy(GOLDEN)
        payload["proposals"][0]["ops"][0]["field"] = "not_a_labgrid_field"
        resp = self.post_report(payload)
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.data["proposals"]["created"], 1)
        self.assertEqual(len(resp.data["errors"]), 1)
        self.assertFalse(ProposedChange.objects.filter(fingerprint=FP_APPLICABLE).exists())

    def test_report_bad_version_is_400(self):
        payload = copy.deepcopy(GOLDEN)
        payload["report_version"] = 3
        self.assertEqual(self.post_report(payload).status_code, 400)
        self.assertEqual(self.post_report({"report_version": 1}).status_code, 400)

    # --- report v2: apply results ----------------------------------------

    def make_managed(self, name="bench2", host="bench2", managed=True):
        board = Board.objects.create(
            device=make_device(name) if not Device.objects.filter(name=name).exists() else Device.objects.get(name=name),
            exporter_host=Device.objects.filter(name=host).first() or make_device(host), managed=managed,
        )
        return board

    def test_v1_report_still_accepted(self):
        resp = self.post_report()
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.data["applies"], 0)

    def test_v2_apply_updates_managed_board(self):
        board = self.make_managed()
        payload = copy.deepcopy(GOLDEN)
        payload["report_version"] = 2
        payload["applies"] = [{"board": "bench2", "status": "in_sync", "message": "x" * 300,
                               "applied_hash": "sha256:abc", "at": "2026-12-14T10:00:00Z"}]
        resp = self.post_report(payload)
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.data["applies"], 1)
        board.refresh_from_db()
        self.assertEqual(board.apply_status, "in_sync")
        self.assertEqual(board.apply_message, "x" * 200)
        self.assertEqual(board.applied_hash, "sha256:abc")
        self.assertIsNotNone(board.applied_at)

    def apply_entry(self, status, message="", applied_hash=""):
        return {"board": "bench2", "status": status, "message": message, "applied_hash": applied_hash, "at": "t"}

    def post_applies(self, *entries, **extra):
        payload = copy.deepcopy(GOLDEN)
        payload["report_version"] = 2
        payload["applies"] = list(entries)
        payload.update(extra)
        return self.post_report(payload)

    def test_in_sync_for_unmanaged_board_skipped(self):
        """An in_sync entry for an unmanaged board comes from a run that read the spec before Stop managing."""
        board = self.make_managed(managed=False)
        board.apply_status, board.apply_message = "pending", "waiting for the agent to revert"
        board.save()
        resp = self.post_applies(self.apply_entry("in_sync", applied_hash="sha256:abc"))
        self.assertEqual(resp.data["applies"], 0)
        self.assertGreaterEqual(resp.data["skipped"], 1)
        board.refresh_from_db()
        self.assertEqual((board.apply_status, board.applied_hash), ("pending", ""))

    def test_unmanaged_board_shows_its_revert(self):
        """R26: Stop managing that waits or fails is visible; not_managed ends it and clears the applied hash."""
        board = self.make_managed(managed=False)
        board.apply_status, board.apply_message, board.applied_hash = "pending", "waiting for the agent to revert", "sha256:abc"
        board.save()
        resp = self.post_applies(self.apply_entry("pending", "waiting for bench2 to be released", "sha256:abc"))
        self.assertEqual(resp.data["applies"], 1)
        board.refresh_from_db()
        self.assertEqual((board.apply_status, board.apply_message), ("pending", "waiting for bench2 to be released"))
        self.post_applies(self.apply_entry("failed", "host exporter did not restart", "sha256:abc"))
        board.refresh_from_db()
        self.assertEqual((board.apply_status, board.apply_message), ("failed", "host exporter did not restart"))
        self.assertEqual(board.applied_hash, "sha256:abc")
        resp = self.post_applies(self.apply_entry("not_managed"))
        self.assertEqual(resp.data["applies"], 1)
        board.refresh_from_db()
        self.assertEqual((board.apply_status, board.apply_message, board.applied_hash), ("not_managed", "", ""))
        self.assertFalse(board.managed)

    def test_not_managed_for_managed_board_skipped(self):
        """A not_managed entry for a managed board comes from a run that read the spec before Manage."""
        board = self.make_managed()
        board.apply_status, board.apply_message = "pending", "waiting for the agent"
        board.save()
        resp = self.post_applies(self.apply_entry("not_managed"))
        self.assertEqual(resp.data["applies"], 0)
        board.refresh_from_db()
        self.assertEqual((board.apply_status, board.apply_message), ("pending", "waiting for the agent"))

    def test_apply_matched_by_host_device(self):
        """The agent picks boards by AGENT_HOST_DEVICE; the report's host_device names that device."""
        pc = make_device("lab-pc-4", "labgrid-console-server")
        board = self.make_managed(host="lab-pc-4")
        resp = self.post_applies(self.apply_entry("in_sync", applied_hash="sha256:abc"), host="lab-pc", host_device="lab-pc-4")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.data["applies"], 1)
        board.refresh_from_db()
        self.assertEqual((board.apply_status, board.applied_hash), ("in_sync", "sha256:abc"))
        scan = HostScan.objects.get(host="lab-pc")
        self.assertEqual(scan.device, pc)

    def test_apply_without_host_device_uses_host(self):
        board = self.make_managed(host="lab-pc-4")
        resp = self.post_applies(self.apply_entry("in_sync", applied_hash="sha256:abc"), host="lab-pc")
        self.assertEqual(resp.data["applies"], 0)  # "lab-pc" is not the board's exporter host
        resp = self.post_applies(self.apply_entry("in_sync", applied_hash="sha256:abc"), host="lab-pc-4", host_device="")
        self.assertEqual(resp.data["applies"], 1)
        board.refresh_from_db()
        self.assertEqual(board.apply_status, "in_sync")

    def test_apply_from_other_host_skipped(self):
        board = self.make_managed(host="other-host")
        payload = copy.deepcopy(GOLDEN)
        payload["report_version"] = 2
        payload["applies"] = [{"board": "bench2", "status": "failed", "message": "m", "applied_hash": "", "at": "t"}]
        resp = self.post_report(payload)  # reporting host is bench2, board is exported by other-host
        self.assertEqual(resp.data["applies"], 0)
        board.refresh_from_db()
        self.assertEqual(board.apply_status, "not_managed")

    def test_apply_bad_status_is_an_error(self):
        board = self.make_managed()
        payload = copy.deepcopy(GOLDEN)
        payload["report_version"] = 2
        payload["applies"] = [{"board": "bench2", "status": "bogus", "message": "", "applied_hash": "", "at": "t"}, "junk"]
        resp = self.post_report(payload)
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.data["applies"], 0)
        self.assertEqual(len(resp.data["errors"]), 2)
        board.refresh_from_db()
        self.assertEqual(board.apply_status, "not_managed")
        self.assertEqual(ProposedChange.objects.count(), 2)  # rest of the report stored

    def test_contract_v2_golden_ingests(self):
        golden = json.loads((Path(__file__).resolve().parents[2] / "tests/contract/agent_report_v2.json").read_text())
        board = self.make_managed()
        resp = self.post_report(golden)
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.data["errors"], [])
        # the last entry (not_managed) is stale for a managed board: skipped
        self.assertEqual(resp.data["applies"], len(golden["applies"]) - 1)
        board.refresh_from_db()
        self.assertEqual(board.apply_status, "failed")
        self.assertEqual(HostScan.objects.get(host=golden["host"]).device, board.exporter_host)

    # --- model endpoints ------------------------------------------------

    def test_boards_filter_by_exporter_host_name(self):
        host = make_device("bench3", "server")
        Board.objects.create(device=make_device("bench2"), exporter_host=host)
        Board.objects.create(device=make_device("bench1"))
        self.add_permissions("netbox_dut.view_board")
        resp = self.client.get(url("board-list") + "?exporter_host=bench3", **self.header)
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual([b["device"]["name"] for b in resp.data["results"]], ["bench2"])
        self.assertEqual(resp.data["results"][0]["exporter_host"]["name"], "bench3")
        resp = self.client.get(url("board-list") + f"?exporter_host_id={host.pk}", **self.header)
        self.assertEqual(resp.data["count"], 1)

    def test_board_managed_and_apply_fields_read_only(self):
        board = Board.objects.create(device=make_device("bench2"))
        self.add_permissions("netbox_dut.view_board", "netbox_dut.change_board")
        resp = self.client.patch(
            url("board-detail", pk=board.pk),
            {"managed": True, "apply_status": "in_sync", "apply_message": "x", "applied_hash": "sha256:x",
             "applied_at": "2026-12-14T00:00:00Z"},
            format="json", **self.header,
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        board.refresh_from_db()
        self.assertFalse(board.managed)  # only Manage / Stop managing (with the gate) change it
        self.assertEqual(resp.data["managed"], False)
        self.assertEqual(board.apply_status, "not_managed")
        self.assertEqual((board.apply_message, board.applied_hash, board.applied_at), ("", "", None))
        self.assertEqual(resp.data["apply_status"], "not_managed")

    def test_proposals_endpoint_read_only(self):
        make_device("bench2")
        self.post_report()
        self.add_permissions("netbox_dut.view_proposedchange", "netbox_dut.add_proposedchange")
        resp = self.client.get(url("proposedchange-list") + "?status=open&host=bench2", **self.header)
        self.assertEqual(resp.data["count"], 2)
        resp = self.client.post(url("proposedchange-list"), {"board_name": "x", "fingerprint": "y"}, format="json", **self.header)
        self.assertEqual(resp.status_code, 405)
