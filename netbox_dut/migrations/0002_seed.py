"""Seed the labgrid custom fields and the seven stock Setups. Idempotent; reverse is a no-op."""

from django.db import migrations

# Mirrors labgrid-plugins adi_lg_plugins/tools/netbox/client.py CUSTOM_FIELDS: name -> (label, type, object type).
CUSTOM_FIELDS = {
    "carrier": ("Carrier", "text", "dcim.device"),
    "daughter_board": ("Daughter board / chip", "text", "dcim.device"),
    "boot_strategy": ("Boot strategy", "text", "dcim.device"),
    "exporter_host": ("Exporter SSH target", "text", "dcim.device"),
    "runner_label": ("GitHub runner label", "text", "dcim.device"),
    "labgrid_power": ("Labgrid power control", "json", "dcim.device"),
    "labgrid_serial_path": ("Labgrid serial device path", "text", "dcim.consoleserverport"),
    "labgrid_sdmux": ("Labgrid SD mux", "json", "dcim.device"),
}

JTAG_HOST = ["jtag", "vivado"]
# slug, boot_strategy, required, host_needs (template == slug)
SETUPS = [
    ("fabric-jtag", "BootFabric", ["power", "uart", "jtag", "ethernet"], JTAG_HOST),
    ("rpi-ssh", "BootRPI", ["power", "uart", "ethernet"], []),
    ("soc-sdmux", "BootFPGASoC", ["power", "uart", "sd", "ethernet"], ["sdmux"]),
    ("soc-selmap", "BootSelMap", ["power", "uart", "ethernet"], []),
    ("soc-ssh", "BootFPGASoCSSH", ["power", "uart", "ethernet"], []),
    ("soc-tftp", "BootFPGASoCTFTP", ["power", "uart", "jtag", "ethernet"], JTAG_HOST),
    ("zynqmp-jtag", "BootZynqMPJTAG", ["power", "uart", "jtag", "ethernet"], JTAG_HOST),
]


def seed(apps, schema_editor):
    CustomField = apps.get_model("extras", "CustomField")
    ContentType = apps.get_model("contenttypes", "ContentType")
    ObjectType = apps.get_model("core", "ObjectType")
    Setup = apps.get_model("netbox_dut", "Setup")

    for name, (label, cf_type, object_type) in CUSTOM_FIELDS.items():
        if CustomField.objects.filter(name=name).exists():
            continue
        app_label, model = object_type.split(".")
        # ContentType/ObjectType rows are normally made by post_migrate, which has not run yet on a fresh DB;
        # create them here (NetBox's post_migrate handler fills in public/features on the existing rows).
        ct, _ = ContentType.objects.get_or_create(app_label=app_label, model=model)
        ot = ObjectType.objects.filter(pk=ct.pk).first()
        if ot is None:
            ot = ObjectType.objects.create(
                contenttype_ptr=ct, app_label=app_label, model=model, public=False, features=[]
            )
        cf = CustomField.objects.create(name=name, label=label, type=cf_type)
        cf.object_types.add(ot)

    for slug, strategy, required, host_needs in SETUPS:
        Setup.objects.get_or_create(
            slug=slug,
            defaults={
                "name": slug,
                "template": slug,
                "boot_strategy": strategy,
                "required": required,
                "optional": [],
                "host_needs": host_needs,
                "defaults": {},
            },
        )


class Migration(migrations.Migration):
    dependencies = [
        ("netbox_dut", "0001_initial"),
        ("extras", "0144_customfield_status"),
        ("core", "0026_populate_job_execution_time"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
