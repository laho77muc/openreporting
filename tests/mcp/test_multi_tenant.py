"""Mehrere Mandanten je Person: Umstellung alter DBs, Auswahl per `tenant`."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from mcp_server import main
from mcp_server.audit import AuditLogger
from mcp_server.auth import AuthContext, TenantChoiceError
from mcp_server.config import Settings
from mcp_server.scope_db import connect, lookup_user_scopes, upsert_user

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


def test_old_schema_is_migrated(tmp_path):
    db = tmp_path / "scope.db"
    old = sqlite3.connect(db)
    old.executescript(
        "CREATE TABLE user_scope (username TEXT PRIMARY KEY, tenant_id TEXT NOT NULL,"
        " entities TEXT NOT NULL, tools TEXT NOT NULL, consolidated INTEGER NOT NULL,"
        " periods TEXT NOT NULL, note TEXT);"
        "INSERT INTO user_scope VALUES ('anna','acme','*','*',1,'all','alt');"
    )
    old.commit()
    old.close()
    conn = connect(db)
    assert [s.tenant_id for s in lookup_user_scopes(conn, "anna")] == ["acme"]
    upsert_user(conn, "anna", "beta")  # ging vorher nicht: username war Schlüssel
    assert [s.tenant_id for s in lookup_user_scopes(conn, "anna")] == ["acme", "beta"]
    connect(db)  # zweites Öffnen: nichts mehr zu tun
    note = conn.execute("SELECT note FROM user_scope WHERE tenant_id='acme'").fetchone()[0]
    assert note == "alt"


def _auth(db: Path, username: str) -> AuthContext:
    scopes = lookup_user_scopes(connect(db), username)
    return AuthContext(
        scope=scopes[0],
        remote_user=username,
        remote_groups=[],
        auth_method="oidc",
        scopes=tuple(scopes),
    )


def test_for_tenant(tmp_path):
    db = tmp_path / "scope.db"
    conn = connect(db)
    upsert_user(conn, "anna", "acme")
    upsert_user(conn, "anna", "beta", tools=["*", "get_personalplanung"])
    upsert_user(conn, "bob", "acme")
    anna, bob = _auth(db, "anna"), _auth(db, "bob")
    assert anna.tenants == ["acme", "beta"]
    with pytest.raises(TenantChoiceError) as e:
        anna.for_tenant(None)
    assert e.value.status_code == 400 and "acme, beta" in str(e.value)
    beta = anna.for_tenant("beta")
    assert beta.scope.tenant_id == "beta" and beta.scope.tool_allowed("get_personalplanung")
    assert not anna.for_tenant("acme").scope.tool_allowed("get_personalplanung")
    with pytest.raises(TenantChoiceError) as e:
        bob.for_tenant("beta")
    assert e.value.status_code == 403
    assert bob.for_tenant(None).scope.tenant_id == "acme"  # ein Mandant: wie bisher


@pytest.fixture
def server(tmp_path):
    db = tmp_path / "scope.db"
    conn = connect(db)
    upsert_user(conn, "anna", "demo-gmbh")
    upsert_user(conn, "anna", "zweite")
    upsert_user(conn, "bob", "demo-gmbh")
    settings = Settings(data_root=EXAMPLES, pipeline_output=tmp_path / "out", scope_db_path=db)
    return main.build_mcp_server(settings, AuditLogger(log_dir=tmp_path / "audit")), db


async def _call(srv, auth, name, args):
    token = main._auth_ctx.set(auth)
    try:
        res = await srv.call_tool(name, args)
    finally:
        main._auth_ctx.reset(token)
    content = res[0] if isinstance(res, tuple) else res
    return json.loads(content[0].text)


async def test_overview_and_choice(server):
    srv, db = server
    anna = _auth(db, "anna")
    over = await _call(srv, anna, "get_tenant_context", {})
    assert [t["tenant_id"] for t in over["data"]["tenants_available"]] == ["demo-gmbh", "zweite"]
    assert over["data"]["tenants_available"][0]["company_name"] == "Demo GmbH"
    ctx = await _call(srv, anna, "get_tenant_context", {"tenant": "demo-gmbh"})
    assert ctx["data"]["tenant_id"] == "demo-gmbh"
    with pytest.raises(ToolError, match="Mehrere Mandanten"):
        await _call(srv, anna, "list_kostenstellen", {"entity": "DEMO"})


async def test_foreign_tenant_refused(server):
    srv, db = server
    bob = _auth(db, "bob")
    ctx = await _call(srv, bob, "get_tenant_context", {})
    assert ctx["data"]["tenant_id"] == "demo-gmbh"
    with pytest.raises(ToolError, match="nicht freigegeben"):
        await _call(srv, bob, "get_tenant_context", {"tenant": "zweite"})
