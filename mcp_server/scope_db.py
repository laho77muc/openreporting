"""SQLite-backed scope database.

Two tables:

  user_scope       — Authelia-authenticated users → tenant + entity/period/tool scope
  service_tokens   — Static Bearer tokens (cron, tests, dev) → same scope shape

The DB is the authoritative authorization layer. Authelia tells us *who* the user
is (Remote-User + Remote-Groups); this DB tells us *what they may see*.

Schema is intentionally narrow — no foreign keys, no indexes other than the
primary key. Scope changes are rare enough that we don't need a query layer.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS user_scope (
  username      TEXT NOT NULL,
  tenant_id     TEXT NOT NULL,
  entities      TEXT NOT NULL,            -- JSON array or "*"
  tools         TEXT NOT NULL,            -- JSON array or "*"
  consolidated  INTEGER NOT NULL,         -- 0 | 1
  periods       TEXT NOT NULL,            -- "all" or JSON {"from": "...", "to": "..."}
  note          TEXT,
  PRIMARY KEY (username, tenant_id)       -- eine Zeile je Person und Mandant
);

CREATE TABLE IF NOT EXISTS service_tokens (
  token_hash    TEXT PRIMARY KEY,         -- SHA256 hex of the bearer token
  tenant_id     TEXT NOT NULL,
  label         TEXT,
  entities      TEXT NOT NULL,
  tools         TEXT NOT NULL,
  consolidated  INTEGER NOT NULL,
  periods       TEXT NOT NULL,
  expires_at    TEXT,                     -- ISO timestamp or NULL
  created_at    TEXT NOT NULL
);
"""


# Tools mit Einzelgehältern. "*" schließt sie nicht ein — sie müssen namentlich
# im Scope stehen, z. B. tools = ["*", "get_personalplanung"]. Sonst sähe jeder
# bestehende Vollzugriff-Token mit dem Deploy sofort alle Gehälter seines Mandanten.
SENSITIVE_TOOLS = frozenset({"get_personalplanung"})


@dataclass(frozen=True)
class Scope:
    """Resolved authorization scope for one identity (user or service token).

    `entities` and `tools` use "*" to mean "all"; otherwise they are explicit
    allow-lists. `periods` is "all" or a dict; in v1 only "all" is honoured.
    """

    tenant_id: str
    entities: list[str] | str  # list or "*"
    tools: list[str] | str  # list or "*"
    consolidated: bool
    periods: str | dict
    principal: str  # "user:<username>" or "token:<label>"

    def entity_allowed(self, entity: str) -> bool:
        if self.entities == "*":
            return True
        if entity == "consolidated":
            return self.consolidated
        return entity in self.entities

    def tool_allowed(self, tool_name: str) -> bool:
        tools = [self.tools] if isinstance(self.tools, str) else self.tools
        if tool_name in tools:
            return True
        return "*" in tools and tool_name not in SENSITIVE_TOOLS


def connect(path: Path) -> sqlite3.Connection:
    """Open (and migrate) the scope DB. Idempotent."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA_SQL)
    _migrate_user_scope(conn)
    return conn


def _migrate_user_scope(conn: sqlite3.Connection) -> None:
    """Alte DBs: user_scope hatte nur `username` als Schlüssel (ein Mandant je
    Person). Auf (username, tenant_id) umstellen, Zeilen bleiben erhalten."""
    pk = [
        r[1]
        for r in sorted(conn.execute("PRAGMA table_info(user_scope)"), key=lambda r: r[5])
        if r[5]
    ]
    if pk != ["username"]:
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "CREATE TABLE user_scope_neu ("
            " username TEXT NOT NULL, tenant_id TEXT NOT NULL, entities TEXT NOT NULL,"
            " tools TEXT NOT NULL, consolidated INTEGER NOT NULL, periods TEXT NOT NULL,"
            " note TEXT, PRIMARY KEY (username, tenant_id))"
        )
        conn.execute(
            "INSERT INTO user_scope_neu "
            "SELECT username, tenant_id, entities, tools, consolidated, periods, note FROM user_scope"
        )
        conn.execute("DROP TABLE user_scope")
        conn.execute("ALTER TABLE user_scope_neu RENAME TO user_scope")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def _row_to_scope(row: sqlite3.Row | tuple, principal: str) -> Scope:
    tenant_id, entities_raw, tools_raw, consolidated, periods_raw = row[:5]
    entities = "*" if entities_raw == "*" else json.loads(entities_raw)
    tools = "*" if tools_raw == "*" else json.loads(tools_raw)
    periods: str | dict
    if periods_raw == "all":
        periods = "all"
    else:
        try:
            periods = json.loads(periods_raw)
        except json.JSONDecodeError:
            periods = "all"
    return Scope(
        tenant_id=tenant_id,
        entities=entities,
        tools=tools,
        consolidated=bool(consolidated),
        periods=periods,
        principal=principal,
    )


def lookup_user_scopes(conn: sqlite3.Connection, username: str) -> list[Scope]:
    """Alle Mandanten, die `username` sehen darf, nach Mandanten-ID sortiert."""
    cur = conn.execute(
        "SELECT tenant_id, entities, tools, consolidated, periods FROM user_scope "
        "WHERE username = ? ORDER BY tenant_id",
        (username,),
    )
    return [_row_to_scope(row, principal=f"user:{username}") for row in cur.fetchall()]


def delete_user(conn: sqlite3.Connection, username: str, tenant_id: str | None = None) -> int:
    """Entfernt eine Person ganz oder nur für einen Mandanten."""
    if tenant_id is None:
        return conn.execute("DELETE FROM user_scope WHERE username = ?", (username,)).rowcount
    return conn.execute(
        "DELETE FROM user_scope WHERE username = ? AND tenant_id = ?", (username, tenant_id)
    ).rowcount


def lookup_token(conn: sqlite3.Connection, token_hash: str) -> Scope | None:
    cur = conn.execute(
        "SELECT tenant_id, entities, tools, consolidated, periods, label "
        "FROM service_tokens WHERE token_hash = ?",
        (token_hash,),
    )
    row = cur.fetchone()
    if not row:
        return None
    label = row[5] or "anon"
    return _row_to_scope(row[:5], principal=f"token:{label}")


def upsert_user(
    conn: sqlite3.Connection,
    username: str,
    tenant_id: str,
    *,
    entities: list[str] | str = "*",
    tools: list[str] | str = "*",
    consolidated: bool = True,
    periods: str = "all",
    note: str | None = None,
) -> None:
    """Idempotent upsert for bootstrap scripts."""
    conn.execute(
        "INSERT OR REPLACE INTO user_scope "
        "(username, tenant_id, entities, tools, consolidated, periods, note) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            username,
            tenant_id,
            "*" if entities == "*" else json.dumps(entities),
            "*" if tools == "*" else json.dumps(tools),
            1 if consolidated else 0,
            periods,
            note,
        ),
    )


def upsert_token(
    conn: sqlite3.Connection,
    token_hash: str,
    tenant_id: str,
    *,
    label: str | None = None,
    entities: list[str] | str = "*",
    tools: list[str] | str = "*",
    consolidated: bool = True,
    periods: str = "all",
    expires_at: str | None = None,
    created_at: str,
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO service_tokens "
        "(token_hash, tenant_id, label, entities, tools, consolidated, periods, "
        "expires_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            token_hash,
            tenant_id,
            label,
            "*" if entities == "*" else json.dumps(entities),
            "*" if tools == "*" else json.dumps(tools),
            1 if consolidated else 0,
            periods,
            expires_at,
            created_at,
        ),
    )
