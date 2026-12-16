# The agent and the API

NetBox holds what each board *should* be. A report-only agent on each support PC compares that
with what is really there and posts the result. This page covers that loop from the NetBox side.
The agent's own guide is in labgrid-plugins: `docs/source/user-guide/netbox-agent.rst`.

```mermaid
flowchart LR
  NB["NetBox + netbox-dut<br/>devices, cables, Boards, Setups"]
  AG["adi-lg agent once<br/>(on each support PC, every 5 min)"]
  CO["labgrid coordinator<br/>places, resources, catalog"]
  HW["support PC<br/>USB serial, JTAG, SD mux,<br/>exporter configs"]
  NB -- "board specs" --> AG
  HW -- "read-only scan" --> AG
  CO -- "GET places / resources" --> AG
  AG -- "report: checks, host scan, proposals" --> NB
```

The agent never changes the support PC, the coordinator or NetBox. Every change to NetBox goes
through a proposal that a person applies.

## What the agent does each run

1. Scans the support PC (read-only; it never opens a serial port): serial adapters by
    `/dev/serial/by-id`, JTAG cables, SD muxes, Vivado installs, and the exporter configs that
    the `labgrid-exporter` systemd units run.
2. Works out its boards: every coordinator place whose resources come from this PC's exporters,
    plus every Board whose **exporter host** is this PC's NetBox device.
