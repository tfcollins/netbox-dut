"""Walk the add-board wizard in a fresh NetBox and take the tutorial's screenshots (docs/images/tutorial/).

The tutorial (docs/tutorial-add-a-board.md) adds one board through **DUT lab > Add board**. This
script sets up what a lab already has (a site, roles, device types, a prefix, and the support PC
`lab-pc-4` with a recent agent scan), then drives the wizard in a browser like a person would:
it fills each step, captures it, presses Next, reviews, creates, and captures the Finish page.
Two agent reports for the new board are then posted through the API, the first as it looks before
the PC side is set up and the second after, and the Finish page is captured after each. The
second leaves only power unknown (the agent does not check it in phase 1), so Mark active is
unlocked; the script presses it and captures the active board.

The agent reports are made up here, in the shape `adi-lg agent once` posts
(tests/contract/agent_report_v2.json), with the messages the agent uses. Nothing needs a coordinator
or a real support PC.

Run it against an **empty** NetBox with this plugin (a separate compose project, see
docs/operations.md, "Regenerating the tutorial screenshots"; never production), with a Python that
has Playwright (for example the `playwright` uv tool):

    NETBOX_TOKEN=... ~/.local/share/uv/tools/playwright/bin/python dev/docs_screenshots.py [http://127.0.0.1:8092]

The token must be write-enabled for admin (the dev stack's admin/admin login is used for the
browser). The board must not exist yet: run it once per fresh stack.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from playwright.sync_api import Locator, Page, sync_playwright

_ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
URL = (_ARGS[0] if _ARGS else "http://127.0.0.1:8092").rstrip("/")
TOKEN = os.environ.get("NETBOX_TOKEN", "")
OUT = Path(__file__).resolve().parent.parent / "docs" / "images" / "tutorial"
VIEWPORT = {"width": 1280, "height": 900}
TALL = {"width": 1280, "height": 2000}

# The example, used verbatim by the tutorial text.
SITE = ("Lab", "lab")
PC = "lab-pc-4"
BOARD = "zcu102-ad9081-b"
PLUG = f"{BOARD}-power"
ENTITY = "switch.lab_plug_4"
UART_PATH = "/dev/serial/by-id/usb-FTDI_FT4232H_Device_FT7QX2B1-if01-port0"
JTAG_SERIAL = "210299A8B4C1"
PREFIX = ("192.0.2.0/24", "Lab network")
IP = "192.0.2.87/24"
EXPORTER_CONFIG = f"/etc/labgrid/{PC}.yaml"

# What the agent on lab-pc-4 found: three serial ports (one already exported for another board),
# a JTAG cable and a Vivado install.
HARDWARE = {
    "serial": [
        {
            "link": "/dev/serial/by-id/usb-Silicon_Labs_CP2105_Dual_USB_to_UART_Bridge_Controller_01A3C2F1-if00-port0",
            "tty": "/dev/ttyUSB0",
            "adapter": "Silicon Labs CP2105 Dual USB to UART Bridge Controller",
            "serial": "01A3C2F1",
            "used_by": EXPORTER_CONFIG,
        },
        {"link": UART_PATH, "tty": "/dev/ttyUSB1", "adapter": "FTDI FT4232H Device", "serial": "FT7QX2B1", "used_by": ""},
        {
            "link": "/dev/serial/by-id/usb-FTDI_FT4232H_Device_FT7QX2B1-if02-port0",
            "tty": "/dev/ttyUSB2",
            "adapter": "FTDI FT4232H Device",
            "serial": "FT7QX2B1",
            "used_by": "",
        },
    ],
    "jtag": [{"name": "Digilent JTAG-HS3", "usb_id": "0403:6014", "serial": JTAG_SERIAL}],
    "sdmuxes": [],
    "vivado": [{"path": "/tools/Xilinx/2025.1/Vivado", "xsdb": True}],
    "jtag_users": [],
    "sdmux_users": [],
}
CONFIGS = [{"path": EXPORTER_CONFIG, "exporter": PC, "groups": ["adrv9009-zu11eg"]}]


def api(method: str, path: str, body: dict | None = None):
    req = urllib.request.Request(
        f"{URL}/api/{path.lstrip('/')}",
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": f"Bearer {TOKEN}" if TOKEN.startswith("nbt_") else f"Token {TOKEN}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req) as r:
            text = r.read()
            return json.loads(text) if text else None
    except urllib.error.HTTPError as e:
        raise SystemExit(f"{method} {path}: {e.code} {e.read()[:500]!r}") from None


def find(path: str, **query):
    res = api("GET", f"{path}?{urllib.parse.urlencode(query)}")["results"]
    return res[0] if res else None


def ensure(path: str, lookup: dict, create: dict | None = None):
    return find(path, **lookup) or api("POST", path, {**lookup, **(create or {})})


# --- what a lab sets up once (the tutorial's "Before you start"), plus the support PC ------------
def prerequisites() -> dict:
    ids = {"site": ensure("dcim/sites/", {"slug": SITE[1]}, {"name": SITE[0]})["id"]}
    for slug, name, color in (
        ("dut", "DUT", "2196f3"),
        ("labgrid-console-server", "Labgrid Console Server", "607d8b"),
        ("labgrid-power", "Labgrid Power Control", "ff9800"),
    ):
        ids[slug] = ensure("dcim/device-roles/", {"slug": slug}, {"name": name, "color": color})["id"]
    generic = ensure("dcim/manufacturers/", {"slug": "generic"}, {"name": "generic"})["id"]
    amd = ensure("dcim/manufacturers/", {"slug": "amd"}, {"name": "AMD"})["id"]
    ids["pc-type"] = ensure("dcim/device-types/", {"slug": "lab-pc"}, {"manufacturer": generic, "model": "Lab PC"})["id"]
    plug_type = ensure(
        "dcim/device-types/", {"slug": "labgrid-power-homeassistant"},
        {"manufacturer": generic, "model": "Home Assistant switch"},
    )["id"]
    ensure("dcim/power-outlet-templates/", {"device_type_id": plug_type, "name": "1"},
           {"device_type": plug_type, "type": "nema-5-15r"})
    zcu = ensure("dcim/device-types/", {"slug": "zcu102"}, {"manufacturer": amd, "model": "ZCU102"})["id"]
    for path, name, extra in (
        ("dcim/console-port-templates/", "UART", {"type": "usb-micro-b"}),
        ("dcim/console-port-templates/", "JTAG", {"type": "usb-micro-b"}),
        ("dcim/power-port-templates/", "Power 1", {"type": "dc-terminal"}),
        ("dcim/interface-templates/", "eth0", {"type": "1000base-t"}),
    ):
        ensure(path, {"device_type_id": zcu, "name": name}, {"device_type": zcu, **extra})
    ensure("ipam/prefixes/", {"prefix": PREFIX[0]}, {"description": PREFIX[1], "status": "active"})
    ensure("dcim/devices/", {"name": PC}, {
        "role": ids["labgrid-console-server"], "device_type": ids["pc-type"], "site": ids["site"],
        "status": "active",
    })
    return ids


def post_report(checks: list[dict], applies: list[dict] | None = None) -> None:
    api("POST", "plugins/dut/agent/report/", {
        "report_version": 2, "host": PC, "agent_version": "0.0.0+docs",
        "hardware": HARDWARE, "configs": CONFIGS, "checks": checks, "proposals": [], "applies": applies or [],
    })


def apply_entry(status: str, message: str = "") -> list[dict]:
    """The agent's apply result for the (managed) board: pending while it waits, in_sync once deployed."""
    return [{
        "board": BOARD, "status": status, "message": message,
        "applied_hash": "sha256:7c1e9d4b0a52f6e83b19d7a4c06e5f2188ab3d90e4c7f1562a8b0d3e9f47c6a1" if status == "in_sync" else "",
        "at": "2026-12-14T10:05:00Z",
    }]


