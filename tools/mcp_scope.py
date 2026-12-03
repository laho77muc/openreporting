#!/usr/bin/env python3
"""Zugänge zum MCP-Server pflegen (scope.db).

Wer was sieht, steht in zwei Tabellen: ``user_scope`` für Personen, die sich
per OIDC anmelden (Normalfall; eine Zeile je Person und Mandant, wer mehrere
hat, wählt per ``tenant``), und ``service_tokens`` für Dienste ohne
Browser-Anmeldung (je ein Mandant). Im Container:

    docker exec -it reporting-mcp python tools/mcp_scope.py list
    docker exec -it reporting-mcp python tools/mcp_scope.py user anna.muster --tenant acme
    docker exec -it reporting-mcp python tools/mcp_scope.py user gf.tochter --tenant acme \\
        --entities OPA --no-consolidated
    docker exec -it reporting-mcp python tools/mcp_scope.py user anna.muster --tenant zweitfirma
    docker exec -it reporting-mcp python tools/mcp_scope.py remove-user anna.muster --tenant zweitfirma
    docker exec -it reporting-mcp python tools/mcp_scope.py remove-user anna.muster
    docker exec -it reporting-mcp python tools/mcp_scope.py token --tenant acme --label nachtlauf
    docker exec -it reporting-mcp python tools/mcp_scope.py revoke nachtlauf

``--tools`` weggelassen heißt alle Tools außer den sensiblen (Einzelgehälter);
die müssen namentlich dazu: ``--tools '*,get_personalplanung'``.
Ein Token wird genau einmal im Klartext ausgegeben; gespeichert ist nur sein
SHA-256.
"""

from __future__ import annotations

import argparse
import secrets
import sys
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from mcp_server.config import load_settings  # noqa: E402
from mcp_server.scope_db import connect, delete_user, upsert_token, upsert_user  # noqa: E402


def _csv(value: str | None) -> list[str] | str:
    if not value:
        return "*"
    parts = [p.strip() for p in value.split(",") if p.strip()]
    return "*" if parts == ["*"] else parts


def _scope_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--tenant", required=True, help="tenant_id")
    p.add_argument("--entities", help="Kommaliste, weglassen = alle")
    p.add_argument("--tools", help="Kommaliste, weglassen = alle außer sensiblen")
    p.add_argument("--no-consolidated", action="store_true", help="keine Konzernsicht (GRP)")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="alle Zugänge anzeigen")
    u = sub.add_parser("user", help="Person (OIDC) anlegen oder ändern")
    u.add_argument("username")
    _scope_args(u)
    u.add_argument("--note")
    ru = sub.add_parser("remove-user", help="Person entfernen (ganz oder für einen Mandanten)")
    ru.add_argument("username")
    ru.add_argument("--tenant", help="nur diesen Mandanten entfernen")
    t = sub.add_parser("token", help="Service-Token ausstellen")
    _scope_args(t)
    t.add_argument("--label", required=True)
    t.add_argument("--expires", help="ISO-Zeitpunkt, weglassen = unbefristet")
    r = sub.add_parser("revoke", help="Service-Token per Label löschen")
    r.add_argument("label")
    args = ap.parse_args(argv)

    conn = connect(load_settings().scope_db_path)
    try:
        if args.cmd == "list":
            print("Personen (OIDC):")
            for row in conn.execute(
                "SELECT username, tenant_id, entities, tools, consolidated FROM user_scope "
                "ORDER BY tenant_id, username"
            ):
                print(f"  {row[0]:32s} {row[1]:16s} entities={row[2]} tools={row[3]} grp={row[4]}")
            print("Service-Tokens:")
            for row in conn.execute(
                "SELECT label, tenant_id, entities, tools, consolidated, expires_at "
                "FROM service_tokens ORDER BY tenant_id, label"
            ):
                print(
                    f"  {row[0] or '-':32s} {row[1]:16s} entities={row[2]} tools={row[3]} "
                    f"grp={row[4]} bis={row[5] or 'unbefristet'}"
                )
        elif args.cmd == "user":
            upsert_user(
                conn,
                args.username,
                args.tenant,
                entities=_csv(args.entities),
                tools=_csv(args.tools),
                consolidated=not args.no_consolidated,
                note=args.note,
            )
            print(f"✓ {args.username} → {args.tenant}")
        elif args.cmd == "remove-user":
            n = delete_user(conn, args.username, args.tenant)
            print(f"✓ {n} Eintrag/Einträge entfernt")
        elif args.cmd == "token":
            token = secrets.token_urlsafe(32)
            upsert_token(
                conn,
                token_hash=sha256(token.encode()).hexdigest(),
                tenant_id=args.tenant,
                label=args.label,
                entities=_csv(args.entities),
                tools=_csv(args.tools),
                consolidated=not args.no_consolidated,
                expires_at=args.expires,
                created_at=datetime.now(UTC).isoformat(),
            )
            print(
                f"Token für {args.tenant} / {args.label} — jetzt sichern, er wird nicht wieder angezeigt:"
            )
            print(f"\n    {token}\n")
        elif args.cmd == "revoke":
            n = conn.execute("DELETE FROM service_tokens WHERE label = ?", (args.label,)).rowcount
            print(f"✓ {n} Token gelöscht")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