3. For each board, fetches the spec from NetBox, renders the exporter config labgrid-plugins'
    templates would produce, and runs check levels 1 and 2 (see
    [Check result](data-model.md#check-result)).
4. Turns differences into proposals (a serial path NetBox lacks, a board's IP, a hand-made board
    to adopt, ...).
5. Posts one report. NetBox stores the latest check result per board and level, the host scan,
    and the proposals.

Values under keys that look secret (`password`, `token`, `secret`, `credential`, `api_key`) are
replaced with `<redacted>` by the agent, and again by NetBox. Keep credentials in
`{{ env["..."] }}` references in exporter configs, not in literal values.

## Installing the agent on a support PC

Follow labgrid-plugins' `netbox-agent.rst` ("Install"). In short:

1. Install labgrid-plugins in a virtualenv on the PC, e.g. `~/labgrid/agent-venv` with the source
    in `~/labgrid/agent-src`.
2. Create `/etc/labgrid/agent.env` (root, mode 600) from `exporter_configs/agent/agent.env.example`:

    ```sh
    NETBOX_URL=https://netbox.example.org
    NETBOX_TOKEN=<agent token for this host>
    LG_COORDINATOR=coordinator.example.org:20408
    LG_EXPORTER_CONFIGS=/home/<user>/labgrid/agent-src/exporter_configs
    # Only when the NetBox device name differs from the short hostname:
    AGENT_HOST_DEVICE=lab-pc-4
    ```

3. Install `adi-lg-agent.service` and `adi-lg-agent.timer`, then
    `systemctl enable --now adi-lg-agent.timer`. The timer runs the agent 2 minutes after boot
    and every 5 minutes after that.

`adi-lg agent once --dry-run` prints the report instead of posting it.

### The agent's NetBox user and token

Give each support PC its own token, all under one NetBox user (e.g. `lab-agent`). The
token must be **write-enabled**. The user needs:

| Permission | Objects |
|---|---|
| custom action `report` | netbox_dut, host scan (permission `netbox_dut.report_hostscan`) |
| view | dcim devices, console server ports, power ports, interfaces |
| view | ipam IP addresses |
| view | netbox_dut setups, boards, proposed changes, host scans |

It needs no add, change or delete permission. Reports are ingested by the plugin, which writes
only its own models.

## Exporter config and place for a board

Phase 1 does not write exporter configs or create coordinator places; a person does, once per
board. The agent prints both from what NetBox says, so nothing is typed by hand. Run it on the
support PC as the agent's user, with the agent's environment loaded (it needs `NETBOX_URL`,
`NETBOX_TOKEN` and `LG_COORDINATOR`):

```sh
set -a; . /etc/labgrid/agent.env; set +a
adi-lg agent render zcu102-ad9081-b
```

It prints the exporter config YAML for the board. Credentials stay environment references
(`{{ env["VAR"] }}`), and a last comment line names the variables the exporter needs, for
example `# needs env: HOMEASSISTANT_URL, HOMEASSISTANT_TOKEN`.

```sh
adi-lg agent render zcu102-ad9081-b --place-commands
```

prints only the `labgrid-client` commands that create the board's place: `create`, one
`add-match '<exporter>/<group>/*'` per resource group, and `set-tags` with the tags the spec
computes plus the power driver's. Pipe it to `sh` or run the lines one by one; `labgrid-client`
reads `LG_COORDINATOR` from the same environment. The exporter name defaults to the PC's
hostname, which is also `labgrid-exporter`'s default name. If the exporter unit runs with
`-n <name>`, pass `--exporter <name>`.

Both exit 1 with a one-line reason when NetBox is unreachable or does not know the board. The
[tutorial](tutorial-add-a-board.md#finish-on-the-support-pc) shows where the output goes.

## Who can apply proposals

Applying needs `netbox_dut.change_proposedchange`, and that is all it checks. A user with it
can change device custom fields, console server port custom fields and a device's primary IP
through Apply, even without change permission on those objects. Object-level permissions are not
consulted in phase 1, so grant it only to people who may edit devices.

## API

All endpoints are under `/api/plugins/dut/`.

### Board spec

`GET /api/plugins/dut/specs/<device name>/` returns the resolved facts for one board. It needs
`dcim.view_device`; a read-only token works.

```sh
curl -s -H "Authorization: Bearer $TOKEN" https://netbox.example.org/api/plugins/dut/specs/zcu102-ad9081-b/
```

`$TOKEN` is a NetBox v2 token, `nbt_<key>.<token>`. A legacy v1 token uses `Authorization: Token <token>` instead.

| Key | Meaning |
|---|---|
| `spec_version` | Shape version (1). The shape is pinned by `tests/contract/board_spec_v1.json`, which labgrid-plugins copies. |
| `board`, `device_id`, `state` | The device and its Board's state (`null` without a Board). |
| `managed` | Whether the board is managed: the agent deploys its exporter config. Additive; the spec stays version 1, and agents read it with `.get("managed", False)`. |
| `setup` | The Setup: `slug`, `template`, `boot_strategy`, `required`, `defaults`. |
| `exporter_host` | The Board's exporter host device name. |
| `carrier`, `chip`, `target_ip` | From the `carrier` and `daughter_board` custom fields and the primary IP. |
| `connections` | `power` (list), `uart`, `jtag`, `sd` (one each or `null`), `ethernet` (list), each with the far device and port and its labgrid settings (`serial_path`, `settings`, `serial`). |
| `template_vars`, `boot_files` | From the Board. |
| `tags` | The place tags NetBox computes: the Board's extra tags plus `boot-strategy`, `carrier`, `daughter-board`, `runner` and `board-location` (the device's NetBox location, or its site when it has none). |
| `missing` | What the Setup needs but NetBox lacks, e.g. `board`, `setup`, `exporter_host`, `target_ip`, `uart`, `jtag`, `uart.serial_path`, `power.settings`. Empty when the board is complete. |
| `board_record` | The Board's own values, every key present (`null` without a Board). |
| `hash` | `sha256:` of the rest of the document. |

The agent adds `power-driver` (and `power-output-driver` where the power type has one) to the
spec's `tags`. These come from the power type in `labgrid_power`, e.g.
`HomeAssistantPowerDriver`. It then compares the place's tags against the full set.

### Agent report

`POST /api/plugins/dut/agent/report/` takes one report per run: `report_version`, `host`,
`agent_version`, `hardware`, `configs`, `checks` and `proposals`, and from report version 2 an
optional `host_device` (the support PC's NetBox device name, `AGENT_HOST_DEVICE`, which the agent
picks its boards by; without it NetBox uses `host`) and an optional `applies` list, one entry per
managed board the agent worked on, and per board being stopped:

```json
{"board": "zcu102-ad9081-b", "status": "in_sync", "message": "", "applied_hash": "sha256:...", "at": "2026-12-14T10:05:00Z"}
```

`status` is `not_managed`, `in_sync`, `pending` or `failed`; `message` is one line of at most 200
characters, and never holds values (only resource and key names). NetBox stores the entry on the
Board (see [Board](data-model.md#board)) when the report's device (`host_device`, else `host`) is
the board's exporter host. A managed board takes `in_sync`, `pending` and `failed`; a board whose
Stop managing is under way takes `pending`, `failed` and `not_managed` (which also clears its
applied hash). Other entries are skipped: they come from a run that read the spec before Manage or
Stop managing was pressed, and the next run corrects them (a late `not_managed` still clears the
applied hash, since the agent no longer holds the board). `host_device` also links the host's
scan to its device on the Hosts page. NetBox accepts report versions 1 and 2, so old and new
agents can run side by side. The shapes are pinned by `tests/contract/agent_report_v1.json` and
`agent_report_v2.json`. It needs the agent permissions above.

### Models

The plugin's models have the usual NetBox REST endpoints with filtering:

- `/api/plugins/dut/setups/`
- `/api/plugins/dut/boards/`, e.g. `?exporter_host=<device name>` (what the agent uses)
- `/api/plugins/dut/proposals/`
