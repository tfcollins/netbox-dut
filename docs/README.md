# netbox-dut documentation

netbox-dut is a NetBox plugin for a labgrid hardware lab. It makes NetBox the record of how each
board under test (DUT) is set up: its support PC, power, serial console, JTAG, SD mux and network.
It then checks that the lab still matches.

- **See a board's wiring at a glance.** A **Connections** tab on every DUT draws everything cabled
  to it. Ports with nothing plugged in are listed too, and cables are traced through patch panels.
- **Describe typical setups once.** **Setups** say how a kind of board boots and what it must
  have wired. NetBox can then say a board is missing, for example, its SD mux cable.
- **Know when NetBox and the lab disagree.** A report-only agent on each support PC compares
  NetBox with the real hardware, exporter configs and coordinator places every five minutes.
  Results show as check badges.
- **Add a board step by step.** **DUT lab → Add board** asks for the board, its support PC, its
  Setup and its wiring, checks each answer against NetBox and the PC's last scan, and creates it
  all in one go. A Finish page then lists what is left to do on the PC.
- **Fix NetBox from what the lab knows.** When the agent finds something NetBox lacks, it proposes
  the edit. A person applies it with one click, and the change log names them.

| Page | For |
|---|---|
| [Tutorial: add a board](tutorial-add-a-board.md) | Adding a new DUT with the **Add board** wizard, then finishing on its support PC, with screenshots. Start here. |
| [How a lab is described in NetBox](data-model.md) | Devices, roles, port naming, custom fields, Setups, Boards, checks and proposals. |
| [The agent and the API](agent-and-api.md) | What the agent does, installing it, its token and permissions, the spec and report APIs. |
| [Installing, configuring and developing](operations.md) | Plugin install and settings, permissions, upgrade and rollback, dev stack, tests. |

## How the pieces fit

```mermaid
flowchart TB
  subgraph NetBox
    NB["devices, ports, cables, IPs<br/>+ Setups, Boards"]
    CK["check results, host scans,<br/>proposals"]
  end
  subgraph PC["support PC (one per group of boards)"]
    EX["labgrid-exporter"]
    AG["adi-lg agent<br/>(every 5 min)"]
  end
  CO["labgrid coordinator"]
  DUT["boards"]
  DUT -- "USB serial, JTAG, SD mux" --> PC
  EX -- "resources" --> CO
  NB -- "board spec" --> AG
  CO -- "places, resources" --> AG
  AG -- "report" --> CK
  CK -- "Apply (a person)" --> NB
```

## Status

This is phase 1, **observe**:

- NetBox records intent, the agent checks it, and people apply proposals.
- Boards are added with the Add board wizard (or by hand).
- Exporter configs and coordinator places are still put in place by a person; the agent prints
  both (`adi-lg agent render`).
- Later phases:
    - the agent writes configs and restarts exporters when a board is free;
    - a check that proves the wiring by switching power and booting.
