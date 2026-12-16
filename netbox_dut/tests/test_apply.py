from django.contrib.contenttypes.models import ContentType
from django.test import TestCase

from core.models import ObjectChange
from dcim.models import ConsoleServerPort, Device, DeviceRole, DeviceType, Interface, Manufacturer, Site
from ipam.models import IPAddress
from users.models import User

from netbox_dut.apply import StaleProposal, _board_current, apply_proposal, dismiss_proposal
from netbox_dut.graph import Dut
from netbox_dut.proposals import BOARD_FIELDS
from netbox_dut.spec import build_spec
from netbox_dut.choices import ProposalStatusChoices
from netbox_dut.models import Board, ProposedChange, Setup


def make_device(name, role="dut"):
    site, _ = Site.objects.get_or_create(name="s", slug="s")
    mfr, _ = Manufacturer.objects.get_or_create(name="m", slug="m")
    dtype, _ = DeviceType.objects.get_or_create(manufacturer=mfr, model="t", slug="t")
    r, _ = DeviceRole.objects.get_or_create(name=role, slug=role)
    return Device.objects.create(name=name, site=site, device_type=dtype, role=r)


def proposal(ops, applicable=True, **kw):
    return ProposedChange.objects.create(
        board_name="b", fingerprint=kw.pop("fingerprint", "f"), ops=ops, applicable=applicable, **kw
    )


class ApplyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("alice", password="x")
        self.dev = make_device("bench2")
        self.host = make_device("bench3", role="host")

    def board_op(self, **fields):
        before = {k: None for k in fields}
        return {"op": "set_board", "board": "bench2", "fields": fields, "before": before}

    def test_apply_set_board_creates_board(self):
        p = proposal([self.board_op(setup="soc-sdmux", exporter_host="bench3", state="active")])
        apply_proposal(p, self.user)
        board = Board.objects.get(device=self.dev)
        self.assertEqual(board.setup.slug, "soc-sdmux")
        self.assertEqual(board.exporter_host, self.host)
        self.assertEqual(board.state, "active")
        p.refresh_from_db()
        self.assertEqual(p.status, ProposalStatusChoices.APPLIED)
        self.assertEqual(p.resolved_by, self.user)
        self.assertIsNotNone(p.resolved_at)

    def test_board_record_matches_apply_before(self):
        """An agent builds set_board ``before`` from the spec's board_record: apply must read the same values."""
        bare = Board.objects.create(device=self.dev)
        boards = [bare, Board.objects.create(
            device=make_device("bench1"), setup=Setup.objects.get(slug="soc-sdmux"), exporter_host=self.host,
            state="active", extra_tags={"hdl-config": "m8_l4"}, template_vars={"vivado_path": "/tools"},
            kuiper_release="2023_R2_P1",
        )]
        for board in boards:
            record = build_spec(
                Dut(name=board.device.name), [], board.fields(), device_id=board.device.pk, location=None
            )["board_record"]
            self.assertEqual(set(record), BOARD_FIELDS)
            for key, value in record.items():
                self.assertEqual(_board_current(board, key), value, key)

    def test_apply_set_custom_field_on_console_server_port(self):
        port = ConsoleServerPort.objects.create(device=self.host, name="ttyUSB0")
        op = {"op": "set_custom_field", "model": "dcim.consoleserverport", "id": port.pk,
              "field": "labgrid_serial_path", "before": None, "after": "/dev/serial/by-id/x"}
        apply_proposal(proposal([op]), self.user)
        port.refresh_from_db()
        self.assertEqual(port.custom_field_data["labgrid_serial_path"], "/dev/serial/by-id/x")

    def test_apply_set_custom_field_on_device_json(self):
        op = {"op": "set_custom_field", "model": "dcim.device", "id": self.dev.pk,
              "field": "labgrid_power", "before": None, "after": {"type": "apc", "host": "192.0.2.50"}}
        apply_proposal(proposal([op]), self.user)
        self.dev.refresh_from_db()
        self.assertEqual(self.dev.custom_field_data["labgrid_power"]["host"], "192.0.2.50")

    def test_apply_unknown_custom_field_for_model(self):
        port = ConsoleServerPort.objects.create(device=self.host, name="ttyUSB0")
        op = {"op": "set_custom_field", "model": "dcim.consoleserverport", "id": port.pk,
              "field": "carrier", "before": None, "after": "zcu102"}
        p = proposal([op])
        with self.assertRaisesRegex(ValueError, "carrier"):
            apply_proposal(p, self.user)
        p.refresh_from_db()
        self.assertEqual(p.status, ProposalStatusChoices.OPEN)
        port.refresh_from_db()
        self.assertNotIn("carrier", port.custom_field_data)

    def test_apply_set_primary_ip(self):
        iface = Interface.objects.create(device=self.dev, name="eth0", type="1000base-t")
        op = {"op": "set_primary_ip", "id": self.dev.pk, "before": None, "after": "192.0.2.77/24"}
        apply_proposal(proposal([op]), self.user)
        self.dev.refresh_from_db()
        self.assertEqual(str(self.dev.primary_ip4.address), "192.0.2.77/24")
        self.assertEqual(self.dev.primary_ip4.assigned_object, iface)

    def test_apply_ip_assigned_to_other_device_refused(self):
        other_if = Interface.objects.create(device=self.host, name="eth0", type="1000base-t")
        Interface.objects.create(device=self.dev, name="eth0", type="1000base-t")
        IPAddress.objects.create(address="192.0.2.88/24", assigned_object=other_if)
        op = {"op": "set_primary_ip", "id": self.dev.pk, "before": None, "after": "192.0.2.88/24"}
        p = proposal([op])
        with self.assertRaisesRegex(ValueError, "already assigned"):
            apply_proposal(p, self.user)
        self.dev.refresh_from_db()
        self.assertIsNone(self.dev.primary_ip4)
        p.refresh_from_db()
        self.assertEqual(p.status, ProposalStatusChoices.OPEN)

    def test_apply_ip_before_without_prefix_matches_live_22(self):
        iface = Interface.objects.create(device=self.dev, name="eth0", type="1000base-t")
        live = IPAddress.objects.create(address="192.0.2.95/22", assigned_object=iface)
        self.dev.primary_ip4 = live
        self.dev.save()
        op = {"op": "set_primary_ip", "id": self.dev.pk, "before": "192.0.2.95", "after": "192.0.2.157/22"}
        p = proposal([op])
        apply_proposal(p, self.user)
        self.dev.refresh_from_db()
        self.assertEqual(str(self.dev.primary_ip4.address), "192.0.2.157/22")
        self.assertEqual(p.status, ProposalStatusChoices.APPLIED)

    def test_apply_ip_reuses_existing_address_and_keeps_its_prefix(self):
        iface = Interface.objects.create(device=self.dev, name="eth0", type="1000base-t")
        existing = IPAddress.objects.create(address="192.0.2.157/24", assigned_object=iface)
        op = {"op": "set_primary_ip", "id": self.dev.pk, "before": None, "after": "192.0.2.157/22"}
        apply_proposal(proposal([op]), self.user)
        self.dev.refresh_from_db()
        self.assertEqual(self.dev.primary_ip4, existing)
        self.assertEqual(str(self.dev.primary_ip4.address), "192.0.2.157/24")
        self.assertEqual(IPAddress.objects.filter(address__net_host="192.0.2.157").count(), 1)

    def test_apply_ip_uses_first_interface_without_eth0(self):
        Interface.objects.create(device=self.dev, name="lo", type="virtual")
        Interface.objects.create(device=self.dev, name="enp9", type="1000base-t")
        first = Interface.objects.create(device=self.dev, name="enp1", type="1000base-t")
        op = {"op": "set_primary_ip", "id": self.dev.pk, "before": None, "after": "192.0.2.78/24"}
        apply_proposal(proposal([op]), self.user)
        self.dev.refresh_from_db()
        self.assertEqual(self.dev.primary_ip4.assigned_object, first)

    def test_apply_ip_no_interface_refused(self):
        op = {"op": "set_primary_ip", "id": self.dev.pk, "before": None, "after": "192.0.2.79/24"}
        p = proposal([op])
        with self.assertRaisesRegex(ValueError, "has no interface to hold 192.0.2.79/24"):
            apply_proposal(p, self.user)
        self.assertFalse(IPAddress.objects.filter(address="192.0.2.79/24").exists())
        p.refresh_from_db()
        self.assertEqual(p.status, ProposalStatusChoices.OPEN)

    def test_apply_custom_field_value_validated(self):
        op = {"op": "set_custom_field", "model": "dcim.device", "id": self.dev.pk,
              "field": "carrier", "before": None, "after": ["zcu102"]}
        p = proposal([op])
        with self.assertRaisesRegex(ValueError, "NetBox rejected the change"):
            apply_proposal(p, self.user)
        self.dev.refresh_from_db()
        self.assertNotIn("carrier", {k: v for k, v in self.dev.custom_field_data.items() if v})
        self.assertEqual(p.status, ProposalStatusChoices.OPEN)

    def test_apply_twice_keeps_first_result(self):
        op = {"op": "set_custom_field", "model": "dcim.device", "id": self.dev.pk,
              "field": "carrier", "before": None, "after": "zcu102"}
        p = proposal([op])
        second_click = ProposedChange.objects.get(pk=p.pk)  # other tabs, loaded while still open
        dismiss_click = ProposedChange.objects.get(pk=p.pk)
        apply_proposal(p, self.user)
        bob = User.objects.create_user("bob", password="x")
        with self.assertRaisesRegex(ValueError, "only an open"):
            apply_proposal(second_click, bob)
        p.refresh_from_db()
        self.assertEqual(p.status, ProposalStatusChoices.APPLIED)
        self.assertEqual(p.resolved_by, self.user)
        with self.assertRaisesRegex(ValueError, "only an open"):
            dismiss_proposal(dismiss_click, bob)
        p.refresh_from_db()
        self.assertEqual(p.status, ProposalStatusChoices.APPLIED)
        self.assertEqual(p.resolved_by, self.user)

    def test_apply_refuses_stale_proposal(self):
        op = {"op": "set_custom_field", "model": "dcim.device", "id": self.dev.pk,
              "field": "carrier", "before": None, "after": "zcu102"}
        p = proposal([op])
        self.dev.custom_field_data["carrier"] = "by-hand"
        self.dev.save()
        with self.assertRaises(StaleProposal):
            apply_proposal(p, self.user)
        self.dev.refresh_from_db()
        self.assertEqual(self.dev.custom_field_data["carrier"], "by-hand")
        p.refresh_from_db()
        self.assertEqual(p.status, ProposalStatusChoices.STALE)

    def test_stale_writes_nothing_from_earlier_ops(self):
        a = {"op": "set_custom_field", "model": "dcim.device", "id": self.dev.pk,
             "field": "runner_label", "before": None, "after": "x"}
        b = {"op": "set_custom_field", "model": "dcim.device", "id": self.dev.pk,
             "field": "carrier", "before": "old", "after": "new"}
        with self.assertRaises(StaleProposal):
            apply_proposal(proposal([a, b]), self.user)
        self.dev.refresh_from_db()
        self.assertNotIn("runner_label", {k: v for k, v in self.dev.custom_field_data.items() if v})

    def test_unset_before_matches_missing_key_and_empty_string(self):
        self.dev.custom_field_data["carrier"] = ""
        self.dev.save()
        op = {"op": "set_custom_field", "model": "dcim.device", "id": self.dev.pk,
              "field": "carrier", "before": None, "after": "zcu102"}
        apply_proposal(proposal([op]), self.user)

    def test_apply_refuses_not_applicable(self):
        p = proposal([self.board_op(state="active")], applicable=False)
        with self.assertRaises(ValueError):
            apply_proposal(p, self.user)
        self.assertFalse(Board.objects.exists())

    def test_apply_refuses_resolved(self):
        p = proposal([self.board_op(state="active")], status=ProposalStatusChoices.DISMISSED)
        with self.assertRaises(ValueError):
            apply_proposal(p, self.user)

    def test_apply_refuses_invalid_ops(self):
        p = proposal([{"op": "drop_database"}])
        with self.assertRaises(ValueError):
            apply_proposal(p, self.user)

    def test_apply_refuses_redacted_value(self):
        p = proposal([self.board_op(template_vars={"ha_token": "<redacted>"})])
        with self.assertRaisesRegex(ValueError, "redacted"):
            apply_proposal(p, self.user)
        self.assertFalse(Board.objects.exists())

    def test_apply_records_user_in_changelog(self):
        op = {"op": "set_custom_field", "model": "dcim.device", "id": self.dev.pk,
              "field": "carrier", "before": None, "after": "zcu102"}
        apply_proposal(proposal([op]), self.user)
        ct = ContentType.objects.get_for_model(Device)
        change = ObjectChange.objects.get(changed_object_type=ct, changed_object_id=self.dev.pk)
        self.assertEqual(change.user, self.user)

    def test_dismiss(self):
        p = proposal([self.board_op(state="active")])
        dismiss_proposal(p, self.user)
        p.refresh_from_db()
        self.assertEqual(p.status, ProposalStatusChoices.DISMISSED)
        self.assertEqual(p.resolved_by, self.user)
