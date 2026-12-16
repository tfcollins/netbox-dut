# How a lab is described in NetBox

netbox-dut reads ordinary NetBox objects: devices, ports, cables, IP addresses and custom fields.
It adds a few models of its own for what NetBox has no place for. Data that follows the
conventions on this page shows up correctly on the Connections tab, in the board spec, and in the
agent's checks.

The conventions are the ones labgrid-plugins' `adi-lg netbox add-hardware` writes
(`adi_lg_plugins/tools/netbox/client.py`), so boards added by hand and by that command look the same.

## Devices

| Device | Role (slug) | What it is |
|---|---|---|
| The board (DUT) | `dut` or `labgrid-target` | The board under test. Its **name must equal the labgrid coordinator place name**: the agent and the spec API look boards up by it. Its device type is the carrier (ZCU102, ZC706, ...). |
| The support PC | `labgrid-console-server` | The exporter host: the PC the board's USB serial, JTAG and SD mux cables plug into, running `labgrid-exporter` and the agent. Its console server ports are the far ends of the board's UART and JTAG cables. |
| A power plug or PDU outlet | `labgrid-power` | One device per plug or PDU, with its power outlets. Its `labgrid_power` custom field says how labgrid switches it. When the power type picks an outlet (a PDU's outlet number, a relay's index), each outlet is named after that answer, e.g. `5` (not `Outlet 5` or `05`: the Add board wizard greys outlets whose name labgrid cannot read), and labgrid reads it from the name, not from `labgrid_power`; a single switch has one outlet named `1`, which labgrid reads as the whole device. |
| An SD mux | `labgrid-sd-mux` | A USB SD mux; its NetBox serial number is the mux's USB serial, and `labgrid_sdmux` holds its paths. |

