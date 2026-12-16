from datetime import timedelta
from unittest import mock
from urllib.error import HTTPError

from django.test import TestCase, override_settings
from django.utils import timezone

from dcim.models import (
    Cable,
    ConsolePort,
    ConsolePortTemplate,
    ConsoleServerPort,
    Device,
    DeviceRole,
    DeviceType,
    Interface,
    InterfaceTemplate,
    Manufacturer,
    PowerOutlet,
    PowerPort,
    PowerPortTemplate,
    Site,
)
from ipam.models import IPAddress, Prefix
from users.models import User

from netbox_dut.choices import ProposalStatusChoices
from netbox_dut.models import HostScan, ProposedChange
from netbox_dut.onboard import lab
from netbox_dut.onboard.rules import PortInfo


def make_device(name, role="dut"):
    site, _ = Site.objects.get_or_create(name="s", slug="s")
    mfr, _ = Manufacturer.objects.get_or_create(name="m", slug="m")
    dtype, _ = DeviceType.objects.get_or_create(manufacturer=mfr, model="t", slug="t")
    r, _ = DeviceRole.objects.get_or_create(name=role, slug=role)
    return Device.objects.create(name=name, site=site, device_type=dtype, role=r)


def cable(a, b):
    c = Cable(a_terminations=[a], b_terminations=[b])
    c.save()
    return c


