import uuid

from django.contrib.contenttypes.models import ContentType
from django.test import RequestFactory, TestCase

from core.models import ObjectChange
from dcim.models import (
    Cable,
    ConsolePortTemplate,
    ConsoleServerPort,
    Device,
    DeviceRole,
    DeviceType,
    Interface,
    InterfaceTemplate,
    Manufacturer,
    PowerOutlet,
    PowerOutletTemplate,
    PowerPortTemplate,
    Site,
)
from ipam.models import Prefix
from users.models import ObjectPermission, User

from netbox_dut.collect import collect
from netbox_dut.models import Board, Setup
from netbox_dut.onboard.execute import PlanError, execute
from netbox_dut.onboard.plan import build_plan
from netbox_dut.spec import build_spec


def sel(obj, label=None):
    return {"id": obj.pk, "label": label or str(obj)}


def make_request(user):
    request = RequestFactory().post("/")
    request.user = user
    request.id = uuid.uuid4()
    return request


class ExecuteTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.site = Site.objects.create(name="lab", slug="lab")
        cls.other_site = Site.objects.create(name="elsewhere", slug="elsewhere")
        mfr = Manufacturer.objects.create(name="M", slug="m")
        for slug in ("dut", "labgrid-console-server", "labgrid-power", "labgrid-sd-mux"):
            DeviceRole.objects.create(name=slug, slug=slug)
        cls.board_type = DeviceType.objects.create(manufacturer=mfr, model="ZCU102", slug="zcu102")
        PowerPortTemplate.objects.create(device_type=cls.board_type, name="Power 1")
        ConsolePortTemplate.objects.create(device_type=cls.board_type, name="UART0")
        ConsolePortTemplate.objects.create(device_type=cls.board_type, name="JTAG")
        InterfaceTemplate.objects.create(device_type=cls.board_type, name="eth0", type="1000base-t")
        cls.pc_type = DeviceType.objects.create(manufacturer=mfr, model="Mini PC", slug="mini-pc")
        cls.plug_type = DeviceType.objects.create(manufacturer=mfr, model="Plug", slug="plug")
        cls.setup = Setup.objects.get(slug="zynqmp-jtag")
        Prefix.objects.create(prefix="192.0.2.0/24")
        cls.superuser = User.objects.create_superuser("root", "r@example.com", "x")

    def draft(self, **over):
        d = {
            "v": 1,
            "board": {
                "name": "zcu102-b",
                "device_type": sel(self.board_type),
                "role": "dut",
                "carrier": "ZCU102",
                "chip": "ZynqMP",
                "site": sel(self.site),
                "location": None,
                "rack": None,
                "runner_label": "",
            },
            "pc": {
                "mode": "new",
                "device": None,
                "name": "lab-pc-9",
                "device_type": sel(self.pc_type),
                "site": sel(self.site),
            },
            "setup": {"setup": sel(self.setup), "required": ["power", "uart", "jtag", "ethernet"],
                      "template_vars": {}, "boot_files": {"kuiper_release": "2023_R2"}},
            "wiring": {
                "power": {
                    "port": "Power 1", "create_port": False, "mode": "new", "outlet": None,
                    "plug": {"name": "plug-b", "device_type": sel(self.plug_type), "type": "tasmota",
                             "fields": {"host": "192.0.2.50"}},
                },
                "uart": {"port": "UART0", "create_port": False, "path": "/dev/serial/by-id/usb-X-if00-port0",
                         "pc_port": None, "pc_port_name": "zcu102-b-uart"},
                "jtag": {"port": "JTAG", "create_port": False, "serial": "A1", "pc_port": None,
                         "pc_port_name": "zcu102-b-jtag"},
                "ethernet": {"port": "eth0", "create_port": False, "address": "192.0.2.87/24", "ip": None},
            },
        }
        d.update(over)
        return d

    def test_full_board_creates_conventional_objects(self):
        board = execute(build_plan(self.draft()), make_request(self.superuser))
        self.assertEqual(board.state, "onboarding")
        self.assertTrue(board.managed)
        self.assertEqual((board.apply_status, board.apply_message), ("pending", "waiting for the agent"))
        self.assertEqual(board.exporter_host.name, "lab-pc-9")
        self.assertEqual(board.kuiper_release, "2023_R2")
        dev = board.device
        self.assertEqual(dev.primary_ip4.address.ip.format(), "192.0.2.87")
        self.assertEqual(dev.custom_field_data["carrier"], "zcu102")
        csp = ConsoleServerPort.objects.get(device__name="lab-pc-9", name="zcu102-b-uart")
        self.assertEqual(csp.custom_field_data["labgrid_serial_path"], "/dev/serial/by-id/usb-X-if00-port0")
        self.assertTrue(PowerOutlet.objects.get(device__name="plug-b", name="1").cable)
        self.assertEqual(Cable.objects.count(), 3)
        dut, links = collect(dev)
        spec = build_spec(dut, links, board.fields(), device_id=dev.pk, location=self.site.name)
        self.assertEqual(spec["missing"], [])
        # the JTAG cable serial is what the exporter config matches on (labgrid_serial_path);
        # the description keeps it readable in the UI
        jtag = ConsoleServerPort.objects.get(device__name="lab-pc-9", name="zcu102-b-jtag")
        self.assertEqual(jtag.custom_field_data["labgrid_serial_path"], "A1")
        self.assertEqual(jtag.description, "A1")
        self.assertEqual(spec["connections"]["jtag"]["serial_path"], "A1")
        self.client.force_login(self.superuser)
        resp = self.client.get(f"/api/plugins/dut/specs/{dev.name}/")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.json()["missing"], [])

    def assert_nothing_created(self):
        self.assertFalse(Device.objects.filter(name__in=["zcu102-b", "lab-pc-9", "plug-b"]).exists())
        self.assertFalse(Board.objects.exists())

    def test_failure_rolls_back_everything(self):
        d = self.draft()
        d["wiring"]["jtag"]["port"] = "NoSuchPort"
        with self.assertRaises(PlanError) as cm:
            execute(build_plan(d), make_request(self.superuser))
        self.assertEqual(cm.exception.step, "wiring")
        self.assertIn("NoSuchPort", cm.exception.message)
        self.assert_nothing_created()

    def test_plug_outlet_never_added_next_to_template_outlets(self):
        # the plan (from Wiring) said "add outlet 1", but the plug's device type now comes with outlets
        PowerOutletTemplate.objects.create(device_type=self.plug_type, name="A")
        PowerOutletTemplate.objects.create(device_type=self.plug_type, name="B")
        with self.assertRaises(PlanError) as cm:
            execute(build_plan(self.draft()), make_request(self.superuser))
        self.assertEqual(cm.exception.step, "wiring")
        self.assertEqual(cm.exception.message, "plug-b's device type now comes with outlets A, B, so the wizard will "
                         "not add one next to them; check the plug in Wiring again.")
        self.assert_nothing_created()
        self.assertFalse(PowerOutlet.objects.filter(device__name="plug-b").exists())

    def test_plug_template_outlet_missing_is_refused(self):
        d = self.draft()
        d["wiring"]["power"]["plug"].update(outlet="2", outlet_from_type=True)
        with self.assertRaises(PlanError) as cm:
            execute(build_plan(d), make_request(self.superuser))
        self.assertEqual(cm.exception.step, "wiring")
        self.assertIn("no longer comes with outlet 2", cm.exception.message)
        self.assert_nothing_created()

    def test_object_permission_denied_rolls_back(self):
        user = User.objects.create_user("limited", password="x")
        perm = ObjectPermission.objects.create(
            name="add devices elsewhere", actions=["add"], constraints={"site__slug": "elsewhere"}
        )
        perm.object_types.add(ContentType.objects.get_for_model(Device))
        perm.users.add(user)
        with self.assertRaises(PlanError) as cm:
            execute(build_plan(self.draft()), make_request(user))
        self.assertIn("lab-pc-9", cm.exception.message)
        self.assertIn("permission", cm.exception.message)
        self.assertEqual(cm.exception.step, "pc")
        self.assert_nothing_created()

    def test_create_revalidates_outlet_taken(self):
        d = self.draft()
        other = Device.objects.create(name="pdu-2", site=self.site, device_type=self.plug_type,
                                      role=DeviceRole.objects.get(slug="labgrid-power"))
        outlet = PowerOutlet.objects.create(device=other, name="3")
        d["wiring"]["power"].update(mode="outlet", plug=None, outlet=sel(outlet, "pdu-2 / 3"))
        actions = build_plan(d)
        stray = Device.objects.create(name="stray", site=self.site, device_type=self.plug_type,
                                      role=DeviceRole.objects.get(slug="labgrid-power"))
        from dcim.models import PowerPort

        Cable(a_terminations=[PowerPort.objects.create(device=stray, name="in")], b_terminations=[outlet]).save()
        with self.assertRaises(PlanError) as cm:
            execute(actions, make_request(self.superuser))
        self.assertEqual(cm.exception.step, "wiring")
        self.assertEqual(cm.exception.message, "pdu-2 / 3 is already cabled")
        self.assert_nothing_created()

    def test_changelog_names_user(self):
        execute(build_plan(self.draft()), make_request(self.superuser))
        changes = ObjectChange.objects.filter(changed_object_type=ContentType.objects.get_for_model(Device))
        self.assertTrue(changes.exists())
        self.assertFalse(ObjectChange.objects.exclude(user=self.superuser).exists())

    def test_validation_error_names_object(self):
        Device.objects.create(name="lab-pc-9", site=self.site, device_type=self.pc_type,
                              role=DeviceRole.objects.get(slug="labgrid-console-server"))
        with self.assertRaises(PlanError) as cm:
            execute(build_plan(self.draft()), make_request(self.superuser))
        self.assertIn("lab-pc-9", cm.exception.message)
        self.assertEqual(cm.exception.step, "pc")
        self.assertFalse(Device.objects.filter(name="zcu102-b").exists())

    def test_template_port_gets_plan_custom_fields(self):
        from dcim.models import ConsoleServerPortTemplate

        ConsoleServerPortTemplate.objects.create(device_type=self.pc_type, name="zcu102-b-uart")
        execute(build_plan(self.draft()), make_request(self.superuser))
        csp = ConsoleServerPort.objects.get(device__name="lab-pc-9", name="zcu102-b-uart")
        self.assertEqual(csp.custom_field_data["labgrid_serial_path"], "/dev/serial/by-id/usb-X-if00-port0")
        self.assertTrue(csp.cable)

    def existing_ip_draft(self, ip):
        d = self.draft()
        d["wiring"]["ethernet"].update(address="", ip=sel(ip, "192.0.2.88/24"))
        return d

    def test_existing_ip_reused(self):
        from ipam.models import IPAddress

        ip = IPAddress.objects.create(address="192.0.2.88/24")
        board = execute(build_plan(self.existing_ip_draft(ip)), make_request(self.superuser))
        ip.refresh_from_db()
        self.assertEqual(board.device.primary_ip4, ip)
        self.assertEqual(ip.assigned_object.device, board.device)

    def test_existing_ip_taken_meanwhile(self):
        from ipam.models import IPAddress

        ip = IPAddress.objects.create(address="192.0.2.88/24")
        actions = build_plan(self.existing_ip_draft(ip))
        mfr_dev = Device.objects.create(name="other", site=self.site, device_type=self.pc_type,
                                        role=DeviceRole.objects.get(slug="dut"))
        ip.assigned_object = Interface.objects.create(device=mfr_dev, name="e", type="other")
        ip.save()
        with self.assertRaises(PlanError) as cm:
            execute(actions, make_request(self.superuser))
        self.assertEqual(cm.exception.step, "wiring")
        self.assertIn("192.0.2.88", cm.exception.message)
        self.assert_nothing_created()

    def test_deleted_pc_sends_to_pc_step(self):
        pc = Device.objects.create(name="old-pc", site=self.site, device_type=self.pc_type,
                                   role=DeviceRole.objects.get(slug="labgrid-console-server"))
        d = self.draft()
        d["pc"] = {"mode": "existing", "device": sel(pc, "old-pc"), "name": "", "device_type": None, "site": None}
        actions = build_plan(d)
        pc.delete()
        with self.assertRaises(PlanError) as cm:
            execute(actions, make_request(self.superuser))
        self.assertEqual(cm.exception.step, "pc")
        self.assert_nothing_created()
