from datetime import timedelta

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from dcim.models import Cable, ConsolePort, ConsoleServerPort, Device, DeviceRole, DeviceType, Manufacturer, Site
from users.models import User

from netbox_dut.choices import ProposalStatusChoices
from netbox_dut.models import Board, CheckResult, HostScan, ProposedChange, Setup
from netbox_dut.views import describe_op


def make_device(name, role="dut"):
    site, _ = Site.objects.get_or_create(name="s", slug="s")
    mfr, _ = Manufacturer.objects.get_or_create(name="m", slug="m")
    dtype, _ = DeviceType.objects.get_or_create(manufacturer=mfr, model="t", slug="t")
    r, _ = DeviceRole.objects.get_or_create(name=role, slug=role)
    return Device.objects.create(name=name, site=site, device_type=dtype, role=r)


class ViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser("root", "r@example.com", "x")
        self.client.force_login(self.user)
        self.dev = make_device("bench2")
        self.host = make_device("bench3", role="host")
        self.board = Board.objects.create(
            device=self.dev, setup=Setup.objects.get(slug="soc-sdmux"), exporter_host=self.host, state="active"
        )
        now = timezone.now()
        CheckResult.objects.create(
            device=self.dev, level=1, status="drift", checked_at=now,
            items=[{"kind": "uart", "item": "Console", "status": "drift", "message": "no serial path"}],
        )
        CheckResult.objects.create(device=self.dev, level=2, status="pass", checked_at=now, items=[])
        self.proposal = ProposedChange.objects.create(
            board_name="bench2", device=self.dev, host="bench3", fingerprint="f1", summary="Set carrier",
            found={"carrier": "zcu102"}, netbox={"carrier": None}, applicable=True,
            ops=[{"op": "set_custom_field", "model": "dcim.device", "id": self.dev.pk,
                  "field": "carrier", "before": None, "after": "zcu102"}],
        )

    def test_board_list_renders(self):
        r = self.client.get(reverse("plugins:netbox_dut:board_list"))
        self.assertContains(r, "bench2")
        self.assertContains(r, "Drift")

    def test_board_list_has_apply_column(self):
        self.board.managed = True
        self.board.apply_status = "pending"
        self.board.save()
        html = self.client.get(reverse("plugins:netbox_dut:board_list")).content.decode()
        self.assertRegex(html, r"(?s)<th[^>]*>(?:(?!</th>).)*?>\s*Apply\s*<")
        row = next(r for r in html.split("<tr") if "bench2" in r and "badge" in r)
        self.assertIn('<span class="badge text-bg-orange">Pending</span>', row)

    def test_board_page_apply_panel_unmanaged_offers_manage(self):
        r = self.client.get(self.board.get_absolute_url())
        self.assertRegex(r.content.decode(), r'<h2 class="card-header">Apply</h2>')
        self.assertContains(r, '<span class="badge text-bg-gray">Not managed</span>', html=False)
        self.assertContains(r, 'id="dut-manage"')
        self.assertContains(r, reverse("plugins:netbox_dut:board_manage", args=[self.board.pk]))
        self.assertNotContains(r, reverse("plugins:netbox_dut:board_unmanage", args=[self.board.pk]))

    def test_board_page_apply_panel_managed(self):
        self.board.managed = True
        self.board.apply_status = "failed"
        self.board.apply_message = "exporter <b>did not</b> come back"
        self.board.applied_hash = "sha256:abc123"
        self.board.applied_at = timezone.now()
        self.board.save()
        r = self.client.get(self.board.get_absolute_url())
        self.assertContains(r, '<h2 class="card-header">Apply</h2>')
        self.assertContains(r, '<span class="badge text-bg-red">Failed</span>')
        self.assertContains(r, "exporter &lt;b&gt;did not&lt;/b&gt; come back")
        self.assertNotContains(r, "<b>did not</b>")
        self.assertContains(r, '<code class="text-break">sha256:abc123</code>')
        self.assertContains(r, timezone.localtime(self.board.applied_at).strftime("%Y-%m-%d %H:%M"))
        self.assertNotContains(r, "Current spec hash")
        self.assertContains(r, 'id="dut-unmanage"')
        self.assertContains(r, reverse("plugins:netbox_dut:board_unmanage", args=[self.board.pk]))
        self.assertContains(r, "confirm(")
        self.assertNotContains(r, "reverts it on its next run")

    def test_board_detail_and_setup_pages(self):
        self.assertContains(self.client.get(self.board.get_absolute_url()), "soc-sdmux")
        self.assertEqual(self.client.get(reverse("plugins:netbox_dut:setup_list")).status_code, 200)
        self.assertEqual(self.client.get(self.board.setup.get_absolute_url()).status_code, 200)

    def test_proposal_list_and_detail(self):
        self.assertContains(self.client.get(reverse("plugins:netbox_dut:proposedchange_list")), "Set carrier")
        r = self.client.get(self.proposal.get_absolute_url())
        self.assertContains(r, "zcu102")
        self.assertContains(r, "Apply")

    def test_describe_op_names_device_and_port(self):
        port = ConsoleServerPort.objects.create(device=self.host, name="bench2-uart")
        line = describe_op({"op": "set_custom_field", "model": "dcim.consoleserverport", "id": port.pk,
                            "field": "labgrid_serial_path", "before": None, "after": "/dev/x"})
        self.assertEqual(line, "Set labgrid_serial_path on bench3 / bench2-uart to /dev/x (now unset)")
        line = describe_op({"op": "set_custom_field", "model": "dcim.device", "id": self.dev.pk,
                            "field": "carrier", "before": None, "after": "zcu102"})
        self.assertEqual(line, "Set carrier on bench2 to zcu102 (now unset)")
        line = describe_op({"op": "set_primary_ip", "id": self.dev.pk, "before": "192.0.2.95", "after": "192.0.2.157/22"})
        self.assertEqual(line, "Set primary IP on bench2 to 192.0.2.157/22 (now 192.0.2.95)")
        line = describe_op({"op": "set_custom_field", "model": "dcim.device", "id": 999999,
                            "field": "carrier", "before": None, "after": "x"})
        self.assertIn("device #999999", line)
        r = self.client.get(self.proposal.get_absolute_url())
        self.assertContains(r, "Set carrier on bench2")

    def test_proposal_apply_post_redirects(self):
        url = reverse("plugins:netbox_dut:proposedchange_apply", args=[self.proposal.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        r = self.client.post(url)
        self.assertRedirects(r, self.proposal.get_absolute_url())
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, ProposalStatusChoices.APPLIED)
        self.dev.refresh_from_db()
        self.assertEqual(self.dev.custom_field_data["carrier"], "zcu102")

    def test_proposal_apply_stale_shows_message(self):
        self.dev.custom_field_data["carrier"] = "by-hand"
        self.dev.save()
        r = self.client.post(reverse("plugins:netbox_dut:proposedchange_apply", args=[self.proposal.pk]), follow=True)
        self.assertContains(r, "changed")
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, ProposalStatusChoices.STALE)

    def test_apply_bad_state_is_error_message(self):
        p = ProposedChange.objects.create(
            board_name="bench2", device=self.dev, fingerprint="bad", summary="bad state", applicable=True,
            ops=[{"op": "set_board", "board": "bench2", "fields": {"state": "bogus"}, "before": {"state": "active"}}],
        )
        r = self.client.post(reverse("plugins:netbox_dut:proposedchange_apply", args=[p.pk]), follow=True)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Not applied")
        p.refresh_from_db()
        self.assertEqual(p.status, ProposalStatusChoices.OPEN)
        self.board.refresh_from_db()
        self.assertEqual(self.board.state, "active")

    def test_proposal_apply_needs_permission(self):
        nobody = User.objects.create_user("nobody", password="x")
        self.client.force_login(nobody)
        r = self.client.post(reverse("plugins:netbox_dut:proposedchange_apply", args=[self.proposal.pk]))
        self.assertEqual(r.status_code, 403)
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, ProposalStatusChoices.OPEN)

    def test_proposal_dismiss(self):
        r = self.client.post(reverse("plugins:netbox_dut:proposedchange_dismiss", args=[self.proposal.pk]))
        self.assertRedirects(r, self.proposal.get_absolute_url())
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, ProposalStatusChoices.DISMISSED)

    def test_apply_hidden_when_not_applicable(self):
        self.proposal.applicable = False
        self.proposal.save()
        r = self.client.get(self.proposal.get_absolute_url())
        self.assertNotContains(r, "/apply/")

    def _cable_console(self):
        cp = ConsolePort.objects.create(device=self.dev, name="Console")
        csp = ConsoleServerPort.objects.create(device=self.host, name="ttyUSB0")
        Cable.objects.create(a_terminations=[cp], b_terminations=[csp])

    def test_connections_tab_shows_board_panel(self):
        self._cable_console()
        r = self.client.get(f"/dcim/devices/{self.dev.pk}/connections/")
        self.assertContains(r, "soc-sdmux")
        self.assertContains(r, "bench3")
        self.assertContains(r, "dut-st-drift")
        self.assertContains(r, self.proposal.get_absolute_url())
        self.assertNotContains(r, "/places/bench2")

    @override_settings(PLUGINS_CONFIG={"netbox_dut": {"coordinator_url": "http://coord:8000"}})
    def test_connections_tab_coordinator_link(self):
        r = self.client.get(f"/dcim/devices/{self.dev.pk}/connections/")
        self.assertContains(r, "http://coord:8000/places/bench2")

    def test_connections_tab_without_board(self):
        other = make_device("bench4")
        self.assertEqual(self.client.get(f"/dcim/devices/{other.pk}/connections/").status_code, 200)

    def test_hosts_page_flags_stale_agent(self):
        now = timezone.now()
        HostScan.objects.create(host="fresh-host", agent_version="0.1", scanned_at=now)
        HostScan.objects.create(host="old-host", agent_version="0.1", scanned_at=now - timedelta(hours=2))
        r = self.client.get(reverse("plugins:netbox_dut:hosts"))
        self.assertContains(r, "fresh-host")
        self.assertContains(r, "old-host")
        self.assertContains(r, "dut-host-stale", count=1)
