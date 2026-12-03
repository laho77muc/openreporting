"""tools/mcp_scope.py gegen eine frische scope.db."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from mcp_server.scope_db import connect, lookup_user_scopes

SPEC = importlib.util.spec_from_file_location(
    "mcp_scope", Path(__file__).resolve().parents[2] / "tools" / "mcp_scope.py"
)
mcp_scope = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mcp_scope)


def test_user_roundtrip(tmp_path, monkeypatch, capsys):
    db = tmp_path / "scope.db"
    monkeypatch.setenv("SCOPE_DB_PATH", str(db))
    mcp_scope.main(["user", "anna", "--tenant", "acme", "--entities", "OPA", "--no-consolidated"])
    (s,) = lookup_user_scopes(connect(db), "anna")
    assert s.tenant_id == "acme" and s.entities == ["OPA"] and s.consolidated is False
    mcp_scope.main(["user", "anna", "--tenant", "beta", "--tools", "*,get_personalplanung"])
    assert [x.tenant_id for x in lookup_user_scopes(connect(db), "anna")] == ["acme", "beta"]
    mcp_scope.main(["remove-user", "anna", "--tenant", "beta"])
    assert [x.tenant_id for x in lookup_user_scopes(connect(db), "anna")] == ["acme"]
    mcp_scope.main(["token", "--tenant", "acme", "--label", "nacht"])
    mcp_scope.main(["list"])
    out = capsys.readouterr().out
    assert "anna" in out and "nacht" in out
    mcp_scope.main(["revoke", "nacht"])
    mcp_scope.main(["remove-user", "anna"])
    assert lookup_user_scopes(connect(db), "anna") == []
