"""Durchstich: Demo GmbH bauen, dann die MCP-Tools auf der Pipeline-Ausgabe.

Der Orchestrator schreibt nach ``<repo>/data`` (gitignored); genau das ist
die Ablage, die der MCP-Server als REPORTING_PIPELINE_OUTPUT liest.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from mcp_server.auth import AuthContext
from mcp_server.config import Settings
from mcp_server.scope_db import Scope
from mcp_server.tools.bilanz import get_bilanz
from mcp_server.tools.bwa import get_bwa
from mcp_server.tools.cashflow import get_cashflow
from mcp_server.tools.kostenstellen import list_kostenstellen

REPO = Path(__file__).resolve().parents[2]
TID = "demo-gmbh"


@pytest.fixture(scope="module")
def settings(tmp_path_factory) -> Settings:
    out = tmp_path_factory.mktemp("srv")
    env = {k: v for k, v in os.environ.items() if not k.startswith("REPORTING_")}
    env |= {
        "REPORTING_OUT": str(out),
        "REPORTING_TENANTS_ROOT": str(REPO / "examples"),
        "REPORTING_TENANTS_LAYOUT": "flat",
    }
    res = subprocess.run(
        [sys.executable, "-m", "scripts.build_all_tenants", "--only", TID],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    return Settings(data_root=REPO / "examples", pipeline_output=REPO / "data")


AUTH = AuthContext(
    scope=Scope(
        tenant_id=TID, entities="*", tools="*", consolidated=True, periods="all", principal="t"
    ),
    remote_user=None,
    remote_groups=[],
    auth_method="bearer",
)


def test_pipeline_output_layout(settings):
    assert settings.list_guv_periods(TID, "DEMO")[:1] == [(2025, 1)]
    assert settings.last_run_file(TID) is not None
    assert settings.validation_file(TID, "DEMO") is not None


def test_bwa_bilanz_cashflow(settings):
    bwa = get_bwa(settings, AUTH, entity="DEMO", period="2025")
    assert bwa["data"]["summary"]
    bil = get_bilanz(settings, AUTH, entity="DEMO", period="2025-12")
    assert bil["data"]["watchdog_status"] == "ok"
    cf = get_cashflow(settings, AUTH, entity="DEMO", period="2025")
    assert cf["data"]


def test_kostenstellen_finds_validation(settings):
    res = list_kostenstellen(settings, AUTH, entity="DEMO")
    assert not any("reporting_validation" in w for w in res["_context"].get("warnings", []))


def test_dashboard_payload_written(settings):
    import json

    copy = REPO / "data" / "dashboard" / TID / "DEMO.json"
    p = json.loads(copy.read_text())
    assert p["schema"] == 1 and p["entity"] == "DEMO"
    assert p["data"]["years"] and p["config"]["company_name"] == "Demo GmbH"