def item(kind, name, status, message):
    return {"kind": kind, "item": name, "status": status, "message": message}


def first_report() -> list[dict]:
    """The board's checks before its exporter config and coordinator place exist."""
    return [
        {"board": BOARD, "level": 1, "status": "drift", "items": [
            item("netbox", "missing", "pass", "NetBox has every field and connection the setup needs"),
            item("config", "config", "drift", "no exporter config on this host serves the place"),
            item("place", BOARD, "drift", "place does not exist on the coordinator"),
            item("catalog", "ad9081", "pass", "chip ad9081 and carrier zcu102 are in the coordinator catalog"),
        ]},
        {"board": BOARD, "level": 2, "status": "unknown", "items": [
            item("uart", "UART", "pass", f"{UART_PATH} is on host"),
            item("jtag", "JTAG", "pass", "a JTAG cable is on host"),
            item("power", "Power 1", "unknown", "not checked in phase 1"),
            item("coordinator", BOARD, "unknown", "place does not exist on the coordinator"),
        ]},
    ]


def second_report() -> list[dict]:
    """After the config is written, the exporter restarted and the place created."""
    return [
        {"board": BOARD, "level": 1, "status": "pass", "items": [
            item("netbox", "missing", "pass", "NetBox has every field and connection the setup needs"),
            item("config", "config", "pass", "the deployed exporter config matches NetBox"),
            item("tags", "boot-strategy", "pass", "place tag matches the board spec"),
            item("place", BOARD, "pass", "place exists and has matches"),
            item("catalog", "ad9081", "pass", "chip ad9081 and carrier zcu102 are in the coordinator catalog"),
        ]},
        {"board": BOARD, "level": 2, "status": "unknown", "items": [
            item("uart", "UART", "pass", f"{UART_PATH} is on host"),
            item("jtag", "JTAG", "pass", "a JTAG cable is on host"),
            item("power", "Power 1", "unknown", "not checked in phase 1"),
            item("coordinator", BOARD, "pass", f"every resource group ['{BOARD}'] available"),
        ]},
    ]


