# netbox-dut

A NetBox (4.7+) plugin that adds a **Connections** tab to DUT devices: one diagram of everything
cabled to the board: host PC, power outlet, UART, JTAG, SD mux and Ethernet (traced through patch
panels), plus the ports with nothing plugged in.

**Documentation:** [docs/](docs/README.md), including a [tutorial with screenshots for adding a board and its support PC](docs/tutorial-add-a-board.md).
Published at <https://tfcollins.github.io/netbox-dut/>.

It reads the data model `adi-lg netbox add-hardware` writes (labgrid-plugins
`adi_lg_plugins/tools/netbox/client.py`). Phase 1 (0.2.0) also makes NetBox the source of truth for
labgrid boards: it adds models and migrations, and checks what NetBox says against what is really there.
0.3.0 adds the Add board wizard (DUT lab → Add board), which needs labgrid-plugins with
`adi-lg agent render` (PR #218) and the power-types `scope` export (PR #219) on the support PCs.

```python
# configuration/plugins.py
PLUGINS = ["netbox_dut"]
PLUGINS_CONFIG = {"netbox_dut": {"roles": ["labgrid-target", "dut"]}}  # roles that get the tab (default)
```

`?format=svg` on the tab downloads the diagram. Set `coordinator_url` to the labgrid coordinator web UI to get a place link on the tab.

## Phase 1: observe

Models: `Setup` (what a kind of board needs wired), `Board`, `CheckResult`, `HostScan` and `ProposedChange`.
Migration `0002_seed` seeds the 7 stock Setups and ensures the labgrid custom fields exist
(`labgrid_power`, `labgrid_serial_path`, `labgrid_sdmux`, ...), the same ones `adi-lg netbox add-hardware` uses.

A **DUT lab** menu holds the pages: Boards, Setups, Proposals and Hosts. Each Board gets check badges on
its Connections tab. Proposals are changes the agent suggests; Apply writes one to NetBox, Dismiss drops it.

The agent is `adi-lg agent once` in labgrid-plugins. It is report-only in phase 1: it posts what it sees and
never writes to NetBox itself.

Applying needs `netbox_dut.change_proposedchange`, and that is all it checks: a user with it can change
Device custom fields, console server port custom fields and a device's primary IP through Apply, even
without change permission on those objects. Object-level permissions are not consulted in phase 1, so
grant it only to people who may edit devices.

### API

- `GET /api/plugins/dut/specs/<device_name>/`: the spec for a board and what is `missing`; `board_record` holds the Board's own values (null without a Board). Pinned by `tests/contract/board_spec_v1.json`. Needs `dcim.view_device`; a read-only token works.
- `POST /api/plugins/dut/agent/report/`: the agent's host scan. Needs a write-enabled token whose user has the custom action `report` on `netbox_dut | host scan` (permission `netbox_dut.report_hostscan`), plus view on dcim devices, console server ports, power ports, interfaces and IP addresses, and view on the plugin models.

### Upgrading

This release adds migrations; the NetBox container entrypoint applies them on start. Rolling back to an older
image does not undo the schema: run `manage.py migrate netbox_dut zero` first.

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[test]' && .venv/bin/pytest   # graph + render, no NetBox
curl -sSL https://github.com/netbox-community/netbox-docker/archive/refs/tags/5.1.1.tar.gz \
  | tar xz -C dev && mv dev/netbox-docker-5.1.1 dev/netbox-docker                     # once
dev/compose.sh up -d                                    # local NetBox 4.7.2 on :8091 (admin/admin), plugin mounted live
python dev/seed.py   # in an env with labgrid-plugins installed: DUTs made by its own NetBox helpers
```

The Django tests need NetBox, so they run only in the dev container (the dev override mounts the plugin read-write and `tests/` read-only):

```bash
dev/compose.sh exec -T netbox /opt/netbox/venv/bin/python /opt/netbox/netbox/manage.py test netbox_dut.tests --keepdb
```

CI runs only the pure pytest suite (no docker on the runner).