class LabTests(TestCase):
    def test_device_name_taken_case_insensitive(self):
        make_device("Bench2")
        self.assertTrue(lab.device_name_taken("bench2"))
        self.assertFalse(lab.device_name_taken("bench9"))

    def test_place_exists_without_coordinator_is_none(self):
        self.assertIsNone(lab.place_exists("bench2"))

    @override_settings(PLUGINS_CONFIG={"netbox_dut": {"coordinator_url": "http://coord:8000/"}})
    def test_place_exists_404_false(self):
        err = HTTPError("http://coord:8000/api/places/bench2", 404, "nf", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=err) as m:
            self.assertIs(lab.place_exists("bench2"), False)
        self.assertEqual(m.call_args.args[0], "http://coord:8000/api/places/bench2")
        self.assertEqual(m.call_args.kwargs["timeout"], 3)

    @override_settings(PLUGINS_CONFIG={"netbox_dut": {"coordinator_url": "http://coord:8000"}})
    def test_place_exists_200_true_and_other_none(self):
        resp = mock.MagicMock()
        resp.status = 200
        resp.__enter__.return_value = resp
        with mock.patch("urllib.request.urlopen", return_value=resp):
            self.assertIs(lab.place_exists("bench2"), True)
        with mock.patch("urllib.request.urlopen", side_effect=HTTPError("u", 500, "x", {}, None)):
            self.assertIsNone(lab.place_exists("bench2"))
        with mock.patch("urllib.request.urlopen", side_effect=OSError("down")):
            self.assertIsNone(lab.place_exists("bench2"))

    def test_adoption_url(self):
        dev = make_device("bench2")
        self.assertIsNone(lab.adoption_url("bench2"))
        p = ProposedChange.objects.create(board_name="bench2", device=dev, kind="adopt", fingerprint="f")
        self.assertEqual(lab.adoption_url("bench2"), p.get_absolute_url())
        p.status = ProposalStatusChoices.APPLIED
        p.save()
        self.assertIsNone(lab.adoption_url("bench2"))

    def test_free_outlets_excludes_cabled(self):
        board = make_device("b1")
        pdu = make_device("pdu-2", role="labgrid-power")
        pdu.custom_field_data["labgrid_power"] = {"type": "tasmota", "host": "t"}
        pdu.save()
        other = make_device("pdu-3", role="host")
        free = PowerOutlet.objects.create(device=pdu, name="1")
        used = PowerOutlet.objects.create(device=pdu, name="2")
        PowerOutlet.objects.create(device=other, name="1")
        pp = PowerPort.objects.create(device=board, name="Power 1")
        cable(used, pp)
        # outlets counts every outlet on the device, cabled ones too (what agent render is told);
        # cabled names what the device's other outlets feed
        self.assertEqual(lab.free_outlets(), [
            lab.FreeOutlet(free.pk, "pdu-2", "1", "tasmota", 2, ("b1",), {"type": "tasmota", "host": "t"})
        ])
        self.assertEqual(lab.free_outlets()[0].label, "pdu-2 / 1")
        # what the other outlets feed is named only if the user can view it
        nobody = User.objects.create_user("nobody", password="x")
        self.assertEqual(lab.free_outlets(nobody)[0].cabled, ("another device",))

    def test_outlet_templates(self):
        from dcim.models import DeviceType, Manufacturer, PowerOutletTemplate

        mfr = Manufacturer.objects.create(name="Kasa", slug="kasa")
        strip = DeviceType.objects.create(manufacturer=mfr, model="HS300", slug="hs300")
        for n in ("2", "10", "1"):
            PowerOutletTemplate.objects.create(device_type=strip, name=n)
        self.assertEqual(lab.outlet_templates(strip.pk), ["1", "2", "10"])

    def test_netbox_serial_paths_maps_to_board(self):
        pc = make_device("pc", role="labgrid-console-server")
        board = make_device("b1")
        csp = ConsoleServerPort.objects.create(device=pc, name="p1")
        csp.custom_field_data["labgrid_serial_path"] = "/dev/serial/by-id/x"
        csp.save()
        lone = ConsoleServerPort.objects.create(device=pc, name="p2")
        lone.custom_field_data["labgrid_serial_path"] = "/dev/serial/by-id/y"
        lone.save()
        ConsoleServerPort.objects.create(device=pc, name="p3")
        cable(csp, ConsolePort.objects.create(device=board, name="UART"))
        self.assertEqual(
            lab.netbox_serial_paths(), {"/dev/serial/by-id/x": "b1", "/dev/serial/by-id/y": ""}
        )
        self.assertEqual(lab.uncabled_pc_port(pc.pk, "/dev/serial/by-id/y"), lone.pk)
        self.assertIsNone(lab.uncabled_pc_port(pc.pk, "/dev/serial/by-id/x"))

    def test_netbox_jtag_serials_maps_to_board(self):
        pc = make_device("pc", role="labgrid-console-server")
        board = make_device("b1")
        a = ConsoleServerPort.objects.create(device=pc, name="p1", description="SER1")
        ConsoleServerPort.objects.create(device=pc, name="p2", description="SER2")
        ConsoleServerPort.objects.create(device=pc, name="p3")
        cable(a, ConsolePort.objects.create(device=board, name="JTAG"))
        self.assertEqual(lab.netbox_jtag_serials(), {"SER1": "b1", "SER2": ""})

    def test_netbox_jtag_serials_on_any_device(self):
        # a PC offered because it has an agent scan need not have the console-server role
        pc = make_device("scanbox", role="host")
        board = make_device("b2")
        a = ConsoleServerPort.objects.create(device=pc, name="p1", description="SER9")
        cable(a, ConsolePort.objects.create(device=board, name="JTAG"))
        self.assertEqual(lab.netbox_jtag_serials(), {"SER9": "b2"})

    def test_netbox_jtag_serials_from_the_serial_path_field(self):
        # the wizard keeps the serial in labgrid_serial_path; a UART's device path is not a serial
        pc = make_device("pc", role="labgrid-console-server")
        board = make_device("b3")
        a = ConsoleServerPort.objects.create(device=pc, name="p1")
        a.custom_field_data["labgrid_serial_path"] = "SER7"
        a.save()
        u = ConsoleServerPort.objects.create(device=pc, name="p2")
        u.custom_field_data["labgrid_serial_path"] = "/dev/serial/by-id/usb-u"
        u.save()
        cable(a, ConsolePort.objects.create(device=board, name="JTAG"))
        cable(u, ConsolePort.objects.create(device=board, name="UART"))
        self.assertEqual(lab.netbox_jtag_serials(), {"SER7": "b3"})

    def test_netbox_muxes(self):
        mux = make_device("mux1", role="labgrid-sd-mux")
        mux.serial = "USB123"
        mux.save()
        board = make_device("b1")
        dut = Interface.objects.create(device=mux, name="DUT", type="other")
        sd = Interface.objects.create(device=board, name="SD", type="other")
        self.assertEqual(lab.netbox_muxes(), {"USB123": (mux.pk, dut.pk, "")})
        cable(dut, sd)
        self.assertEqual(lab.netbox_muxes(), {"USB123": (mux.pk, dut.pk, "b1")})

    def test_ip_status_assigned_elsewhere(self):
        dev = make_device("other")
        iface = Interface.objects.create(device=dev, name="eth0", type="other")
        ip = IPAddress.objects.create(address="192.0.2.5/24", assigned_object=iface)
        st = lab.ip_status("192.0.2.5/24")
        self.assertEqual(st["assigned_to"], "other / eth0")
        self.assertEqual(st["existing_id"], ip.pk)

    def test_ip_status_in_prefix(self):
        pfx = Prefix.objects.create(prefix="192.0.2.0/24")
        st = lab.ip_status("192.0.2.7/24")
        self.assertTrue(st["in_prefix"])
        self.assertEqual(st["prefixes"], [(pfx.pk, "192.0.2.0/24")])
        self.assertIsNone(st["assigned_to"])
        self.assertIsNone(st["existing_id"])
        st = lab.ip_status("198.51.100.7/24")
        self.assertFalse(st["in_prefix"])
        self.assertEqual(st["prefixes"], [])

    def test_next_free(self):
        pfx = Prefix.objects.create(prefix="10.1.0.0/24")
        IPAddress.objects.create(address="10.1.0.1/24")
        self.assertEqual(lab.next_free(pfx.pk), "10.1.0.2/24")
        self.assertIsNone(lab.next_free(99999))

    def test_type_ports_order(self):
        dt = make_device("x").device_type
        PowerPortTemplate.objects.create(device_type=dt, name="Power 1")
        ConsolePortTemplate.objects.create(device_type=dt, name="UART0")
        ConsolePortTemplate.objects.create(device_type=dt, name="JTAG")
        InterfaceTemplate.objects.create(device_type=dt, name="eth0", type="1000base-t")
        self.assertEqual(
            lab.type_ports(dt.pk),
            [
                PortInfo("Power 1", "powerport"),
                PortInfo("JTAG", "consoleport"),
                PortInfo("UART0", "consoleport"),
                PortInfo("eth0", "interface"),
            ],
        )

    def test_missing_permissions_lists_names(self):
        user = User.objects.create_user("u", "u@example.com", "x")
        missing = lab.missing_permissions(user, new_pc=False, new_plug=True, new_mux=False)
        self.assertEqual(missing, lab.PATH_PERMS + ["dcim.add_poweroutlet"])
        self.assertNotIn("dcim.add_poweroutlet", lab.missing_permissions(user, new_pc=False, new_plug=False, new_mux=False))
        self.assertEqual(lab.missing_permissions(user, new_pc=False, new_plug=False, new_mux=False, reuse_ip=True),
                         lab.PATH_PERMS + ["ipam.change_ipaddress"])
        root = User.objects.create_superuser("root", "r@example.com", "x")
        self.assertEqual(lab.missing_permissions(root, new_pc=True, new_plug=True, new_mux=True), [])

    def test_role_exists_and_custom_field_values(self):
        make_device("b1")
        self.assertTrue(lab.role_exists("dut"))
        self.assertFalse(lab.role_exists("nope"))
        d = Device.objects.get(name="b1")
        d.custom_field_data["carrier"] = "zcu102"
        d.save()
        self.assertEqual(lab.custom_field_values("carrier"), ["zcu102"])

    def test_pc_choices_include_scanned_device_without_role(self):
        pc = make_device("pc1", role="labgrid-console-server")
        scanned = make_device("scanbox", role="host")
        make_device("plain", role="host")
        HostScan.objects.create(host="scanbox", scanned_at=timezone.now() - timedelta(minutes=5))
        got = {i: (label, at) for i, label, at in lab.pc_choices()}
        self.assertEqual(set(got), {pc.pk, scanned.pk})
        self.assertIn("agent seen 5 min ago", got[scanned.pk][0])
        self.assertIsNotNone(got[scanned.pk][1])
        self.assertIn("no agent report yet", got[pc.pk][0])
        self.assertIsNone(got[pc.pk][1])

    def test_pc_scan(self):
        d = make_device("scanbox", role="host")
        self.assertEqual(lab.pc_scan(d.pk), (None, None))
        now = timezone.now()
        HostScan.objects.create(host="scanbox", scanned_at=now, hardware={"a": 1})
        self.assertEqual(lab.pc_scan(d.pk), ({"a": 1}, now))

    def test_ip_status_duplicate_prefers_assigned(self):
        IPAddress.objects.create(address="192.0.2.9/24")
        dev = make_device("other")
        iface = Interface.objects.create(device=dev, name="eth0", type="other")
        assigned = IPAddress.objects.create(address="192.0.2.9/24", assigned_object=iface)
        st = lab.ip_status("192.0.2.9/24")
        self.assertEqual(st["assigned_to"], "other / eth0")
        self.assertEqual(st["existing_id"], assigned.pk)

    def test_ip_status_unassigned_only(self):
        ip = IPAddress.objects.create(address="192.0.2.10/24")
        st = lab.ip_status("192.0.2.10/24")
        self.assertIsNone(st["assigned_to"])
        self.assertEqual(st["existing_id"], ip.pk)

    def test_jtag_serials_no_overwrite_and_blank_skipped(self):
        pc = make_device("pc", role="labgrid-console-server")
        board = make_device("b1")
        a = ConsoleServerPort.objects.create(device=pc, name="a", description="SER1")
        ConsoleServerPort.objects.create(device=pc, name="b", description="SER1")
        ConsoleServerPort.objects.create(device=pc, name="c", description="  ")
        cable(a, ConsolePort.objects.create(device=board, name="jtag"))
        self.assertEqual(lab.netbox_jtag_serials(), {"SER1": "b1"})

    def test_serial_paths_no_overwrite(self):
        pc = make_device("pc", role="labgrid-console-server")
        board = make_device("b1")
        a = ConsoleServerPort.objects.create(device=pc, name="a")
        b = ConsoleServerPort.objects.create(device=pc, name="b")
        for p in (a, b):
            p.custom_field_data["labgrid_serial_path"] = "/dev/serial/by-id/x"
            p.save()
        cable(a, ConsolePort.objects.create(device=board, name="UART"))
        self.assertEqual(lab.netbox_serial_paths(), {"/dev/serial/by-id/x": "b1"})

    def test_prefix_choices(self):
        site = Site.objects.create(name="s1", slug="s1")
        other = Site.objects.create(name="s2", slug="s2")
        Prefix.objects.create(prefix="10.1.0.0/24", scope=site, description="lab")
        Prefix.objects.create(prefix="10.2.0.0/24", scope=other)
        Prefix.objects.create(prefix="10.3.0.0/24")
        self.assertEqual([l for _, l in lab.prefix_choices(None)], ["10.1.0.0/24 (lab)", "10.2.0.0/24", "10.3.0.0/24"])
        self.assertEqual([l for _, l in lab.prefix_choices(site.pk)], ["10.1.0.0/24 (lab)", "10.3.0.0/24"])

    def test_pc_choices_unnamed_device(self):
        d = make_device("x", role="labgrid-console-server")
        Device.objects.filter(pk=d.pk).update(name=None)
        self.assertIn(f"device {d.pk}", lab.pc_choices()[0][1])