# --- the browser ------------------------------------------------------------------------------
class Shots:
    def __init__(self, page: Page):
        self.page = page

    def save(self, name: str, target: Locator | None = None, clip_to: list[Locator] | None = None):
        """Capture ``target`` (an element), the union of ``clip_to`` elements, or the window."""
        path = OUT / f"{name}.png"
        self.page.wait_for_timeout(300)
        if clip_to:
            # Page (not viewport) coordinates, so the union can be cut from a full-page capture.
            boxes = [loc.evaluate(
                "e => { const r = e.getBoundingClientRect();"
                " return {x: r.left + scrollX, y: r.top + scrollY, w: r.width, h: r.height}; }"
            ) for loc in clip_to]
            top = min(b["y"] for b in boxes)
            bottom = max(b["y"] + b["h"] for b in boxes)
            left = min(b["x"] for b in boxes)
            right = max(b["x"] + b["w"] for b in boxes)
            pad = 8
            self.page.screenshot(path=str(path), full_page=True, clip={
                "x": max(left - pad, 0), "y": max(top - pad, 0),
                "width": right - left + 2 * pad, "height": bottom - top + 2 * pad,
            })
        elif target is not None:
            target.screenshot(path=str(path))
        else:
            self.page.screenshot(path=str(path))
        print("wrote", path.relative_to(OUT.parent.parent.parent))

    def goto(self, path: str):
        self.page.goto(f"{URL}{path}")
        self.page.wait_for_load_state("networkidle")

    # NetBox turns most <select>s into TomSelect widgets; set them through TomSelect so they show.
    def choose(self, name: str, label: str):
        select = self.page.locator(f"select[name={name}]")
        value = select.locator("option", has_text=label).first.get_attribute("value")
        select.evaluate("(e, v) => e.tomselect ? e.tomselect.setValue(v) : (e.value = v, e.dispatchEvent(new Event('change', {bubbles: true})))", value)

    def fill(self, name: str, value: str):
        self.page.locator(f"[name={name}]").fill(value)

    def next(self):
        self.page.get_by_role("button", name="Next", exact=True).click()
        self.page.wait_for_load_state("networkidle")

    def card(self) -> Locator:
        return self.page.locator("form.dut-wizard .card").first


def login(browser) -> Page:
    page = browser.new_page(viewport=VIEWPORT, color_scheme="light")
    page.goto(f"{URL}/login/")
    page.fill("input[name=username]", "admin")
    page.fill("input[name=password]", "admin")
    page.click("button[type=submit]")
    page.wait_for_load_state("networkidle")
    return page


