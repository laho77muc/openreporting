"""Tenant-Kontext gegen die Demo GmbH (examples/demo-gmbh)."""

from __future__ import annotations

import json
from pathlib import Path

from mcp_server.adapter.tenant_context import (
    TENANT_CONTEXT_SCHEMA_VERSION,
    build_tenant_context,
)
from mcp_server.config import Settings
from mcp_server.scope_db import Scope

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_root=EXAMPLES, pipeline_output=tmp_path / "out")


def _full_scope() -> Scope:
    return Scope(
        tenant_id="demo-gmbh",
        entities="*",
        tools="*",
        consolidated=True,
        periods="all",
        principal="test:full",
    )


def test_context_v1_shape(tmp_path: Path) -> None:
    ctx = build_tenant_context(_settings(tmp_path), _full_scope())
    assert ctx["context_schema_version"] == TENANT_CONTEXT_SCHEMA_VERSION
    assert ctx["tenant_id"] == "demo-gmbh"
    assert ctx["company_name"] == "Demo GmbH"
    assert ctx["currency"] == "EUR"
    assert {e["id"] for e in ctx["entities"]} == {"DEMO"}


def test_scope_projected_into_context(tmp_path: Path) -> None:
    scope = Scope(
        tenant_id="demo-gmbh",
        entities=["DEMO"],
        tools=["get_tenant_context", "get_bwa"],
        consolidated=False,
        periods="all",
        principal="user:gf@example.com",
    )
    ctx = build_tenant_context(_settings(tmp_path), scope)
    assert ctx["scope"]["entities_allowed"] == ["DEMO"]
    assert ctx["scope"]["consolidated_allowed"] is False
    assert ctx["scope"]["principal"] == "user:gf@example.com"


def test_warning_when_last_run_missing(tmp_path: Path) -> None:
    ctx = build_tenant_context(_settings(tmp_path), _full_scope())
    assert ctx["last_pipeline_run_ts"] is None
    assert any("last_pipeline_run_ts unknown" in w for w in ctx["warnings"])


def test_last_run_read_from_pipeline_output(tmp_path: Path) -> None:
    f = tmp_path / "out" / "last_run" / "demo-gmbh.json"
    f.parent.mkdir(parents=True)
    f.write_text(json.dumps({"tenant_id": "demo-gmbh", "finished_at": "2026-11-23T19:15:08+00:00"}))
    ctx = build_tenant_context(_settings(tmp_path), _full_scope())
    assert ctx["last_pipeline_run_ts"] == "2026-11-23T19:15:08+00:00"
    assert not any("last_pipeline_run_ts unknown" in w for w in ctx["warnings"])
