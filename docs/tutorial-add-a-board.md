# Tutorial: add a board

This walks through adding one new board to NetBox with the **Add board** wizard, then finishing
the setup on its support PC. You only do this now and then, so every step is spelled out. By the
end you will have:

- the **board** `zcu102-ad9081-b`, a ZCU102 carrier with an AD9081, in NetBox;
- its **power plug** `zcu102-ad9081-b-power`, a Home Assistant switch;
- its UART and JTAG cables recorded on the **support PC** `lab-pc-4`, and its IP address;
- a **Board** record with its Setup, and the board's exporter config and coordinator place on the
  PC side;
- the agent's checks confirming that NetBox and the lab agree.

The wizard asks five sets of questions (Board, Support PC, Setup, Wiring, Review) and writes
**nothing** to NetBox until you press **Create** on the last one. You can go back to any step,
and your answers are kept while you do. After Create, a **Finish** page lists the few things
left to do on the support PC and ticks them off as the agent sees them done.

The screenshots come from a local dev NetBox (NetBox 4.7.2 with netbox-dut). Your menus look the
same; your names, paths and addresses will differ. [How a lab is described in
NetBox](data-model.md) explains why the objects the wizard creates look the way they do.

## Before you start

**Permissions.** You need a NetBox user who may add boards. If the **Add board** menu entry is
missing, or step 1 lists permissions you lack, ask an administrator; the full list is in
[Permissions for the Add board wizard](operations.md#permissions-for-the-add-board-wizard).

**Things that exist once per NetBox.** Most labs have them already. The wizard picks them from
dropdowns and says so when one is missing:

| Object | Example | Where |
|---|---|---|
| A site | `Lab` | Organization → Sites |
| Device roles | `dut`, `labgrid-console-server` (support PCs), `labgrid-power` (plugs) | Devices → Device Roles |
| Device type for the board | `ZCU102`, ideally with component templates: console ports `UART` and `JTAG`, power port `Power 1`, interface `eth0` | Devices → Device Types |
| Device type for the plug | `Home Assistant switch`, with one power outlet template `1` (so Review says "Use outlet 1 of the new plug"; a type without one gets "Add outlet 1") | Devices → Device Types |
| A prefix for the board's IP | `192.0.2.0/24` | IPAM → Prefixes |

Component templates on the board's device type save work: every new ZCU102 gets its ports, named
the way netbox-dut expects (a console port whose name starts with `JTAG` is the JTAG connection;
any other console port is the UART). Without them, the wizard adds the ports it needs.

**Facts about the hardware.** Gather these first:

| Fact | Example | How to find it |
|---|---|---|
| The board's name | `zcu102-ad9081-b` | It becomes the coordinator place name; CI and people find the board by it. Lowercase, no spaces. |
| Carrier and chip | `zcu102`, `ad9081` | The carrier board and the daughter board or chip on it. |
| Which support PC its USB cables plug into | `lab-pc-4` | `hostname -s` on the PC. |
| Which serial adapter is the board's console | `FT7QX2B1`, port `if01` | Plug the board's USB cable in; the wizard lists the PC's adapters. On a PC without the agent yet, `ls -l /dev/serial/by-id/` on the PC. |
| What switches its power | Home Assistant entity `switch.lab_plug_4` | Home Assistant → Settings → Entities, or the PDU and outlet number. |
| Its IP address | `192.0.2.87/24` (a DHCP reservation) | Your DHCP server. Include the prefix length. |

**Plug the cables in first** if you can. When the support PC runs the agent, the wizard lists
what the agent's last scan found on the PC, so you pick the serial adapter and JTAG cable from a
list instead of typing their paths.

## Open the wizard

Open **DUT lab → Add board**, or the **Add board** button on **DUT lab → Boards**.

![The Boards list with its Add board button](images/tutorial/01-boards-add-button.png)

A row of steps runs across the top of every page. Finished steps turn green and are links back.
**Start over** forgets every answer. Every field has its help text right under it.

If you left a board unfinished earlier, **Add board** first says so ("You have an unfinished
board ... (step 3 of 5: Setup)") and offers **Continue** or **Start over**.

## Step 1: Board

The board itself: its name, model and where it sits.

![Step 1: name zcu102-ad9081-b, device type ZCU102, carrier zcu102, chip ad9081, site Lab](images/tutorial/02-step-board.png)

1. **Name**: `zcu102-ad9081-b`. This must equal the labgrid place name.
2. **Device type**: `ZCU102`. The line under it lists the ports this type creates, so the
    Wiring step is no surprise.
3. **Carrier**: `zcu102`. **Chip / daughter board**: `ad9081`. They become the place's
    `carrier` and `daughter-board` tags. Leave the chip empty for a board without one, such as a
    Raspberry Pi.
4. **Site**: `Lab`. **Location** and **Rack** are optional.
5. **Role**: leave it at `dut`.
6. **Runner label**: only if a GitHub runner is tied to this board.
7. **Next**.

If the name is taken, the step stays put and says so in red. If the coordinator already has a
place with that name, you get a warning to tick before you can go on (when the board already runs
under labgrid, adopting it through its proposal may be what you want). "Couldn't check the
coordinator" is only information: NetBox could not ask the coordinator, so that check was skipped.

## Step 2: Support PC

The PC the board's USB cables plug into. Its `labgrid-exporter` serves the board to the
coordinator, and its agent checks the board.

![Step 2: an existing PC, lab-pc-4, agent seen minutes ago](images/tutorial/03-step-pc.png)

1. Leave **An existing PC** selected.
2. **PC**: `lab-pc-4`. Each PC shows when its agent last reported ("agent seen 0 min ago"); if
    that report is under an hour old, the next steps list the PC's hardware, and if it is older
    you get a warning and type paths instead of picking them.
3. **Next**.

!!! note "If the PC is new"
    Choose **A new PC** and type its short hostname (`hostname -s` on the PC), its device type
    and site. The wizard adds it with the `labgrid-console-server` role. A new PC has no agent
    report yet, so step 4 asks you to type the serial path and the JTAG cable's USB serial, and
    the Finish page starts with installing the agent.

    ![Step 2 with A new PC: hostname lab-pc-5, device type Lab PC](images/tutorial/03b-step-pc-new.png)

## Step 3: Setup

A Setup says how the board boots and which connections it needs. The step lists every Setup with
the connections it requires (blue) and its boot strategy. Setups that need hardware the PC's scan
did not find, such as a JTAG cable or Vivado, are dimmed and warn when picked.

![Step 3: the Setup cards, zynqmp-jtag picked](images/tutorial/04-step-setup.png)

1. Pick **zynqmp-jtag**: the ZCU102 boots over JTAG. It needs power, UART, JTAG and Ethernet,
    so step 4 asks for exactly those.
2. Check the **template variables** that open under the picked card. `root_target` is the JTAG
    target of the ARM cluster: `1` on ZynqMP boards, already filled in. Leave
    `microblaze_target` empty unless the design has a MicroBlaze. A variable the Setup has a
    default for shows it greyed ("Setup default: ..."); leave it empty to use that default, so
    the board follows any later change to it. Only what is in the boxes is stored on the board.
3. **Kuiper boot files** are optional; leave them closed unless the board needs a specific
    Kuiper release or files.
4. **Next**.

## Step 4: Wiring

What each of the board's ports is cabled to, one section per connection the Setup needs. The
**Board port** dropdown in each section offers the device type's ports of that kind; the wizard
never renames a port.

### Power

![Step 4, Power: a new plug, Home Assistant switch, entity switch.lab_plug_4](images/tutorial/05a-step-wiring-power.png)

1. **Power from**:
    - **A free outlet already in NetBox** if the board is on a PDU or plug NetBox knows: pick the
      outlet. Only outlets with no cable are listed, grouped by device and power type. Greyed
      outlets are ones labgrid could not switch, with the reason: the device has no power type in
      NetBox, its power settings lack something the type needs (e.g. an APC PDU's address), or
      the outlet's name is not something labgrid can read as the outlet. For example an APC PDU
      outlet named `Outlet 4` is greyed, because labgrid needs the number alone, and so is one
      named `04` or `010`, which labgrid would read as a different number: rename it to `4` or
      `10` in NetBox (or pick another outlet). Some plugs switch as a whole (a
      Tasmota or Home Assistant plug, or a Kasa strip NetBox knows with one outlet): an outlet on
      one whose other outlets already feed a board is greyed too, because power-cycling your
      board would cycle that one. If its other outlets are free, or a one-outlet Kasa plug's
      outlet is named like a socket (`3`), Wiring warns and asks you to tick "I understand".
    - **A new plug** otherwise, as here. **Plug name** is filled in for you
      (`zcu102-ad9081-b-power`). **Plug device type**: `Home Assistant switch`.
      **Power type**: `Home Assistant switch`. **Home Assistant entity_id**:
      `switch.lab_plug_4`.

        A power type that picks an outlet on the device asks for it as **Outlet: ...**, for
        example **Outlet: Outlet number** for an APC PDU. labgrid does not store that answer
        anywhere else: it reads it back from the name of the NetBox outlet the board is cabled
        to, and how it reads the name depends on how many outlets the plug has. So the wizard
        checks that your answer comes back unchanged:

        - **The plug's device type has no outlets of its own.** The plug gets one outlet, named
          after your answer (`5`); Review shows "Add outlet 5". A plug that switches as a whole
          (a single smart plug, or a power type with no outlet setting) leaves the answer blank,
          and the outlet is named `1`. labgrid always switches a one-outlet plug whole, so a
          socket number such as `2` is refused here.
        - **The device type comes with outlets** (outlet templates, e.g. a 4-socket strip with
          outlets `1` to `4`). NetBox gives the new plug all of them, and the board is cabled to
          the one your answer names; the wizard never adds another next to them. Review shows
          "Use outlet 2 of the new plug (from its device type)". If your answer names none of
          them, Wiring lists the outlets the type comes with. A blank answer (the whole device)
          is refused for a type with several outlets, because labgrid would read outlet `1` as
          socket 1, not the whole strip: give the socket.

        One board gets one outlet, so a list such as `1,2` is refused.

2. The blue box names the environment variables the PC will need for this power type, here
    `HOMEASSISTANT_URL` and `HOMEASSISTANT_TOKEN`. Only the names: **URLs, tokens and passwords
    never go into NetBox**. They go in a file on the PC at the end.

### UART and JTAG

![Step 4, UART and JTAG: the FT4232H adapter and the JTAG-HS3 cable picked from the PC's scan](images/tutorial/05b-step-wiring-uart-jtag.png)

1. **Serial adapter**: the adapters the agent found on `lab-pc-4`, with their `ttyUSB` names to
    help you tell them apart. Greyed entries are already used by another board. Pick the board's:
    `FTDI FT4232H Device FT7QX2B1 /dev/ttyUSB1`. The wizard stores its stable
    `/dev/serial/by-id/...` path, never the `ttyUSB` name.
2. If the adapter is not listed (not plugged in yet), choose **Not plugged in yet — type its
    path** and type the `/dev/serial/by-id/...` path.
3. **JTAG cable**: the cables the agent found. Pick the board's, or **Not listed / not plugged in
    yet**; the JTAG connection is recorded either way.

The wizard checks what you type. A `/dev/ttyUSB1` path, for example, is refused, because those
numbers change across reboots:

![The UART section refusing /dev/ttyUSB1: use the /dev/serial/by-id/ path](images/tutorial/06-step-wiring-error.png)

Any problem keeps you on the step, with a red line at the top saying how many are left and each
one under its field. Fix it and press **Next** again.

### SD mux

This tutorial's Setup has no SD card, so this section is not shown. A Setup that boots from an
SD card through a mux, such as **soc-sdmux**, adds an **SD mux** section. Its dropdown lists the
SD muxes the PC's scan sees, each marked with its NetBox name if it has one and greyed if
another board uses it (without a recent scan, it lists the muxes already in NetBox). Pick the
board's mux: one already in NetBox is cabled to its `DUT` interface; one the scan found but
NetBox lacks is added from the scan's details, with the name and device type you give it. If the
mux is not listed, choose **A new SD mux** and type its **name** (filled in as `<board>-sdmux`),
**device type**, **USB serial**, the **/dev/sg\*** device on the PC that switches it, and the
card's **boot partition** through it (e.g. `/dev/disk/by-id/usb-...-part1`).

### Ethernet

![Step 4, Ethernet: address 192.0.2.87/24](images/tutorial/05c-step-wiring-ethernet.png)

1. **IP address**: `192.0.2.87/24`, with the prefix length. It becomes the board's primary IP,
    which is the target address in the exporter config.
2. Or pick a **Prefix** and press **Next free** to fill in its first free address.

The wizard says if the address belongs to another device, and asks you to tick a warning if no
prefix in NetBox contains it. **Next**.

## Step 5: Review and Create

![Step 5: the list of everything Create will do](images/tutorial/07-step-review.png)

The Review lists, in order, every object Create will add and every cable it will connect, plus
any warnings you ticked on the way. A new plug's line shows its power type and settings. Nothing
has been written yet. Use **Back** or the step links to change anything.

Press **Create** once. If the draft changed since the page was opened (say, in another tab),
Create refuses and shows the plan again. Everything is written in one go: if any part fails (say someone cabled that
outlet a minute ago), nothing is kept and the wizard sends you back to the step that needs
another look. The new board starts in state **Onboarding**.

## Finish on the support PC

Create takes you to the board's **Finish** page. It lists what is left to do on the support PC.
Each item ticks itself off when the PC's agent reports it done (every five minutes), and the
page refreshes by itself every 30 seconds. You can come back to it later with the **Finish setup** button on the Board page.

![The Finish page right after Create: the agent is installed; the config, place and checks are still to do](images/tutorial/08-finish.png)

On `lab-pc-4`:

1. **Install the agent.** Already ticked here: `lab-pc-4` runs it. On a new PC, follow
    [Installing the agent on a support PC](agent-and-api.md#installing-the-agent-on-a-support-pc).
    The item ticks when the PC sends its first scan.

2. **Exporter config** and 3. **Coordinator place** need nothing from you. The wizard created the
    board **managed**, so `lab-pc-4`'s agent writes the exporter config from NetBox, restarts the
    board's exporter, and creates the coordinator place and its tags on its next run (see
    [Managed boards](operations.md#managed-boards)). Both items show "The agent writes it from
    NetBox" and "The agent creates it", with no command to copy, and tick together when the board's
    **Apply** status is **In sync**. While the board is **Pending** or **Failed**, the item shows
    the agent's message, for example "waiting for the agent" before its first run, or "waiting for place zcu102-ad9081-b to be released" when a CI job holds the place.

    The agent's config for this board looks like this (you can also print it by hand with
    `adi-lg agent render zcu102-ad9081-b`, which is how an unmanaged board is done):

    ```yaml
    ZCU102_AD9081:
      NetworkService:
        cls: NetworkService
        address: 192.0.2.87
        username: root
        password: analog
      RawSerialPort:
        cls: RawSerialPort
        port: /dev/serial/by-id/usb-FTDI_FT4232H_Device_FT7QX2B1-if01-port0
        speed: 115200
      XilinxDeviceJTAG:
        cls: XilinxDeviceJTAG
        root_target: 1
      XilinxVivadoTool:
        cls: XilinxVivadoTool
        vivado_path: /tools/Xilinx/2025.1/Vivado
        xsdb_path: null
      HomeAssistantOutlet:
        cls: HomeAssistantOutlet
        entity_id: switch.lab_plug_4
        url: '{{ env["HOMEASSISTANT_URL"] }}'
        token: '{{ env["HOMEASSISTANT_TOKEN"] }}'
    # needs env: HOMEASSISTANT_URL, HOMEASSISTANT_TOKEN
    ```

    The `# needs env:` line names the variables the exporter must have. Put their values in a
    root-only environment file, e.g. `/etc/labgrid/power.env` (mode 600), and load it into the
    exporter's systemd unit with an `EnvironmentFile=` drop-in. labgrid-plugins'
    `onboarding-a-lab-host.rst` covers the exporter unit itself.

4. **Checks pass.** Every item of checks 1 and 2 must pass; see below for the unknowns that
    are accepted. Until then the item lists what still blocks **Mark active**, one line per
    item, e.g. "uart UART0: ... is not on host".

### Reading the checks

After the agent's next run, each item shows what it found. Here the agent has seen the board
before it has applied the config and created the place:

![The Finish page after the first agent report: no exporter config serves the place; the place does not exist](images/tutorial/09-finish-first-report.png)

- "no exporter config on this host serves the place" and "place does not exist on the coordinator"
  mean the agent has not applied the board yet (the items say "waiting for the agent"). The Apply panel on the Board page says why:
  Pending (for example, a CI job holds the place) or Failed, with the reason.
- Check 2 lists anything NetBox expects on the PC that is not there, for example
  "... is not on host" when the UART adapter is unplugged or its path in NetBox is wrong.

Fix what the items name and wait for the next run, or run `adi-lg agent once` on the PC to
check now. Once the agent has applied the board (**In sync**), all four items are ticked and **Mark
active** unlocks:

![The Finish page with every item ticked and Mark active unlocked](images/tutorial/10-finish-configured.png)

**Mark active** unlocks when every item of checks 1 and 2 passes; only what the agent cannot
check yet may stay unknown:

- **Power** is always "not checked in phase 1", so check 2 shows **Unknown**. The page says
  "Power is not checked yet (agent phase 1)." under item 4.
- For a board without a chip, the coordinator catalog check is skipped, and the page says
  "No chip, so the catalog check is skipped."

Any other unknown, drift or failure keeps it locked. Press **Mark active** to move the board
from Onboarding to Active. It needs the change board permission.

## Look at the result

The board's **Connections** tab draws everything cabled to it: the plug on the left, the support
PC with each port and its serial path on the right, and the IP address.

![The Connections tab for zcu102-ad9081-b](images/tutorial/11-connections.png)

Mark active takes you to the Board page, now in state **Active**. It shows the Setup, support
PC, template variables, the latest checks and the **Apply** panel (managed, status, message, the applied hash and when it was applied). **DUT lab →
Boards** lists every board with its checks, and **DUT lab → Hosts** shows each support PC's last
report.

![The Board page for zcu102-ad9081-b](images/tutorial/12-board.png)

To see what NetBox tells the agent about the board, ask the spec API. `missing` is empty when
the board has everything its Setup needs:

```sh
curl -s -H "Authorization: Bearer $TOKEN" https://netbox.example.org/api/plugins/dut/specs/zcu102-ad9081-b/ | jq '.missing, .tags'
```

```json
[]
{
  "boot-strategy": "BootZynqMPJTAG",
  "carrier": "zcu102",
  "daughter-board": "ad9081",
  "board-location": "Lab"
}
```

## If the agent proposes a change

When the agent finds something NetBox doesn't know, for example a serial path or IP that
differs, it raises a **proposal** instead of editing NetBox. Open it from the Board page or
**DUT lab → Proposals**, compare "found" with "NetBox", and click **Apply** to make the edit as
yourself (it shows in the change log) or **Dismiss** to drop it.

## Doing it by hand

The wizard covers one board with one power connection, one UART, at most one JTAG cable and SD
mux, and its Ethernet address. For anything else (a second power input, a patch panel, editing a
board that exists) make the same objects in NetBox directly. [How a lab is described in
NetBox](data-model.md) has the conventions; in short:

1. **Support PC**: a device named after the PC's short hostname, role `labgrid-console-server`.
    For each USB cable from a board, a console server port on it. A UART port gets the custom
    field **Labgrid serial device path** set to its `/dev/serial/by-id/...` path; a JTAG port gets
    the cable's USB serial in the same field (and in its description, for reading).
2. **Power**: a device per plug or PDU, role `labgrid-power`, with power outlets. Name each
    outlet after the power type's outlet answer (a PDU's outlet number, e.g. `5`, not
    `Outlet 5`), because labgrid reads the answer from the outlet's name; a single plug has one
    outlet named `1`, which labgrid reads as the whole plug. Its custom field **Labgrid power control** holds the power
    type and the settings that identify the device, e.g.
    `{"type": "homeassistant", "entity_id": "switch.lab_plug_4"}` or
    `{"type": "apc", "address": "pdu1"}`, never the outlet, and never a URL, token or password.
3. **Board**: a device named after the place, role `dut`, with custom fields **Carrier** and
    **Daughter board / chip**. Its ports come from the device type: console ports `UART` and
    `JTAG...`, a power port, an interface.
4. **Cables**: board `UART` and `JTAG` to the PC's console server ports, the board's power port
    to the outlet.
5. **IP**: an IP address on the board's interface, made the device's primary IP.
6. **Board record**: **DUT lab → Boards → Add** with the device, Setup, exporter host (the PC),
    template variables and state.

Then finish on the support PC as above: the Board page has no Finish link for a board that is
not Onboarding, but `adi-lg agent render` works for any board in NetBox.

labgrid-plugins' `adi-lg netbox add-hardware` asks similar questions in a terminal and writes
the same objects (`docs/source/user-guide/netbox-onboarding.rst` in labgrid-plugins).