Which roles get the Connections tab is configurable (`roles` in [Configuration](operations.md#configuration));
the default covers both `dut` and `labgrid-target`.

The support PC's device name should be the PC's short hostname. The agent identifies itself
by hostname, unless `AGENT_HOST_DEVICE` is set in its environment (see [The agent and the API](agent-and-api.md)).
A board and its support PC cannot share a name, because NetBox device names are unique per site.

> **Older boards may use a different layout.** A lab that named each board after its support PC
> has no separate PC device. Its Board's exporter host is then the board device itself, and the
> UART and JTAG cables may end on one shared console server device. The checks still work,
> because the agent also finds boards through their coordinator places. New boards should follow
> the layout on this page.

## Ports and how each connection is recognized

The Connections tab and the board spec sort every cable from the board into a kind. These rules
come from `netbox_dut/graph.py`:

| Kind | On the board | Cabled to | Recognized by |
|---|---|---|---|
| Power | a **power port** (e.g. `Power 1`) | a power outlet on a `labgrid-power` device | any power port |
| UART | a **console port** (e.g. `UART`) | a console server port on the support PC | any console port whose name does not start with `jtag` |
| JTAG | a **console port** named `JTAG...` | a console server port on the support PC | console port name starts with `jtag` (any case) |
| SD mux | an **interface** named `SD...` | the mux's `DUT` interface | interface name starts with `sd`, or the far device has role `labgrid-sd-mux` |
| Ethernet | an **interface** (e.g. `eth0`) | a switch or patch panel (optional) | any other interface; traced through patch panels |

A setup that needs Ethernet is satisfied by the board's **primary IP** (the board's target IP). The
cable itself is optional.

Ports with nothing plugged in are drawn too, so a missing cable is visible.

## Custom fields

The plugin's migration creates these if they are missing, with the same names and types
labgrid-plugins uses:

| Field | On | Type | Meaning |
|---|---|---|---|
| `carrier` | Device | text | Carrier board, e.g. `zcu102`. Becomes the `carrier` place tag. |
| `daughter_board` | Device | text | Chip / daughter board, e.g. `ad9081`. The spec calls it `chip`. |
| `runner_label` | Device | text | GitHub runner label; becomes the `runner` place tag. |
| `boot_strategy` | Device | text | Used only when the board has no Setup; otherwise the Setup's strategy wins. |
| `exporter_host` | Device | text | Legacy SSH target (`user@host`). Drawn as a dashed "logical" link when no console cable reaches a PC. The board's real exporter host is the Board record's. |
| `labgrid_power` | Device (power plug) | json | How labgrid switches the plug, e.g. `{"type": "homeassistant", "entity_id": "switch.lab_plug_4"}` or `{"type": "vesync", "outlet_names": "Bench A"}`. **Never credentials.** |
| `labgrid_sdmux` | Device (SD mux) | json | e.g. `{"sdmux_path": "/dev/sg0", "boot_partition": "/dev/disk/by-label/BOOT"}`. |
| `labgrid_serial_path` | Console server port | text | For a UART, the stable device path on the support PC, e.g. `/dev/serial/by-id/usb-FTDI_..-if01-port0`. For a JTAG cable, its USB serial, e.g. `210300000A02`. |

The keys inside `labgrid_power` depend on the power type. labgrid-plugins defines them in
`adi_lg_plugins/power.py` (`POWER_TYPES`). Credentials (Home Assistant URL and token, VeSync
login, ...) stay in an environment file on the support PC. The exporter config reads them as
`{{ env["HOMEASSISTANT_TOKEN"] }}`.

## Plugin models

All of them are under the **DUT lab** menu.

### Setup

A **Setup** is a typical way of wiring and booting a board: an exporter template, a boot strategy,
and the connections it needs. The migration seeds one per exporter template in labgrid-plugins:

| Setup | Boot strategy | Needs | Host needs |
|---|---|---|---|
| `fabric-jtag` | BootFabric | power, uart, jtag, ethernet | jtag, vivado |
| `rpi-ssh` | BootRPI | power, uart, ethernet | |
| `soc-sdmux` | BootFPGASoC | power, uart, sd, ethernet | sdmux |
| `soc-selmap` | BootSelMap | power, uart, ethernet | |
| `soc-ssh` | BootFPGASoCSSH | power, uart, ethernet | |
| `soc-tftp` | BootFPGASoCTFTP | power, uart, jtag, ethernet | jtag, vivado |
| `zynqmp-jtag` | BootZynqMPJTAG | power, uart, jtag, ethernet | jtag, vivado |

A Setup also holds `optional` connections and `defaults`: template variables every board on it
gets unless the board overrides them.

### Board

A **Board** attaches one-to-one to a DUT device and holds what the cables and custom fields can't:

| Field | Meaning |
|---|---|
| Device | The DUT device. |
| Setup | Which Setup the board uses. |
| Exporter host | The support PC's **device**. The agent on that PC asks NetBox for the boards whose exporter host is its device. |
| State | `active`, `unmanaged` (no Setup fits; the agent still checks it), and `onboarding` / `pending`, which phase 1 does not use yet. |
| Template variables | Per-board values for the exporter template, e.g. `{"root_target": 1}` or a bitstream path. |
| Extra tags | Place tags NetBox can't compute, e.g. `{"hdl-config": "..."}`. |
| Managed | Whether the agent deploys the board's exporter config from NetBox (see [Managed boards](operations.md#managed-boards)). The Add board wizard sets it; only **Manage** (gated on check 1) and **Stop managing** on the Board page change it: it is read-only in the REST API. Independent of State. |
| Apply status | Read-only, set by the agent's report: `not_managed`, `in_sync`, `pending` or `failed`. On a board that is not managed, `pending` or `failed` means Stop managing is still being carried out or failed. |
| Apply message | Read-only, one line (at most 200 characters): why the board is pending or what failed. |
| Applied hash | Read-only. `sha256:` of the exporter config the agent last wrote; it covers the spec, the templates and the host-scan facts the render used. Cleared when the agent reports the board Not managed after Stop managing. |
| Applied at | Read-only. When the applied hash last changed. |
| Kuiper release, Boot.bin, Devicetree, Kernel | The board's default Kuiper boot files, as the exporter's `KuiperRelease` resource takes them. |

### Check result

The agent's latest result for a board, one per level:

- **Level 1, records agree:** NetBox has everything the Setup needs. The config rendered from
  NetBox matches the deployed exporter config. The coordinator place exists, its tags match, and
  the chip is in the coordinator catalog.
- **Level 2, hardware present:** the UART path, JTAG cable and SD mux NetBox names are on the
  support PC, and the coordinator shows the exporter's resources as available. Power is not
  checked in phase 1.

Each item is `pass`, `drift` (a record disagrees), `fail` (hardware missing) or `unknown`
(couldn't tell). A level is `drift` if any item drifts or fails, otherwise `unknown` if any item is
unknown, otherwise `pass`. Badges appear on the Board page,
on the Boards list and on the Connections tab's edges.

Level 3 (wiring proven by switching power and booting) is planned for onboarding and is not built.

### Host scan

What the agent found on a support PC: serial adapters, JTAG cables, SD muxes, Vivado installs,
and the exporter configs it runs. Shown on **DUT lab → Hosts** with the time of the last report.
A host with no report in 15 minutes is marked stale.

### Proposed change

When the agent finds something NetBox doesn't know, it proposes a change rather than making it:
a new serial path, a board's IP, a hand-made board to adopt, and so on. Each proposal shows what
was found, what NetBox says, and the exact edits. **Apply** makes those edits as the person who
clicks it, so the change log names them. **Dismiss** drops the proposal.

If someone edited the value in NetBox after the agent's report, Apply refuses and marks the
proposal `stale`. A proposal the agent stops reporting because the problem went away becomes
`obsolete`. It reopens if the problem comes back.

The edits a proposal may make are limited to an allowlist (`netbox_dut/proposals.py`):

- Board fields;
- the labgrid custom fields on devices and console server ports;
- a device's primary IP.

## The board spec

`GET /api/plugins/dut/specs/<device>/` resolves all of the above into one JSON document: the
Setup, the exporter host, the target IP, each connection with its host-side identifiers, the
template variables, the computed place tags, and a `missing` list naming what the Setup needs
but NetBox lacks. The agent renders exporter configs from it. See
[Board spec](agent-and-api.md#board-spec).
