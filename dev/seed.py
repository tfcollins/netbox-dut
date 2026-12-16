"""Seed the local dev NetBox with DUTs shaped exactly like `adi-lg netbox add-hardware` makes them.

Run with labgrid-plugins' venv so its own client helpers write the data:
    python dev/seed.py [http://127.0.0.1:8091] [token]   # with labgrid-plugins installed
Idempotent: re-running leaves existing devices and cables as they are.
"""

import sys

from adi_lg_plugins.tools.netbox import client as lg

URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8091"
TOKEN = sys.argv[2] if len(sys.argv) > 2 else "0123456789abcdef0123456789abcdef01234567"
SITE = "lab"

nb = lg.connect(URL, TOKEN)
if not nb.dcim.sites.get(slug=SITE):
    nb.dcim.sites.create(name="Lab", slug=SITE)
lg.ensure_schema(nb)

# --- DUT 1: fully wired, Ethernet through a patch panel --------------------------------------
board = lg.create_or_update_device(
    nb,
    "zcu102-ad9081",
    carrier="zcu102",
    site_slug=SITE,
    custom_fields={
        "carrier": "zcu102",
        "daughter_board": "ad9081",
        "boot_strategy": "BootFPGASoC",
        "exporter_host": "labgrid@192.0.2.41",
        "runner_label": "zcu102_ad9081",
    },
)
for line in (
    lg.connect_power(nb, board, site_slug=SITE, device="pdu-1", settings={"type": "apc", "host": "192.0.2.50"}, outlets=["3"])
    + lg.connect_console(nb, board, kind=lg.UART, site_slug=SITE, device="lab-pc", port="ttyUSB0",
                         path="/dev/serial/by-id/usb-FTDI_FT4232H_Device_FT6ZY2X3-if01-port0")
    + lg.connect_console(nb, board, kind=lg.JTAG, site_slug=SITE, device="lab-pc", port="jtag-hs3")
    + lg.connect_sdmux(nb, board, site_slug=SITE, device="sdmux-2", serial="000000001234",
                       settings={"control": "/dev/sg2", "boot_partition": "/dev/sdb1"})
):
    print(line)


def device(name, model, role=("patch-panel", "Patch Panel", "9e9e9e")):
    found = nb.dcim.devices.get(name=name)
    if found:
        return found
    site = nb.dcim.sites.get(slug=SITE)
    r = nb.dcim.device_roles.get(slug=role[0]) or nb.dcim.device_roles.create(name=role[1], slug=role[0], color=role[2])
    m = nb.dcim.manufacturers.get(slug="generic")
    t = nb.dcim.device_types.get(slug=model.lower()) or nb.dcim.device_types.create(manufacturer=m.id, model=model, slug=model.lower())
    return nb.dcim.devices.create(name=name, site=site.id, role=r.id, device_type=t.id)


def get_or(endpoint, **kw):
    create = kw.pop("_create", {})
    new = {("device" if k == "device_id" else k): v for k, v in kw.items()}
    return endpoint.get(**kw) or endpoint.create(**new, **create)


def cable(a_type, a_id, b_type, b_id, **kw):
    a = {"object_type": a_type, "object_id": a_id}
    existing = nb.dcim.cables.filter(termination_a_type=a_type, termination_a_id=a_id)
    if list(existing):
        return
    nb.dcim.cables.create(a_terminations=[a], b_terminations=[{"object_type": b_type, "object_id": b_id}], **kw)


pp = device("pp-1", "PatchPanel24")
switch = device("lab-switch", "USW-24", role=("switch", "Switch", "4caf50"))
rear = get_or(nb.dcim.rear_ports, device_id=pp.id, name="rear 1", _create={"type": "8p8c", "positions": 1})
front = nb.dcim.front_ports.get(device_id=pp.id, name="1") or nb.dcim.front_ports.create(
    device=pp.id, name="1", type="8p8c", rear_ports=[{"position": 1, "rear_port": rear.id, "rear_port_position": 1}]
)
gi = get_or(nb.dcim.interfaces, device_id=switch.id, name="Gi0/12", _create={"type": "1000base-t"})
eth0 = get_or(nb.dcim.interfaces, device_id=board.id, name="eth0", _create={"type": "1000base-t"})
get_or(nb.dcim.interfaces, device_id=board.id, name="eth1", _create={"type": "1000base-t"})  # left unplugged
cable("dcim.interface", eth0.id, "dcim.frontport", front.id, label="C-0042", color="aa1409")
cable("dcim.rearport", rear.id, "dcim.interface", gi.id)

# --- DUT 2: only power and exporter_host -> the host shows as a logical link -------------------
board2 = lg.create_or_update_device(
    nb, "adrv9009-zu11eg", carrier="adrv9009zu11eg", site_slug=SITE,
    custom_fields={"carrier": "adrv9009zu11eg", "exporter_host": "labgrid@192.0.2.200", "boot_strategy": "BootSelMap"},
)
print(*lg.connect_power(nb, board2, site_slug=SITE, device="pdu-1", settings={"type": "apc", "host": "192.0.2.50"}, outlets=["4"]), sep="\n")
print("devices:", {d.name: d.id for d in nb.dcim.devices.all()})
