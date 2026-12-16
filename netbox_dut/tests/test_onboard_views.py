import re
from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from dcim.models import (
    ConsolePortTemplate,
    Device,
    DeviceRole,
    DeviceType,
    InterfaceTemplate,
    Manufacturer,
    PowerOutlet,
    PowerOutletTemplate,
    PowerPortTemplate,
    Site,
)
from ipam.models import Prefix
from users.models import User

from netbox_dut.models import Board, CheckResult, HostScan, Setup
from netbox_dut.onboard import draft as drafts
from netbox_dut.onboard import lab
from netbox_dut.onboard.execute import PlanError
from netbox_dut.onboard.forms import FORMS, PCStepForm, WiringStepForm
from netbox_dut.onboard.plan import build_plan
from netbox_dut.onboard.views import plan_digest

FREE = "/dev/serial/by-id/usb-FTDI_free-if01-port0"
USED = "/dev/serial/by-id/usb-FTDI_used-if01-port0"


def step_url(step):
    return reverse("plugins:netbox_dut:add_board_step", args=[step])


TYPED_PATH = "/dev/serial/by-id/usb-FTDI_typed-if00-port0"
FREE_ADAPTER = {"link": FREE, "tty": "ttyUSB1", "adapter": "FT4232H", "serial": "FREE1", "used_by": ""}
USED_ADAPTER = {"link": USED, "tty": "ttyUSB2", "adapter": "FT4232H", "serial": "USED1", "used_by": "other-board.yaml"}


def hardware(jtag=True, vivado=True, serial=None, sdmuxes=()):
    return {
        "serial": [FREE_ADAPTER, USED_ADAPTER] if serial is None else serial,
        "jtag": [{"name": "Digilent HS3", "usb_id": "0403:6014", "serial": "J1"}] if jtag else [],
        "sdmuxes": list(sdmuxes),
        "vivado": [{"path": "/opt/Xilinx/Vivado/2023.2", "xsdb": True}] if vivado else [],
        "jtag_users": [],
        "sdmux_users": [],
    }


class WizardViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.site = Site.objects.create(name="Lab", slug="lab")
        mfr = Manufacturer.objects.create(name="M", slug="m")
        cls.roles = {s: DeviceRole.objects.create(name=s, slug=s)
                     for s in ("dut", "labgrid-console-server", "labgrid-power", "labgrid-sd-mux")}
        cls.board_type = DeviceType.objects.create(manufacturer=mfr, model="ZCU102", slug="zcu102")
        PowerPortTemplate.objects.create(device_type=cls.board_type, name="Power 1")
        ConsolePortTemplate.objects.create(device_type=cls.board_type, name="UART0")
        ConsolePortTemplate.objects.create(device_type=cls.board_type, name="JTAG")
        InterfaceTemplate.objects.create(device_type=cls.board_type, name="eth0", type="1000base-t")
        cls.pc_type = DeviceType.objects.create(manufacturer=mfr, model="Mini PC", slug="mini-pc")
        cls.plug_type = DeviceType.objects.create(manufacturer=mfr, model="Plug", slug="plug")
        cls.pc = cls.make_pc("lab-pc", hardware())
        pdu = Device.objects.create(name="pdu-1", site=cls.site, device_type=cls.plug_type,
                                    role=cls.roles["labgrid-power"],
                                    custom_field_data={"labgrid_power": {"type": "apc", "address": "pdu1"}})
        cls.outlet = PowerOutlet.objects.create(device=pdu, name="3")
        Prefix.objects.create(prefix="192.0.2.0/24")
        cls.jtag_setup = Setup.objects.get(slug="zynqmp-jtag")
        cls.rpi_setup = Setup.objects.get(slug="rpi-ssh")
        cls.superuser = User.objects.create_superuser("root", "r@example.com", "x")

    @classmethod
    def make_pc(cls, name, hw, age=timedelta(minutes=2)):
        pc = Device.objects.create(name=name, site=cls.site, device_type=cls.pc_type,
                                   role=cls.roles["labgrid-console-server"])
        if hw is not None:
            HostScan.objects.create(host=name, device=pc, scanned_at=timezone.now() - age, hardware=hw)
        return pc

    def setUp(self):
        self.client.force_login(self.superuser)

    # -- helpers ---------------------------------------------------------------------------

    def draft(self):
        return self.client.session.get(drafts.KEY)

    def post(self, step, data, follow=False):
        return self.client.post(step_url(step), data, follow=follow)

    def board_data(self, **over):
        d = {"name": "zcu102-b", "device_type": self.board_type.pk, "carrier": "ZCU102", "chip": "AD9081",
             "site": self.site.pk, "role": "dut", "runner_label": ""}
        d.update(over)
        return d

    def wiring_data(self, **over):
        d = {"power_port": "Power 1", "power_mode": "outlet", "power_outlet": self.outlet.pk,
             "uart_port": "UART0", "uart_path": FREE, "jtag_port": "JTAG", "jtag_serial": "J1",
             "ethernet_port": "eth0", "ethernet_address": "192.0.2.87/24"}
        d.update(over)
        return d

    def create(self, follow=False, digest=None):
        """Press Create on the Review as shown for the current draft (its plan digest)."""
        if digest is None:
            digest = plan_digest(build_plan(self.draft()))
        return self.client.post(reverse("plugins:netbox_dut:add_board_create"), {"digest": digest}, follow=follow)

    def complete_to_review(self):
        self.assertRedirects(self.post("board", self.board_data()), step_url("pc"), fetch_redirect_response=False)
        r = self.post("pc", {"mode": "existing", "device": self.pc.pk})
        self.assertRedirects(r, step_url("setup"), fetch_redirect_response=False)
        r = self.post("setup", {"setup": self.jtag_setup.pk, f"tv__{self.jtag_setup.pk}__root_target": "1"})
        self.assertRedirects(r, step_url("wiring"), fetch_redirect_response=False)
        r = self.post("wiring", self.wiring_data())
        self.assertRedirects(r, step_url("review"), fetch_redirect_response=False)

    # -- tests -----------------------------------------------------------------------------

    def test_start_redirects_to_board_step(self):
        r = self.client.get(reverse("plugins:netbox_dut:add_board"))
        self.assertRedirects(r, step_url("board"), fetch_redirect_response=False)

    def test_board_step_blocks_taken_name(self):
        Device.objects.create(name="zcu102-b", site=self.site, device_type=self.board_type, role=self.roles["dut"])
        r = self.post("board", self.board_data())
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "A device named zcu102-b already exists in NetBox.")
        self.assertIsNone(self.draft())

    def test_warning_needs_ack(self):
        with mock.patch("netbox_dut.onboard.lab.place_exists", return_value=True):
            r = self.post("board", self.board_data())
            self.assertEqual(r.status_code, 200)
            self.assertContains(r, 'name="ack_place_exists"')
            self.assertContains(r, "A labgrid place named zcu102-b already exists")
            r = self.post("board", self.board_data(ack_place_exists="on"))
        self.assertRedirects(r, step_url("pc"), fetch_redirect_response=False)
        self.assertIn("place_exists", self.draft()["acks"])
        self.assertEqual(self.draft()["board"]["carrier"], "zcu102")

    def test_new_pc_path_without_scan_shows_typed_serial_field(self):
        self.post("board", self.board_data())
        r = self.post("pc", {"mode": "new", "name": "lab-pc-9", "device_type": self.pc_type.pk, "site": self.site.pk})
        self.assertRedirects(r, step_url("setup"), fetch_redirect_response=False)
        self.post("setup", {"setup": self.rpi_setup.pk})
        r = self.client.get(step_url("wiring"))
        self.assertEqual(r.status_code, 200)
        self.assertRegex(r.content.decode(), r'<input type="text" name="uart_path_typed"')
        self.assertNotContains(r, 'name="uart_path"')
        r = self.post("wiring", self.wiring_data(uart_path="", uart_path_typed="/dev/ttyUSB0"))
        self.assertContains(r, "these numbers change across reboots")

    def test_setup_greyed_without_jtag_needs_ack(self):
        bare = self.make_pc("bare-pc", hardware(jtag=False, vivado=False))
        self.post("board", self.board_data())
        self.post("pc", {"mode": "existing", "device": bare.pk})
        r = self.client.get(step_url("setup"))
        self.assertContains(r, "dut-unfit")
        self.assertContains(r, "PC scan found no jtag, vivado")
        r = self.post("setup", {"setup": self.jtag_setup.pk})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'name="ack_setup_fit"')
        r = self.post("setup", {"setup": self.jtag_setup.pk, "ack_setup_fit": "on"})
        self.assertRedirects(r, step_url("wiring"), fetch_redirect_response=False)

    def test_wiring_disables_used_adapter(self):
        self.post("board", self.board_data())
        self.post("pc", {"mode": "existing", "device": self.pc.pk})
        self.post("setup", {"setup": self.jtag_setup.pk})
        r = self.client.get(step_url("wiring"))
        html = r.content.decode()
        self.assertRegex(html, rf'<option value="{re.escape(USED)}"[^>]*disabled[^>]*>[^<]*used by other-board.yaml')
        self.assertNotRegex(html, rf'<option value="{re.escape(FREE)}"[^>]*disabled')
        r = self.post("wiring", self.wiring_data(uart_path=USED))
        self.assertContains(r, "That adapter is used by other-board.yaml; pick another.")

    def test_changing_pc_invalidates_wiring(self):
        self.complete_to_review()
        other = self.make_pc("lab-pc-2", hardware())
        r = self.post("pc", {"mode": "existing", "device": other.pk})
        self.assertRedirects(r, step_url("setup"), fetch_redirect_response=False)
        self.assertIn("wiring", self.draft()["stale"])
        self.assertIn("setup", self.draft()["stale"])
        r = self.client.get(step_url("review"))
        self.assertRedirects(r, step_url("setup"), fetch_redirect_response=False)
        self.post("setup", {"setup": self.jtag_setup.pk, f"tv__{self.jtag_setup.pk}__root_target": "1"})
        r = self.client.get(step_url("review"), follow=True)
        self.assertEqual(r.redirect_chain[-1][0], step_url("wiring"))
        self.assertContains(r, "check again", status_code=200)
        # the old PC's serial choice is not silently reused: the new submit decides the PC port
        self.post("wiring", self.wiring_data())
        self.assertNotIn("wiring", self.draft()["stale"])
        self.assertEqual(self.draft()["wiring"]["uart"]["pc_port"], None)

    def test_review_lists_plan_texts(self):
        self.complete_to_review()
        r = self.client.get(step_url("review"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Create device <strong>zcu102-b</strong> (ZCU102) at Lab")
        self.assertContains(r, "Add console server port <strong>zcu102-b-uart</strong> to <strong>lab-pc</strong>, "
                               f"path <code>{FREE}</code>")
        self.assertContains(r, "Cable <strong>zcu102-b / Power 1</strong> ↔ <strong>pdu-1 / 3</strong>")
        self.assertContains(r, "Assign <strong>192.0.2.87/24</strong>")
        self.assertContains(r, 'action="/plugins/dut/add-board/create/"')

    def test_review_repeats_acknowledged_warnings(self):
        with mock.patch("netbox_dut.onboard.lab.place_exists", return_value=True):
            self.post("board", self.board_data(ack_place_exists="on"))
            self.post("pc", {"mode": "existing", "device": self.pc.pk})
            self.post("setup", {"setup": self.jtag_setup.pk})
            self.post("wiring", self.wiring_data())
            r = self.client.get(step_url("review"))
        self.assertContains(r, "A labgrid place named zcu102-b already exists on the coordinator.")

    def test_create_makes_board_and_redirects_to_finish(self):
        self.complete_to_review()
        r = self.create()
        board = Board.objects.get(device__name="zcu102-b")
        self.assertRedirects(r, reverse("plugins:netbox_dut:board_finish", args=[board.pk]), fetch_redirect_response=False)
        self.assertEqual(board.state, "onboarding")
        self.assertEqual(board.exporter_host, self.pc)
        self.assertEqual(board.template_vars, {"root_target": 1})
        self.assertEqual(board.device.custom_field_data["daughter_board"], "ad9081")
        self.assertIsNone(self.draft())

    def test_create_plan_error_returns_to_step(self):
        self.complete_to_review()
        with mock.patch("netbox_dut.onboard.views.execute", side_effect=PlanError("wiring", "pdu-1 / 3 is already cabled")):
            r = self.create(follow=True)
        self.assertEqual(r.redirect_chain[0][0], step_url("wiring"))
        self.assertContains(r, "pdu-1 / 3 is already cabled")
        self.assertFalse(Board.objects.exists())
        self.assertIn("wiring", self.draft()["stale"])

    def test_create_revalidates_name_taken_meanwhile(self):
        self.complete_to_review()
        Device.objects.create(name="zcu102-b", site=self.site, device_type=self.board_type, role=self.roles["dut"])
        r = self.create(follow=True)
        self.assertEqual(r.redirect_chain[0][0], step_url("board"))
        self.assertContains(r, "A device named zcu102-b already exists in NetBox.")
        self.assertFalse(Board.objects.exists())

    def test_create_revalidates_outlet_taken_meanwhile(self):
        self.complete_to_review()
        from dcim.models import Cable, PowerPort

        stray = Device.objects.create(name="stray", site=self.site, device_type=self.plug_type, role=self.roles["dut"])
        Cable(a_terminations=[PowerPort.objects.create(device=stray, name="in")], b_terminations=[self.outlet]).save()
        r = self.create(follow=True)
        self.assertEqual(r.redirect_chain[0][0], step_url("wiring"))
        self.assertContains(r, "That outlet is no longer free; pick another.")
        self.assertFalse(Device.objects.filter(name="zcu102-b").exists())

    def test_start_over_clears_draft(self):
        self.post("board", self.board_data())
        self.assertIsNotNone(self.draft())
        r = self.client.post(reverse("plugins:netbox_dut:add_board_reset"))
        self.assertRedirects(r, step_url("board"), fetch_redirect_response=False)
        self.assertIsNone(self.draft())

    def test_missing_permissions_listed(self):
        user = User.objects.create_user("plain", password="x")
        self.client.force_login(user)
        r = self.client.get(step_url("board"))
        self.assertEqual(r.status_code, 200)
        for perm in ("dcim.add_device", "dcim.add_cable", "ipam.add_ipaddress", "netbox_dut.add_board"):
            self.assertContains(r, f"<code>{perm}</code>")

    def test_later_step_redirects_until_earlier_done(self):
        r = self.client.get(step_url("wiring"))
        self.assertRedirects(r, step_url("board"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(step_url("nope")).status_code, 404)

    def test_new_plug_requires_fields_and_applies_defaults(self):
        self.post("board", self.board_data())
        self.post("pc", {"mode": "existing", "device": self.pc.pk})
        self.post("setup", {"setup": self.jtag_setup.pk})
        plug = dict(self.wiring_data(power_mode="new", power_outlet=""), power_plug_name="zcu102-b-power",
                    power_plug_device_type=self.plug_type.pk, power_plug_type="hid-relay")
        r = self.post("wiring", plug)
        self.assertContains(r, "udev ID_PATH of the USB device is needed for USB HID relay.")
        r = self.post("wiring", dict(plug, **{"power__hid-relay__match": "pci-0000:00:14.0-usb-0:2:1.0"}))
        self.assertRedirects(r, step_url("review"), fetch_redirect_response=False)
        self.assertEqual(self.draft()["wiring"]["power"]["plug"]["fields"],
                         {"match": "pci-0000:00:14.0-usb-0:2:1.0", "index": 1})

    def test_next_free_fills_address(self):
        prefix = Prefix.objects.get(prefix="192.0.2.0/24")
        r = self.client.get(reverse("plugins:netbox_dut:add_board_next_free", args=[prefix.pk]))
        self.assertContains(r, 'value="192.0.2.1/24"')
        self.assertContains(r, 'name="ethernet_address"')

    def test_every_field_has_help_text(self):
        entry = {"serial": "000000001111", "sg": "/dev/sg2", "disk": "/dev/sdb", "used_by": ""}
        HostScan.objects.filter(device=self.pc).update(hardware=hardware(sdmuxes=[entry]))
        self.complete_to_review()
        d = self.draft()
        d["setup"]["required"] = ["power", "uart", "jtag", "sd", "ethernet"]
        forms = [cls(draft=d, user=self.superuser) for cls in FORMS.values()]
        self.assertIsNotNone(forms[-1].sd_options)  # scan-mode SD
        optional = dict(d, setup=dict(d["setup"], required=["power", "uart"], optional=["jtag", "sd", "ethernet"]))
        forms.append(WiringStepForm(draft=optional, user=self.superuser))
        self.assertIn("sd_use", forms[-1].fields)
        new_pc = dict(d, pc={"mode": "new", "device": None, "name": "lab-pc-9",
                             "device_type": {"id": self.pc_type.pk, "label": "Mini PC"}, "site": None})
        forms.append(WiringStepForm(draft=new_pc, user=self.superuser))
        forms.append(PCStepForm(draft=new_pc, user=self.superuser))
        for form in forms:
            for name, field in form.fields.items():
                with self.subTest(form=type(form).__name__, field=name):
                    self.assertTrue(str(field.help_text).strip(), f"{name} has no help text")

    # -- fix round 1 -------------------------------------------------------------------------

    def to_wiring(self, pc, setup, **ack):
        self.post("board", self.board_data())
        self.assertRedirects(self.post("pc", {"mode": "existing", "device": pc.pk}), step_url("setup"),
                             fetch_redirect_response=False)
        r = self.post("setup", {"setup": setup.pk, **ack})
        self.assertRedirects(r, step_url("wiring"), fetch_redirect_response=False)

    def test_sd_setup_with_empty_scan_muxes_types_a_new_mux(self):
        pc = self.make_pc("nomux-pc", hardware(sdmuxes=()))
        self.to_wiring(pc, Setup.objects.get(slug="soc-sdmux"), ack_setup_fit="on")
        r = self.client.get(step_url("wiring"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'value="__new__"')
        self.assertContains(r, 'name="sd_serial"')
        data = dict(self.wiring_data(), sd_port="__create__", sd_mux="__new__", sd_mux_name="zcu102-b-sdmux",
                    sd_mux_device_type=self.plug_type.pk, sd_serial="000000004242", sd_sdmux_path="/dev/sg5",
                    sd_boot_partition="/dev/sdd1")
        self.assertRedirects(self.post("wiring", data), step_url("review"), fetch_redirect_response=False)
        mux = self.draft()["wiring"]["sd"]["new_mux"]
        self.assertEqual((mux["serial"], mux["sdmux"]), ("000000004242", {"sdmux_path": "/dev/sg5",
                                                                           "boot_partition": "/dev/sdd1"}))
        self.assertEqual(self.client.get(step_url("review")).status_code, 200)

    def test_sd_scan_lists_mux_and_still_offers_a_typed_new_one(self):
        entry = {"serial": "000000001111", "sg": "/dev/sg2", "disk": "/dev/disk/by-id/usb-mux-0:0", "used_by": ""}
        pc = self.make_pc("mux-pc", hardware(sdmuxes=[entry]))
        self.to_wiring(pc, Setup.objects.get(slug="soc-sdmux"))
        base = dict(self.wiring_data(), sd_port="__create__", sd_mux_name="zcu102-b-sdmux",
                    sd_mux_device_type=self.plug_type.pk)
        self.assertRedirects(self.post("wiring", dict(base, sd_mux="000000001111")), step_url("review"),
                             fetch_redirect_response=False)
        self.assertEqual(self.draft()["wiring"]["sd"]["new_mux"]["sdmux"],
                         {"sdmux_path": "/dev/sg2", "boot_partition": "/dev/disk/by-id/usb-mux-0:0-part1"})
        r = self.post("wiring", dict(base, sd_mux="__new__"))
        self.assertContains(r, "Needed for a new SD mux.")

    def test_uart_with_zero_adapters_types_the_path(self):
        pc = self.make_pc("noserial-pc", hardware(serial=[]))
        self.to_wiring(pc, self.jtag_setup)
        r = self.client.get(step_url("wiring"))
        self.assertContains(r, 'name="uart_path_typed"')
        self.assertNotContains(r, 'name="uart_path"')
        r = self.post("wiring", dict(self.wiring_data(uart_path=""), uart_path_typed=TYPED_PATH))
        self.assertRedirects(r, step_url("review"), fetch_redirect_response=False)
        self.assertContains(self.client.get(step_url("review")), TYPED_PATH)

    def test_uart_with_only_greyed_adapters_types_the_path(self):
        pc = self.make_pc("used-pc", hardware(serial=[USED_ADAPTER]))
        self.to_wiring(pc, self.jtag_setup)
        r = self.client.get(step_url("wiring"))
        self.assertContains(r, 'value="__typed__"')
        r = self.post("wiring", dict(self.wiring_data(uart_path="__typed__"), uart_path_typed="/dev/ttyACM0"))
        self.assertContains(r, "these numbers change across reboots")
        r = self.post("wiring", dict(self.wiring_data(uart_path="__typed__"), uart_path_typed=TYPED_PATH))
        self.assertRedirects(r, step_url("review"), fetch_redirect_response=False)
        self.assertTrue(self.draft()["wiring"]["uart"]["typed"])
        r = self.client.get(step_url("review"))
        self.assertContains(r, f"path <code>{TYPED_PATH}</code>")
        r = self.create()
        board = Board.objects.get(device__name="zcu102-b")
        self.assertRedirects(r, reverse("plugins:netbox_dut:board_finish", args=[board.pk]), fetch_redirect_response=False)

    def missing_role(self, slug):
        real = lab.role_exists
        return mock.patch("netbox_dut.onboard.lab.role_exists", side_effect=lambda s: s != slug and real(s))

    def test_new_pc_needs_console_server_role(self):
        self.post("board", self.board_data())
        with self.missing_role("labgrid-console-server"):
            r = self.post("pc", {"mode": "new", "name": "lab-pc-9", "device_type": self.pc_type.pk})
        self.assertContains(r, "Device role &#x27;labgrid-console-server&#x27; does not exist in NetBox")

    def test_new_plug_needs_power_role(self):
        self.to_wiring(self.pc, self.jtag_setup)
        data = dict(self.wiring_data(power_mode="new", power_outlet=""), power_plug_name="zcu102-b-power",
                    power_plug_device_type=self.plug_type.pk, power_plug_type="hid-relay",
                    **{"power__hid-relay__match": "pci-0000:00:14.0-usb-0:2:1.0"})
        with self.missing_role("labgrid-power"):
            r = self.post("wiring", data)
        self.assertContains(r, "Device role &#x27;labgrid-power&#x27; does not exist in NetBox")
        self.assertRedirects(self.post("wiring", data), step_url("review"), fetch_redirect_response=False)

    def test_new_mux_needs_sd_mux_role(self):
        pc = self.make_pc("nomux-pc", hardware(sdmuxes=()))
        self.to_wiring(pc, Setup.objects.get(slug="soc-sdmux"), ack_setup_fit="on")
        data = dict(self.wiring_data(), sd_port="__create__", sd_mux="__new__", sd_mux_name="zcu102-b-sdmux",
                    sd_mux_device_type=self.plug_type.pk, sd_serial="000000004242", sd_sdmux_path="/dev/sg5",
                    sd_boot_partition="/dev/sdd1")
        with self.missing_role("labgrid-sd-mux"):
            r = self.post("wiring", data)
        self.assertContains(r, "Device role &#x27;labgrid-sd-mux&#x27; does not exist in NetBox")

    def test_chip_is_optional_with_info(self):
        r = self.post("board", self.board_data(chip="", name="bad name"))
        self.assertContains(r, "No chip: the coordinator catalog check will report unknown for this board.")
        self.assertRedirects(self.post("board", self.board_data(chip="")), step_url("pc"),
                             fetch_redirect_response=False)
        self.post("pc", {"mode": "existing", "device": self.pc.pk})
        self.post("setup", {"setup": self.jtag_setup.pk})
        self.post("wiring", self.wiring_data())
        r = self.client.get(step_url("review"))
        self.assertContains(r, "No chip: the coordinator catalog check will report unknown for this board.")
        self.create()
        dev = Device.objects.get(name="zcu102-b")
        self.assertNotIn("daughter_board", {k for k, v in dev.custom_field_data.items() if v})

    def test_scan_ageing_before_create_sends_back_with_plain_words(self):
        self.complete_to_review()
        HostScan.objects.filter(device=self.pc).update(scanned_at=timezone.now() - timedelta(hours=2))
        r = self.create(follow=True)
        self.assertEqual(r.redirect_chain[0][0], step_url("pc"))
        self.assertContains(r, "lab-pc&#x27;s agent scan is now older than an hour")
        self.assertIn("wiring", self.draft()["stale"])
        r = self.post("pc", {"mode": "existing", "device": self.pc.pk, "ack_stale_scan": "on"})
        self.assertRedirects(r, step_url("wiring"), fetch_redirect_response=False)
        r = self.client.get(step_url("wiring"))
        self.assertContains(r, "lab-pc&#x27;s agent scan is now older than an hour, so the lists below are typed in; "
                               "pick again.")
        self.assertContains(r, 'name="uart_path_typed"')
        r = self.post("wiring", dict(self.wiring_data(uart_path="", jtag_serial="J1"), uart_path_typed=TYPED_PATH))
        self.assertRedirects(r, step_url("review"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(step_url("review")).status_code, 200)

    def test_scan_ageing_after_ack_sends_back_to_wiring(self):
        self.complete_to_review()
        d = self.draft()
        d["acks"].append("stale_scan")
        session = self.client.session
        session[drafts.KEY] = d
        session.save()
        HostScan.objects.filter(device=self.pc).update(scanned_at=timezone.now() - timedelta(hours=2))
        r = self.client.get(step_url("review"), follow=True)
        self.assertEqual(r.redirect_chain[0][0], step_url("wiring"))
        self.assertContains(r, "lab-pc&#x27;s agent scan is now older than an hour, so the lists below are typed in; "
                               "pick again.")

    def test_template_var_parsing(self):
        from netbox_dut.onboard.forms.setup import parse_value

        self.assertEqual([parse_value(v) for v in ("1", " -3 ", "1_000", "1.5", "0x1f", "")],
                         [1, -3, "1_000", "1.5", "0x1f", ""])

    def test_cleared_template_var_stays_cleared(self):
        self.complete_to_review()
        field = f"tv__{self.jtag_setup.pk}__root_target"
        self.post("setup", {"setup": self.jtag_setup.pk, field: ""})
        self.assertEqual(self.draft()["setup"]["template_vars"], {})
        html = self.client.get(step_url("setup")).content.decode()
        tag = re.search(rf'<input[^>]*name="{field}"[^>]*>', html).group(0)
        self.assertNotIn('value="1"', tag)

    # -- final review fixes -----------------------------------------------------------------

    def plug_data(self, type_key, **fields):
        return dict(self.wiring_data(power_mode="new", power_outlet=""), power_plug_name="zcu102-b-power",
                    power_plug_device_type=self.plug_type.pk, power_plug_type=type_key,
                    **{f"power__{type_key}__{k}": v for k, v in fields.items()})

    def test_new_apc_plug_outlet_is_the_outlet_answer(self):
        from netbox_dut.onboard.power import outlet_answer

        self.to_wiring(self.pc, self.jtag_setup)
        r = self.client.get(step_url("wiring"))
        self.assertContains(r, "Outlet: Outlet number")
        r = self.post("wiring", self.plug_data("apc", address="pdu1", outlet="5"))
        self.assertRedirects(r, step_url("review"), fetch_redirect_response=False)
        r = self.client.get(step_url("review"))
        self.assertContains(r, "Create device <strong>zcu102-b-power</strong> (Plug) at Lab: "
                               "power type apc, outlet 5, address pdu1")
        self.assertContains(r, "Add outlet <strong>5</strong> to <strong>zcu102-b-power</strong>")
        self.create()
        plug = Device.objects.get(name="zcu102-b-power")
        self.assertEqual(plug.custom_field_data["labgrid_power"], {"type": "apc", "address": "pdu1"})
        self.assertEqual(list(plug.poweroutlets.values_list("name", flat=True)), ["5"])
        # what agent render gets: the outlet name, read back as labgrid-plugins' outlet_answer does
        spec = self.client.get("/api/plugins/dut/specs/zcu102-b/").json()
        power = spec["connections"]["power"][0]
        self.assertEqual((power["outlet"], power["outlets"]), ("5", 1))
        self.assertEqual(power["settings"], {"type": "apc", "address": "pdu1"})
        self.assertEqual(outlet_answer("apc", power["outlet"], power["outlets"]), "5")

    def test_new_homeassistant_plug_delay_is_validated(self):
        self.to_wiring(self.pc, self.jtag_setup)
        for bad in ("abc", "-1", "nan", "inf"):
            r = self.post("wiring", self.plug_data("homeassistant", entity_id="switch.p1", delay=bad))
            self.assertContains(r, "Seconds between off and on in a power cycle (blank: 5) must be a number of 0 or more.")
        r = self.post("wiring", self.plug_data("homeassistant", entity_id="switch.p1", delay="2.5"))
        self.assertRedirects(r, step_url("review"), fetch_redirect_response=False)
        self.create()
        plug = Device.objects.get(name="zcu102-b-power")
        self.assertEqual(plug.custom_field_data["labgrid_power"],
                         {"type": "homeassistant", "entity_id": "switch.p1", "delay": 2.5})

    def test_new_homeassistant_plug_blank_delay_is_unset(self):
        self.to_wiring(self.pc, self.jtag_setup)
        r = self.post("wiring", self.plug_data("homeassistant", entity_id="switch.p1", delay=""))
        self.assertRedirects(r, step_url("review"), fetch_redirect_response=False)
        self.create()
        plug = Device.objects.get(name="zcu102-b-power")
        self.assertEqual(plug.custom_field_data["labgrid_power"], {"type": "homeassistant", "entity_id": "switch.p1"})

    def test_new_sispm_plug_default_outlet_zero(self):
        self.to_wiring(self.pc, self.jtag_setup)
        r = self.post("wiring", self.plug_data("sispm", match="pci-0000:00:14.0-usb-0:2"))
        self.assertRedirects(r, step_url("review"), fetch_redirect_response=False)
        self.create()
        plug = Device.objects.get(name="zcu102-b-power")
        self.assertEqual(plug.custom_field_data["labgrid_power"], {"type": "sispm", "match": "pci-0000:00:14.0-usb-0:2"})
        self.assertEqual(list(plug.poweroutlets.values_list("name", flat=True)), ["0"])

    def test_new_plug_outlet_answer_that_cannot_round_trip_is_refused(self):
        self.to_wiring(self.pc, self.jtag_setup)
        r = self.post("wiring", self.plug_data("kasa", host="plug1", outlets="2"))
        self.assertContains(r, "labgrid reads the only outlet of a plug as the whole device, not 2.")
        r = self.post("wiring", self.plug_data("scpi", host="psu1", channels="1,2"))
        self.assertContains(r, "give one outlet, not a list (1, 2)")
        r = self.post("wiring", self.plug_data("kasa", host="plug1", outlets=""))
        self.assertRedirects(r, step_url("review"), fetch_redirect_response=False)
        self.assertContains(self.client.get(step_url("review")), "Add outlet <strong>1</strong>")

    # -- 0.3.1: the plug's true outlet count, unreadable existing outlets ----------------------

    def outlet_type(self, model, names):
        dtype = DeviceType.objects.create(manufacturer=self.plug_type.manufacturer, model=model,
                                          slug=model.lower().replace(" ", "-"))
        for n in names:
            PowerOutletTemplate.objects.create(device_type=dtype, name=n)
        return dtype

    def test_new_plug_with_template_outlets_cables_the_matching_one(self):
        from netbox_dut.onboard.power import outlet_answer

        strip = self.outlet_type("Kasa HS300", ["1", "2", "3", "4"])
        self.to_wiring(self.pc, self.jtag_setup)
        data = self.plug_data("kasa", host="strip1", outlets="2")
        data["power_plug_device_type"] = strip.pk
        r = self.post("wiring", data)
        self.assertRedirects(r, step_url("review"), fetch_redirect_response=False)
        r = self.client.get(step_url("review"))
        self.assertContains(r, "Use outlet <strong>2</strong> of the new plug <strong>zcu102-b-power</strong> "
                               "(from its device type)")
        self.assertNotContains(r, "Add outlet")
        self.create()
        plug = Device.objects.get(name="zcu102-b-power")
        self.assertEqual(sorted(plug.poweroutlets.values_list("name", flat=True)), ["1", "2", "3", "4"])
        self.assertEqual(list(plug.poweroutlets.filter(cable__isnull=False).values_list("name", flat=True)), ["2"])
        spec = self.client.get("/api/plugins/dut/specs/zcu102-b/").json()
        power = spec["connections"]["power"][0]
        self.assertEqual((power["outlet"], power["outlets"]), ("2", 4))
        self.assertEqual(outlet_answer("kasa", power["outlet"], power["outlets"]), "2")

    def test_new_plug_blank_answer_refused_for_a_multi_outlet_type(self):
        strip = self.outlet_type("Kasa HS300", ["1", "2", "3", "4"])
        self.to_wiring(self.pc, self.jtag_setup)
        data = self.plug_data("kasa", host="strip1", outlets="")
        data["power_plug_device_type"] = strip.pk
        r = self.post("wiring", data)
        self.assertContains(r, "This device type has 4 outlets (1, 2, 3, 4), so labgrid would read outlet &quot;1&quot; as "
                               "socket 1, not the whole strip; give the socket.")

    def test_new_plug_answer_naming_no_template_lists_them(self):
        pdu = self.outlet_type("APC AP7900", ["1", "2", "3", "4"])
        self.to_wiring(self.pc, self.jtag_setup)
        data = self.plug_data("apc", address="pdu1", outlet="5")
        data["power_plug_device_type"] = pdu.pk
        r = self.post("wiring", data)
        self.assertContains(r, "APC AP7900 comes with outlets 1, 2, 3, 4; give the outlet answer that names one "
                               "of them.")
        self.assertFalse(Device.objects.filter(name="zcu102-b-power").exists())

    def test_existing_outlet_labgrid_cannot_read_is_greyed_and_refused(self):
        pdu = Device.objects.create(name="pdu-2", site=self.site, device_type=self.plug_type,
                                    role=self.roles["labgrid-power"],
                                    custom_field_data={"labgrid_power": {"type": "apc", "address": "pdu2"}})
        bad = PowerOutlet.objects.create(device=pdu, name="Outlet 4")
        good = PowerOutlet.objects.create(device=pdu, name="4")
        untyped = Device.objects.create(name="pdu-3", site=self.site, device_type=self.plug_type,
                                        role=self.roles["labgrid-power"])
        notype = PowerOutlet.objects.create(device=untyped, name="1")
        self.to_wiring(self.pc, self.jtag_setup)
        html = self.client.get(step_url("wiring")).content.decode()
        for outlet, reason in ((bad, "can&#x27;t read this name as an APC outlet number"),
                               (notype, "no labgrid_power type")):
            self.assertRegex(html, rf'<option value="{outlet.pk}"[^>]*disabled[^>]*>[^<]*{reason}')
        self.assertNotRegex(html, rf'<option value="{good.pk}"[^>]*disabled')
        r = self.post("wiring", self.wiring_data(power_outlet=bad.pk))
        self.assertContains(r, "labgrid can&#x27;t read outlet &quot;Outlet 4&quot; of pdu-2 as an APC outlet "
                               "number; rename it to 4 in NetBox, or pick another outlet.")
        r = self.post("wiring", self.wiring_data(power_outlet=notype.pk))
        self.assertContains(r, "pdu-3 has no labgrid_power type")
        r = self.post("wiring", self.wiring_data(power_outlet=good.pk))
        self.assertRedirects(r, step_url("review"), fetch_redirect_response=False)

    SETTINGS = {"tasmota": {"host": "t1", "avail_topic": "tele/t1/LWT"}, "kasa": {"host": "k1"},
                "apc": {"address": "pdu9"}}

    def plug(self, name, type_key, *outlets, settings=None):
        settings = self.SETTINGS[type_key] if settings is None else settings
        dev = Device.objects.create(name=name, site=self.site, device_type=self.plug_type,
                                    role=self.roles["labgrid-power"],
                                    custom_field_data={"labgrid_power": {"type": type_key, **settings}})
        return [PowerOutlet.objects.create(device=dev, name=n) for n in outlets]

    def test_whole_device_plug_feeding_another_board_is_greyed_and_refused(self):
        from dcim.models import Cable, PowerPort

        mine, theirs = self.plug("plug-2", "tasmota", "1", "2")
        other = Device.objects.create(name="other-board", site=self.site, device_type=self.pc_type,
                                      role=self.roles["dut"])
        Cable(a_terminations=[theirs], b_terminations=[PowerPort.objects.create(device=other, name="P")]).save()
        self.to_wiring(self.pc, self.jtag_setup)
        html = self.client.get(step_url("wiring")).content.decode()
        self.assertRegex(html, rf'<option value="{mine.pk}"[^>]*disabled[^>]*>[^<]*other-board')
        r = self.post("wiring", self.wiring_data(power_outlet=mine.pk, ack_whole_device="on"))
        self.assertContains(r, "plug-2 is a Tasmota plug (MQTT), which switches the whole device, so "
                               "power-cycling this board would also cycle other-board. Pick an outlet on another plug.")

    def test_whole_device_plug_with_free_outlets_needs_ack(self):
        mine, _ = self.plug("plug-3", "tasmota", "1", "2")
        self.to_wiring(self.pc, self.jtag_setup)
        r = self.post("wiring", self.wiring_data(power_outlet=mine.pk))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "plug-3 switches as a whole; anything later plugged into its other outlets will be "
                               "cycled with this board.")
        self.assertContains(r, 'name="ack_whole_device"')
        r = self.post("wiring", self.wiring_data(power_outlet=mine.pk, ack_whole_device="on"))
        self.assertRedirects(r, step_url("review"), fetch_redirect_response=False)
        self.assertContains(self.client.get(step_url("review")), "plug-3 switches as a whole")

    def test_one_outlet_kasa_named_as_a_socket_needs_ack(self):
        (mine,) = self.plug("plug-4", "kasa", "3")
        self.to_wiring(self.pc, self.jtag_setup)
        r = self.post("wiring", self.wiring_data(power_outlet=mine.pk))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "plug-4 has one outlet in NetBox, so labgrid switches the whole device, not socket 3. "
                               "If it is a strip, add its other outlets in NetBox first.")
        r = self.post("wiring", self.wiring_data(power_outlet=mine.pk, ack_one_outlet="on"))
        self.assertRedirects(r, step_url("review"), fetch_redirect_response=False)

    # -- review fixes ------------------------------------------------------------------------

    def test_existing_outlet_with_leading_zeros_is_greyed_and_refused(self):
        octal, eight, ten = self.plug("pdu-z", "apc", "010", "08", "10")
        self.to_wiring(self.pc, self.jtag_setup)
        html = self.client.get(step_url("wiring")).content.decode()
        for outlet in (octal, eight):
            self.assertRegex(html, rf'<option value="{outlet.pk}"[^>]*disabled[^>]*>[^<]*different number')
        self.assertNotRegex(html, rf'<option value="{ten.pk}"[^>]*disabled')
        r = self.post("wiring", self.wiring_data(power_outlet=octal.pk))
        self.assertContains(r, "labgrid would read outlet &quot;010&quot; as a different number; rename it to 10 in "
                               "NetBox, or pick another outlet.")
        r = self.post("wiring", self.wiring_data(power_outlet=eight.pk))
        self.assertContains(r, "labgrid would read outlet &quot;08&quot; as a different number; rename it to 8 in "
                               "NetBox, or pick another outlet.")

    def test_new_plug_templates_with_leading_zeros_give_a_clear_error(self):
        pdu = self.outlet_type("PDU Z", ["01", "02"])
        self.to_wiring(self.pc, self.jtag_setup)
        data = self.plug_data("apc", address="pdu1", outlet="1")
        data["power_plug_device_type"] = pdu.pk
        r = self.post("wiring", data)
        self.assertContains(r, "PDU Z comes with outlets 01, 02, but labgrid would read those names as different "
                               "numbers (leading zeros), so none can be chosen")

    def test_existing_outlet_with_incomplete_settings_is_greyed_and_refused(self):
        (bare,) = self.plug("pdu-bare", "apc", "4", settings={})
        self.to_wiring(self.pc, self.jtag_setup)
        html = self.client.get(step_url("wiring")).content.decode()
        self.assertRegex(html, rf'<option value="{bare.pk}"[^>]*disabled[^>]*>[^<]*PDU hostname or IP')
        r = self.post("wiring", self.wiring_data(power_outlet=bare.pk))
        self.assertContains(r, "pdu-bare&#x27;s labgrid power settings lack PDU hostname or IP; fill them in on the "
                               "device in NetBox, or pick another outlet.")

    def test_create_sends_back_when_the_plug_type_gains_outlets_after_review(self):
        plug = self.outlet_type("Kasa HS103", ["1"])
        self.to_wiring(self.pc, self.jtag_setup)
        data = self.plug_data("kasa", host="plug1", outlets="")
        data["power_plug_device_type"] = plug.pk
        self.assertRedirects(self.post("wiring", data), step_url("review"), fetch_redirect_response=False)
        self.assertContains(self.client.get(step_url("review")), "Use outlet <strong>1</strong>")
        digest = plan_digest(build_plan(self.draft()))
        for n in ("2", "3", "4"):
            PowerOutletTemplate.objects.create(device_type=plug, name=n)
        r = self.create(digest=digest, follow=True)
        self.assertRedirects(r, step_url("wiring"))
        self.assertContains(r, "Something changed, so check again:")
        self.assertContains(r, "This device type has 4 outlets (1, 2, 3, 4)")
        self.assertFalse(Device.objects.filter(name__in=["zcu102-b", "zcu102-b-power"]).exists())
        self.assertFalse(Board.objects.exists())

    def test_new_whole_device_plug_with_several_template_outlets_needs_ack(self):
        dual = self.outlet_type("Tasmota dual", ["1", "2"])
        self.to_wiring(self.pc, self.jtag_setup)
        data = self.plug_data("tasmota", host="t9", avail_topic="tele/t9/LWT")
        data["power_plug_device_type"] = dual.pk
        r = self.post("wiring", data)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "zcu102-b-power switches as a whole; anything later plugged into its other outlets "
                               "will be cycled with this board.")
        r = self.post("wiring", dict(data, ack_whole_device="on"))
        self.assertRedirects(r, step_url("review"), fetch_redirect_response=False)
        self.assertContains(self.client.get(step_url("review")), "Use outlet <strong>1</strong>")

    def test_create_refuses_a_draft_changed_since_review(self):
        self.complete_to_review()
        r = self.client.get(step_url("review"))
        shown = re.search(r'name="digest" value="([0-9a-f]+)"', r.content.decode()).group(1)
        self.assertContains(r, "this.querySelector(&#x27;button[type=submit]&#x27;).disabled = true"
                            if "&#x27;" in r.content.decode() else "button[type=submit]').disabled = true")
        # another tab starts over and completes board zcu102-c
        self.client.post(reverse("plugins:netbox_dut:add_board_reset"))
        self.post("board", self.board_data(name="zcu102-c"))
        self.post("pc", {"mode": "existing", "device": self.pc.pk})
        self.post("setup", {"setup": self.jtag_setup.pk})
        self.post("wiring", self.wiring_data())
        r = self.create(follow=True, digest=shown)
        self.assertEqual(r.redirect_chain[0][0], step_url("review"))
        self.assertContains(r, "The draft changed since you opened this page (another tab?). Check the plan again.")
        self.assertFalse(Board.objects.exists())
        self.assertContains(r, "Create device <strong>zcu102-c</strong>")
        r = self.create(follow=True, digest="")
        self.assertFalse(Board.objects.exists())
        self.create()
        self.assertTrue(Board.objects.filter(device__name="zcu102-c").exists())

    def test_setup_defaults_are_placeholders_not_stored(self):
        Setup.objects.filter(pk=self.jtag_setup.pk).update(defaults={"root_target": 1, "flag": False})
        self.post("board", self.board_data())
        self.post("pc", {"mode": "existing", "device": self.pc.pk})
        html = self.client.get(step_url("setup")).content.decode()
        for key, shown in (("root_target", "1"), ("flag", "false")):
            tag = re.search(rf'<input[^>]*name="tv__{self.jtag_setup.pk}__{key}"[^>]*>', html).group(0)
            self.assertIn(f'placeholder="Setup default: {shown}"', tag)
            self.assertNotIn("value=", tag)
        fields = {f"tv__{self.jtag_setup.pk}__root_target": "", f"tv__{self.jtag_setup.pk}__flag": ""}
        self.post("setup", {"setup": self.jtag_setup.pk, **fields})
        self.assertEqual(self.draft()["setup"]["template_vars"], {})
        self.post("setup", {"setup": self.jtag_setup.pk, **dict(fields, **{f"tv__{self.jtag_setup.pk}__flag": "true"})})
        self.assertEqual(self.draft()["setup"]["template_vars"], {"flag": "true"})

    def test_start_offers_continue_or_start_over(self):
        self.post("board", self.board_data())
        self.post("pc", {"mode": "existing", "device": self.pc.pk})
        r = self.client.get(reverse("plugins:netbox_dut:add_board"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "You have an unfinished board <strong>zcu102-b</strong> (step 3 of 5: Setup).")
        self.assertContains(r, f'href="{step_url("setup")}"')
        self.assertContains(r, 'action="' + reverse("plugins:netbox_dut:add_board_reset") + '"')

    def test_reusing_an_existing_ip_needs_change_permission(self):
        from ipam.models import IPAddress

        IPAddress.objects.create(address="192.0.2.87/24")
        self.to_wiring(self.pc, self.jtag_setup)
        real = lab.missing_permissions
        with mock.patch("netbox_dut.onboard.lab.missing_permissions",
                        side_effect=lambda user, **kw: ["ipam.change_ipaddress"] if kw.get("reuse_ip")
                        else real(user, **kw)):
            r = self.post("wiring", self.wiring_data())
        self.assertContains(r, "needs the ipam.change_ipaddress permission")
        self.assertRedirects(self.post("wiring", self.wiring_data()), step_url("review"),
                             fetch_redirect_response=False)

    def test_scan_expiry_keeps_the_picked_serial_path(self):
        self.complete_to_review()
        # fresh scan: the path came from the list, so the typed box stays empty
        html = self.client.get(step_url("wiring")).content.decode()
        self.assertNotIn("value=", re.search(r'<input[^>]*name="uart_path_typed"[^>]*>', html).group(0))
        HostScan.objects.filter(device=self.pc).update(scanned_at=timezone.now() - timedelta(hours=2))
        r = self.client.get(step_url("review"), follow=True)  # the PC step's stale-scan warning sends back first
        self.post("pc", {"mode": "existing", "device": self.pc.pk, "ack_stale_scan": "on"})
        html = self.client.get(step_url("wiring")).content.decode()
        tag = re.search(r'<input[^>]*name="uart_path_typed"[^>]*>', html).group(0)
        self.assertIn(f'value="{FREE}"', tag)
        r = self.post("wiring", dict(self.wiring_data(uart_path=""), uart_path_typed=FREE))
        self.assertRedirects(r, step_url("review"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(step_url("review")).status_code, 200)

    def test_new_mux_fields_show_only_for_a_new_mux(self):
        entry = {"serial": "000000001111", "sg": "/dev/sg2", "disk": "/dev/sdb", "used_by": ""}
        pc = self.make_pc("mux-pc", hardware(sdmuxes=[entry]))
        self.to_wiring(pc, Setup.objects.get(slug="soc-sdmux"))
        html = self.client.get(step_url("wiring")).content.decode()
        select = re.search(r'<select[^>]*name="sd_mux".*?</select>', html, re.S).group(0)
        self.assertIn('id="dut-sd-mux"', select)
        self.assertRegex(select, r'<option value="000000001111"[^>]*data-new-mux')  # in the scan, not in NetBox
        self.assertRegex(select, r'<option value="__new__"[^>]*data-new-mux')
        self.assertRegex(html, r'class="dut-new-mux-typed">\s*<div[^>]*>[^<]*</div>\s*<div[^>]*>[\s\S]*?name="sd_serial"')
        self.assertIn(".dut-section-sd:has(#dut-sd-mux option[value=\"__new__\"]:checked) .dut-new-mux-typed", html)

    def test_finish_lists_what_blocks_mark_active(self):
        board = self.make_board()
        self.check(board, 1, "pass")
        self.check(board, 2, "drift", [
            {"kind": "uart", "item": "UART0", "status": "drift", "message": "/dev/serial/by-id/x is not on host"},
            {"kind": "power", "item": "Power 1", "status": "unknown", "message": "not checked in phase 1"},
            {"kind": "jtag", "item": "JTAG", "status": "unknown", "message": "no cable seen"},
        ])
        html = self.client.get(self.url("board_finish", board)).content.decode()
        self.assertIn("Still blocking Mark active:", html)
        self.assertIn("<li>uart UART0: /dev/serial/by-id/x is not on host</li>", html)
        self.assertIn("<li>jtag JTAG: no cable seen</li>", html)
        self.assertNotIn("power Power 1:", html)
        self.assertIn("Unlocks when every item of checks 1 and 2 passes; only power and, for a board with no chip, "
                      "the catalog may stay unknown.", html)
        self.assertIn("with the agent&#x27;s environment loaded (set -a; . /etc/labgrid/agent.env; set +a)", html)

    # -- Finish page and Mark active -------------------------------------------------------

    def make_board(self, state="onboarding"):
        device = Device.objects.create(name="fin-board", site=self.site, device_type=self.board_type, role=self.roles["dut"])
        return Board.objects.create(device=device, state=state, exporter_host=self.pc)

    def check(self, board, level, status, items=()):
        if not items and status == "pass":
            items = [{"kind": "config", "item": "config", "status": "pass", "message": ""}]
        CheckResult.objects.update_or_create(
            device=board.device, level=level,
            defaults={"status": status, "items": list(items), "checked_at": timezone.now()},
        )

    def url(self, name, board):
        return reverse(f"plugins:netbox_dut:{name}", args=[board.pk])

    def test_finish_page_lists_items(self):
        board = self.make_board()
        HostScan.objects.filter(device=self.pc).delete()  # no scan yet: the agent item links to the docs
        r = self.client.get(self.url("board_finish", board))
        self.assertEqual(r.status_code, 200)
        for text in ("Install the agent on lab-pc", "Write the exporter config", "Create the coordinator place", "Checks pass"):
            self.assertContains(r, text)
        self.assertContains(r, "https://tfcollins.github.io/netbox-dut/agent-and-api/#installing-the-agent-on-a-support-pc")
        self.assertContains(r, 'hx-trigger="every 30s"')
        self.assertContains(r, "<code>adi-lg agent render fin-board</code>")
        self.assertContains(r, "<code>adi-lg agent render fin-board --place-commands</code>")
        self.assertRegex(r.content.decode(), r'<button[^>]*id="dut-mark-active"[^>]*disabled')

    def test_mark_active_button_enabled_when_checks_pass(self):
        board = self.make_board()
        self.check(board, 1, "pass")
        self.check(board, 2, "pass")
        html = self.client.get(self.url("board_finish", board)).content.decode()
        tag = re.search(r'<button[^>]*id="dut-mark-active"[^>]*>', html).group(0)
        self.assertNotIn("disabled", tag)

    def test_agent_item_ticked_when_pc_has_scan(self):
        board = self.make_board()
        r = self.client.get(self.url("board_finish_items", board))
        self.assertContains(r, 'dut-done" data-key="agent"')
        HostScan.objects.filter(device=self.pc).delete()
        r = self.client.get(self.url("board_finish_items", board))
        self.assertNotContains(r, 'dut-done" data-key="agent"')

    def test_managed_board_finish_has_no_commands(self):
        board = self.make_board()
        board.managed, board.apply_status = True, "in_sync"
        board.save()
        r = self.client.get(self.url("board_finish_items", board))
        self.assertContains(r, "The agent writes it from NetBox")
        self.assertNotContains(r, "adi-lg agent render")
        self.assertContains(r, 'dut-done" data-key="config"')

    def test_no_permission_shows_permission_note(self):
        board = self.make_board()
        user = User.objects.create_user("viewer2", password="x")
        user.object_permissions.add(self._view_perm())
        self.client.force_login(user)
        r = self.client.get(self.url("board_finish", board))
        self.assertContains(r, "You need the change board permission to mark it active.")
        self.assertNotContains(r, "Unlocks when checks 1 and 2")

    def _view_perm(self):
        from django.contrib.contenttypes.models import ContentType
        from users.models import ObjectPermission
        perm = ObjectPermission.objects.create(name="view boards", actions=["view"])
        perm.object_types.add(ContentType.objects.get_for_model(Board))
        return perm

    def test_activate_validation_error_is_a_message(self):
        board = self.make_board()
        self.check(board, 1, "pass")
        self.check(board, 2, "pass")
        from django.core.exceptions import ValidationError
        with mock.patch.object(Board, "full_clean", side_effect=ValidationError("bad state")):
            r = self.client.post(self.url("board_activate", board), follow=True)
        self.assertContains(r, "Could not mark the board active: bad state")
        board.refresh_from_db()
        self.assertEqual(board.state, "onboarding")

    def test_finish_items_partial_refreshes(self):
        board = self.make_board()
        r = self.client.get(self.url("board_finish_items", board))
        self.assertNotContains(r, "<html")
        self.assertNotContains(r, 'dut-done" data-key="config"')
        self.check(board, 1, "pass", [{"kind": "config", "item": "config", "status": "pass", "message": ""}])
        r = self.client.get(self.url("board_finish_items", board))
        self.assertContains(r, 'dut-done" data-key="config"')
        self.assertContains(r, 'hx-get="' + self.url("board_finish_items", board))

    def test_activate_refused_until_checks_pass(self):
        board = self.make_board()
        self.check(board, 1, "pass")
        self.check(board, 2, "fail")
        r = self.client.post(self.url("board_activate", board), follow=True)
        board.refresh_from_db()
        self.assertEqual(board.state, "onboarding")
        self.assertContains(r, "every item of checks 1 and 2 must pass before the board can be marked active "
                               "(only power, and the catalog for a board with no chip, may stay unknown).")

    def test_activate_sets_active(self):
        board = self.make_board()
        self.check(board, 1, "pass")
        self.check(board, 2, "pass")
        r = self.client.post(self.url("board_activate", board))
        self.assertRedirects(r, board.get_absolute_url(), fetch_redirect_response=False)
        board.refresh_from_db()
        self.assertEqual(board.state, "active")
        from core.models import ObjectChange
        change = ObjectChange.objects.filter(changed_object_id=board.pk, changed_object_type__model="board").latest("time")
        self.assertEqual(change.prechange_data["state"], "onboarding")
        self.assertEqual(change.postchange_data["state"], "active")

    def test_power_unknown_unlocks_with_note(self):
        board = self.make_board()
        self.check(board, 1, "pass")
        self.check(board, 2, "unknown", [
            {"kind": "uart", "item": "UART0", "status": "pass", "message": ""},
            {"kind": "power", "item": "Power 1", "status": "unknown", "message": "not checked in phase 1"},
        ])
        html = self.client.get(self.url("board_finish", board)).content.decode()
        self.assertNotIn("disabled", re.search(r'<button[^>]*id="dut-mark-active"[^>]*>', html).group(0))
        self.assertIn("Power is not checked yet (agent phase 1).", html)
        self.client.post(self.url("board_activate", board))
        board.refresh_from_db()
        self.assertEqual(board.state, "active")

    def test_uart_unknown_keeps_locked(self):
        board = self.make_board()
        self.check(board, 1, "pass")
        self.check(board, 2, "unknown", [{"kind": "uart", "item": "UART0", "status": "unknown", "message": "?"}])
        self.client.post(self.url("board_activate", board))
        board.refresh_from_db()
        self.assertEqual(board.state, "onboarding")

    def test_catalog_unknown_accepted_only_without_chip(self):
        board = self.make_board()
        self.check(board, 1, "unknown", [
            {"kind": "config", "item": "config", "status": "pass", "message": ""},
            {"kind": "catalog", "item": "catalog", "status": "unknown", "message": "no chip"},
        ])
        self.check(board, 2, "pass")
        html = self.client.get(self.url("board_finish", board)).content.decode()
        self.assertNotIn("disabled", re.search(r'<button[^>]*id="dut-mark-active"[^>]*>', html).group(0))
        self.assertIn("No chip, so the catalog check is skipped.", html)
        board.device.custom_field_data = {**board.device.custom_field_data, "daughter_board": "ad9081"}
        board.device.save()
        html = self.client.get(self.url("board_finish", board)).content.decode()
        self.assertIn("disabled", re.search(r'<button[^>]*id="dut-mark-active"[^>]*>', html).group(0))

    def test_activate_needs_change_permission(self):
        board = self.make_board()
        self.check(board, 1, "pass")
        self.check(board, 2, "pass")
        user = User.objects.create_user("viewer", password="x")
        self.client.force_login(user)
        r = self.client.post(self.url("board_activate", board))
        self.assertEqual(r.status_code, 403)
        board.refresh_from_db()
        self.assertEqual(board.state, "onboarding")

    def _coord_pass(self, board):
        self.check(board, 1, "pass")
        self.check(board, 2, "pass", [{"kind": "coordinator", "item": "coordinator", "status": "pass", "message": ""}])

    def test_manage_requires_change_perm(self):
        board = self.make_board()
        self._coord_pass(board)
        user = User.objects.create_user("viewer3", password="x")
        self.client.force_login(user)
        r = self.client.post(self.url("board_manage", board))
        self.assertEqual(r.status_code, 403)
        board.refresh_from_db()
        self.assertFalse(board.managed)

    def test_manage_refused_shows_blockers(self):
        board = self.make_board()
        self.check(board, 1, "drift", [{"kind": "place", "item": "dut-fin", "status": "drift", "message": "tags differ"}])
        r = self.client.post(self.url("board_manage", board), follow=True)
        self.assertContains(r, "place dut-fin: tags differ")
        board.refresh_from_db()
        self.assertFalse(board.managed)

    def test_manage_succeeds_and_changelog_names_user(self):
        board = self.make_board()
        self._coord_pass(board)
        r = self.client.post(self.url("board_manage", board))
        self.assertRedirects(r, board.get_absolute_url(), fetch_redirect_response=False)
        board.refresh_from_db()
        self.assertTrue(board.managed)
        self.assertEqual((board.apply_status, board.apply_message), ("pending", "waiting for the agent"))
        from core.models import ObjectChange
        change = ObjectChange.objects.filter(changed_object_id=board.pk, changed_object_type__model="board").latest("time")
        self.assertIsNotNone(change.user)
        self.assertEqual(change.postchange_data["managed"], True)

    def test_unmanage_always_allowed(self):
        board = self.make_board()
        board.managed, board.apply_status, board.apply_message = True, "failed", "boom"
        board.save()
        r = self.client.post(self.url("board_unmanage", board))
        self.assertRedirects(r, board.get_absolute_url(), fetch_redirect_response=False)
        board.refresh_from_db()
        self.assertEqual((board.managed, board.apply_status, board.apply_message), (False, "not_managed", ""))

    def test_unmanage_of_an_applied_board_waits_for_the_agent(self):
        """R26: a board the agent applied shows pending until the agent reports its revert."""
        board = self.make_board()
        board.managed, board.apply_status, board.applied_hash = True, "in_sync", "sha256:abc"
        board.save()
        r = self.client.post(self.url("board_unmanage", board), follow=True)
        board.refresh_from_db()
        self.assertEqual(
            (board.managed, board.apply_status, board.apply_message),
            (False, "pending", "waiting for the agent to revert"),
        )
        self.assertContains(r, "the agent reverts it")
        self.assertContains(r, "Stopping: the agent is reverting it")

    def test_unmanage_manage_cycles_never_stick_pending(self):
        """Stop managing waits only for boards the agent holds; a not_managed report clears the hash, so a
        second Manage / Stop managing cycle does not wait for a revert that never comes."""
        from netbox_dut.report import ingest_report

        board = self.make_board()
        board.managed, board.apply_status, board.applied_hash = True, "in_sync", "sha256:abc"
        board.save()

        def report(status, applied_hash=""):
            ingest_report({"report_version": 2, "host": self.pc.name, "applies": [
                {"board": board.device.name, "status": status, "message": "", "applied_hash": applied_hash, "at": "t"}]})
            board.refresh_from_db()

        self.client.post(self.url("board_unmanage", board))
        board.refresh_from_db()
        self.assertEqual(board.apply_status, "pending")
        report("not_managed")
        self.assertEqual((board.apply_status, board.applied_hash), ("not_managed", ""))
        self._coord_pass(board)
        self.client.post(self.url("board_manage", board))
        board.refresh_from_db()
        self.assertTrue(board.managed)
        report("pending")  # e.g. waiting for the place: the agent recorded nothing
        self.client.post(self.url("board_unmanage", board))
        board.refresh_from_db()
        self.assertEqual((board.managed, board.apply_status, board.apply_message), (False, "not_managed", ""))

    def test_late_not_managed_report_after_manage_clears_the_hash(self):
        """Stop, the agent reverts and forgets the board, Manage is pressed before that report lands: the late
        not_managed entry leaves the status alone but clears the hash, so a quick Stop again does not wait."""
        from netbox_dut.report import ingest_report

        board = self.make_board()
        board.managed, board.apply_status, board.applied_hash = True, "pending", "sha256:abc"
        board.apply_message = "waiting for the agent"
        board.save()
        ingest_report({"report_version": 2, "host": self.pc.name, "applies": [
            {"board": board.device.name, "status": "not_managed", "message": "", "applied_hash": "", "at": "t"}]})
        board.refresh_from_db()
        self.assertEqual((board.managed, board.apply_status, board.apply_message), (True, "pending", "waiting for the agent"))
        self.assertEqual(board.applied_hash, "")
        self.client.post(self.url("board_unmanage", board))
        board.refresh_from_db()
        self.assertEqual((board.managed, board.apply_status), (False, "not_managed"))

    def test_failed_revert_shows_how_to_retry(self):
        board = self.make_board()
        board.apply_status, board.apply_message = "failed", "host exporter did not restart"
        board.save()
        r = self.client.get(board.get_absolute_url())
        self.assertContains(r, "Stop managing failed: press Manage, then Stop managing to retry")
        self.assertContains(r, 'id="dut-manage"')

    def test_board_page_shows_finish_button_only_when_onboarding(self):
        board = self.make_board()
        finish = self.url("board_finish", board)
        self.assertContains(self.client.get(board.get_absolute_url()), finish)
        board.state = "active"
        board.save()
        self.assertNotContains(self.client.get(board.get_absolute_url()), finish)

    def test_finish_for_active_board_redirects_to_board(self):
        board = self.make_board("active")
        r = self.client.get(self.url("board_finish", board))
        self.assertRedirects(r, board.get_absolute_url(), fetch_redirect_response=False)
