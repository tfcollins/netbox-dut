"""The contract files here must be byte-identical to labgrid-plugins' copies.

labgrid-plugins (the agent side) keeps its own copies under tests/agent/ and checks them against
this repo when NETBOX_DUT_REPO is set. This repo is private, so its CI cannot do that; the check
runs from here instead, against a labgrid-plugins checkout named by LABGRID_PLUGINS_REPO (CI checks
out its main branch).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

CONTRACT = Path(__file__).resolve().parent / "contract"
FILES = ["agent_report_v1.json", "agent_report_v2.json", "board_spec_v1.json", "power_types_v1.json"]


@pytest.mark.skipif(not os.environ.get("LABGRID_PLUGINS_REPO"), reason="LABGRID_PLUGINS_REPO not set")
@pytest.mark.parametrize("name", FILES)
def test_contract_identical_to_labgrid_plugins(name):
    theirs = Path(os.environ["LABGRID_PLUGINS_REPO"]).expanduser() / "tests" / "agent" / name
    assert (CONTRACT / name).read_bytes() == theirs.read_bytes(), (
        f"tests/contract/{name} differs from labgrid-plugins tests/agent/{name}"
    )