def wizard(s: Shots) -> int:
    page = s.page

    # Where the wizard starts: the Add board button on the Boards list.
    s.goto("/plugins/dut/boards/")
    s.save("01-boards-add-button")
    # Tall enough that no form scrolls under NetBox's sticky top bar in element captures.
    page.set_viewport_size(TALL)

    # Step 1: the board.
    s.goto("/plugins/dut/add-board/")
    s.fill("name", BOARD)
    s.choose("device_type", "ZCU102")
    page.locator("#dut-type-ports .alert").wait_for()
    s.fill("carrier", "zcu102")
    s.fill("chip", "ad9081")
    s.choose("site", SITE[0])
    page.locator("body").click(position={"x": 5, "y": 5})  # close any open dropdown
    s.save("02-step-board", page.locator("#page-content"))
    s.next()

    # Step 2: the support PC. First the "new PC" variant, for the tutorial's side note.
    page.locator("input[name=mode][value=new]").check()
    s.fill("name", "lab-pc-5")
    s.choose("device_type", "Lab PC")
    s.save("03b-step-pc-new", s.card())
    page.locator("input[name=mode][value=existing]").check()
    s.choose("device", PC)
    s.save("03-step-pc", s.card())
    s.next()

    # Step 3: the setup.
    page.locator("label.dut-card-pick", has_text="zynqmp-jtag").click()
    s.save("04-step-setup", s.card())
    s.next()

    # Step 4: wiring, filled in as the tutorial says.
    s.choose("power_plug_device_type", "Home Assistant switch")
    page.locator("#dut-power-type").select_option("homeassistant")
    s.fill("power__homeassistant__entity_id", ENTITY)
    s.choose("uart_path", "FT7QX2B1 /dev/ttyUSB1")
    s.choose("jtag_serial", JTAG_SERIAL)
    s.fill("ethernet_address", IP)
    page.locator("body").click(position={"x": 5, "y": 5})
    s.save("05a-step-wiring-power", page.locator(".dut-section-power"))
    s.save("05b-step-wiring-uart-jtag", clip_to=[page.locator(".dut-section-uart"), page.locator(".dut-section-jtag")])
    s.save("05c-step-wiring-ethernet", page.locator(".dut-section-ethernet"))

    # A guardrail: a typed /dev/ttyUSB path is refused. Then put the scanned adapter back.
    s.choose("uart_path", "type its path")
    s.fill("uart_path_typed", "/dev/ttyUSB1")
    s.next()
    page.locator(".dut-section-power").evaluate("e => e.style.display = 'none'")  # banner + UART only
    s.save("06-step-wiring-error", clip_to=[page.locator(".alert-danger").first, page.locator(".dut-section-uart")])
    page.locator(".dut-section-power").evaluate("e => e.style.display = ''")
    s.choose("uart_path", "FT7QX2B1 /dev/ttyUSB1")
    s.fill("uart_path_typed", "")
    s.next()

    # Step 5: review, then Create.
    s.save("07-step-review", page.locator("#page-content"))
    page.get_by_role("button", name="Create").click()
    page.wait_for_load_state("networkidle")
    s.save("08-finish", page.locator("#page-content"))
    return int(page.url.rstrip("/").split("/")[-2])


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    if find("dcim/devices/", name=BOARD):
        raise SystemExit(f"{BOARD} already exists: run against a fresh, empty NetBox")
    if not find("plugins/dut/setups/", slug="zynqmp-jtag"):
        raise SystemExit("Setup zynqmp-jtag missing: is netbox_dut installed and migrated?")
    prerequisites()
    post_report([])  # lab-pc-4's agent scan, minutes old

    with sync_playwright() as p:
        browser = p.chromium.launch()
        s = Shots(login(browser))
        board = wizard(s)
        page = s.page
        device = find("dcim/devices/", name=BOARD)

        post_report(first_report())
        s.goto(f"/plugins/dut/boards/{board}/finish/")
        s.save("09-finish-first-report", page.locator("#page-content"))

        post_report(second_report(), apply_entry("in_sync"))
        s.goto(f"/plugins/dut/boards/{board}/finish/")
        s.save("10-finish-configured", page.locator("#page-content"))

        # Power is "unknown" in phase 1, which Mark active accepts: press it.
        page.locator("#dut-mark-active").click()
        page.wait_for_load_state("networkidle")
        s.save("12-board", page.locator("#page-content"))
        s.goto(f"/dcim/devices/{device['id']}/connections/")
        s.save("11-connections", page.locator("#page-content"))
        browser.close()
    print(json.dumps({"board": board, "device": device["id"]}))


if __name__ == "__main__":
    main()
