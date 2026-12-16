from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase

from dcim.models import Device, DeviceRole, DeviceType, Manufacturer, Site
from extras.models import CustomField

from netbox_dut.choices import BoardStateChoices, CheckStatusChoices, ProposalStatusChoices
from netbox_dut.models import Board, CheckResult, ProposedChange, Setup
from netbox_dut.spec import BoardFields, SetupFields

CUSTOM_FIELD_NAMES = [
    "carrier", "daughter_board", "boot_strategy", "exporter_host",
    "runner_label", "labgrid_power", "labgrid_serial_path", "labgrid_sdmux",
]


def make_device(name):
    site, _ = Site.objects.get_or_create(name="s", slug="s")
    mfr, _ = Manufacturer.objects.get_or_create(name="m", slug="m")
    dtype, _ = DeviceType.objects.get_or_create(manufacturer=mfr, model="t", slug="t")
    role, _ = DeviceRole.objects.get_or_create(name="dut", slug="dut")
    return Device.objects.create(name=name, site=site, device_type=dtype, role=role)


class ModelTests(TestCase):
    def test_seeded_setups(self):
        self.assertEqual(Setup.objects.count(), 7)
        sdmux = Setup.objects.get(slug="soc-sdmux")
        self.assertEqual(sdmux.required, ["power", "uart", "sd", "ethernet"])
        self.assertEqual(sdmux.host_needs, ["sdmux"])

    def test_custom_fields_exist(self):
        for name in CUSTOM_FIELD_NAMES:
            self.assertTrue(CustomField.objects.filter(name=name).exists(), name)

    def test_board_fields_roundtrip(self):
        setup = Setup.objects.get(slug="soc-sdmux")
        host = make_device("host1")
        board = Board.objects.create(
            device=make_device("zcu102"), setup=setup, exporter_host=host,
            state=BoardStateChoices.ACTIVE, extra_tags={"a": "b"}, template_vars={"k": "v"},
            kuiper_release="2023_r2", kuiper_bootbin="BOOT.BIN",
        )
        self.assertEqual(board.fields(), BoardFields(
            setup=SetupFields(slug="soc-sdmux", template="soc-sdmux", boot_strategy="BootFPGASoC",
                              required=["power", "uart", "sd", "ethernet"], defaults={}),
            exporter_host="host1", state="active", extra_tags={"a": "b"}, template_vars={"k": "v"},
            boot_files={"kuiper_release": "2023_r2", "kuiper_bootbin": "BOOT.BIN"},
        ))

    def test_board_fields_without_setup_or_host(self):
        board = Board.objects.create(device=make_device("bare"))
        self.assertEqual(board.state, BoardStateChoices.UNMANAGED)
        f = board.fields()
        self.assertIsNone(f.setup)
        self.assertIsNone(f.exporter_host)
        self.assertEqual(f.boot_files, {})

    def test_proposal_unique_per_board_fingerprint(self):
        ProposedChange.objects.create(board_name="b", fingerprint="f1", status=ProposalStatusChoices.OPEN)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ProposedChange.objects.create(board_name="b", fingerprint="f1")
        ProposedChange.objects.create(board_name="b", fingerprint="f2")

    def test_check_result_unique_per_device_level(self):
        dev = make_device("c")
        CheckResult.objects.create(device=dev, level=1, status=CheckStatusChoices.PASS, checked_at="2026-01-01T00:00:00Z")
        with self.assertRaises(IntegrityError), transaction.atomic():
            CheckResult.objects.create(device=dev, level=1, status=CheckStatusChoices.FAIL, checked_at="2026-01-01T00:00:00Z")

    def test_setup_clean_rejects_unknown_kind(self):
        bad = Setup(name="x", slug="x", template="t", boot_strategy="B", required=["power", "bogus"])
        with self.assertRaises(ValidationError):
            bad.clean()
        bad = Setup(name="x", slug="x", template="t", boot_strategy="B", optional=["wifi"])
        with self.assertRaises(ValidationError):
            bad.clean()
        bad = Setup(name="x", slug="x", template="t", boot_strategy="B", host_needs=["gpu"])
        with self.assertRaises(ValidationError):
            bad.clean()
        Setup(name="x", slug="x", template="t", boot_strategy="B", required=["power"], host_needs=["jtag"]).clean()
