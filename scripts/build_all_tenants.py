#!/usr/bin/env python3
"""
build_all_tenants.py
--------------------
Orchestrator: iteriert über alle Mandanten unter dem konfigurierten
Tenants-Root (Container `/data/<tid>/`, Lokal `Tenants/<tid>/config/`)
und baut pro Entity das Dashboard.

Führt *pro Tenant × Entity* einen Subprozess aus (sauberer Zustand, kein
Cache-Leaking zwischen Mandanten im TenantConfig-Loader).

Output-Layout (passt ins bestehende zentrale Caddy-Setup auf
`<tenant>.<domain>/reporting/…`):

    <OUT>/<srv_name>/reporting/
        tenant.json                         # Spiegel der Admin-Konfiguration
        admin/                              # Admin-UI (statisch)
        index.html                          # Tenant-Root (Redirect/Entity-Liste)
        <entity>/index.html                 # Dashboard pro Entity
        <entity>/reporting_validation.json

`srv_name` kommt aus `tenant.json::deploy.srv_name` (default: `tenant_id`).
Beispiel: tenant_id `demo-gmbh` → srv_name `demo` → mount-Pfad
`/srv/core/reporting/` auf dem Host.

Verwendung:
    python scripts/build_all_tenants.py                # alle Mandanten
    python scripts/build_all_tenants.py --only demo-gmbh  # nur einer
    python scripts/build_all_tenants.py --dry-run      # listet auf, baut nicht
    python scripts/build_all_tenants.py --variant next # Vorschau-Build

``--variant <name>`` baut nach ``<srv>/reporting/<entity>/_<name>/`` statt nach
``<srv>/reporting/<entity>/`` und lädt die Feature-Flags aus
``tenant.variants.<name>``. Damit lässt sich ein Umbau unter der bestehenden
Caddy-Route (und damit demselben Authelia-Schutz) live reviewen, ohne das
Prod-Dashboard anzufassen. Mandanten ohne den Block werden übersprungen.

Wird im Worker-Container via systemd-Timer periodisch getriggert.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(BASE_DIR))

from pipeline._paths import (  # noqa: E402
    discover_tenant_ids,
    output_root,
    tenant_config_file,
    tenants_root,
)

STORAGE = tenants_root()
# Output-Root. Im Container setzt deploy/Dockerfile REPORTING_OUT=/srv,
# auf dem Host-Produktions-Server ist das ein Bind-Mount auf /srv.
OUT_ROOT = Path(os.environ.get("REPORTING_OUT", str(BASE_DIR / "_out")))


def _tenant_out(srv_name: str) -> Path:
    """`<srv_name>/reporting/` — das Verzeichnis, das Caddy als /reporting/ bedient."""
    return OUT_ROOT / srv_name / "reporting"


def _entity_out(srv_name: str, entity: str, variant: str = "") -> Path:
    """Zielverzeichnis eines Entity-Dashboards.

    Prod:     ``<srv>/reporting/<entity>/``
    Variante: ``<srv>/reporting/<entity>/_<variant>/``

    Die Vorschau liegt damit direkt unter dem Dashboard, das sie ersetzen soll
    — innerhalb derselben statischen Route, also ohne Caddy-Änderung und unter
    demselben Authelia-Schutz. Der Prod-Build schreibt nur ``index.html`` und
    ``reporting_validation.json`` und lässt das ``_<variant>``-Unterverzeichnis
    stehen.
    """
    d = _tenant_out(srv_name) / entity
    return d / f"_{variant}" if variant else d


def _write_tenant_landing(srv_name: str, tenant_id: str, entities: list[str]) -> None:
    """Root-Seite pro Tenant: Redirect auf Default-View.

    Default = erste Entity mit existierendem ``index.html``. Bevorzugt
    virtuelle Entities (GRP) vor realen — siehe Aufrufer. Wenn der Build
    für eine Entity fehlschlug, würde ein blinder Redirect ins 404 laufen;
    daher Existenz-Check.

    Liegt unter /reporting/index.html — der zentrale Caddy serviert
    `/reporting/` für alle `<tenant>.<domain>`, d.h. Links sind relativ
    zum /reporting/-Root (`./<entity>/`).
    """
    if not entities:
        return
    tdir = _tenant_out(srv_name)
    tdir.mkdir(parents=True, exist_ok=True)
    default = next((e for e in entities if (tdir / e / "index.html").is_file()), None)
    if default is None:
        print(f"    ⚠  {tenant_id}: kein Entity-Dashboard vorhanden — Landing-Page übersprungen")
        return
    # Ziel ABSOLUT, nicht relativ: Caddy liefert diese Seite auch als
    # try_files-Fallback fuer nicht existierende Pfade unter /reporting/ aus.
    # Mit einem relativen "./<entity>/" haengt der Browser dann bei jedem
    # Fallback ein weiteres Segment an — /reporting/MFG/MFG/MFG/… bis zum
    # Abbruch. Absolut bricht die Schleife nach einem Hop.
    target = f"/reporting/{default}/"
    html = (
        f'<!doctype html><meta charset="utf-8">'
        f'<meta http-equiv="refresh" content="0; url={target}">'
        f"<title>{tenant_id}</title>"
        f'<link rel="canonical" href="{target}">'
    )
    (tdir / "index.html").write_text(html, encoding="utf-8")


def _bootstrap_admin(srv_name: str) -> None:
    """Spiegelt die Reporting-Admin-UI nach ``<srv>/reporting/admin/``.

    Quelle (Resolution-Order):
      1. ENV ``REPORTING_ADMIN_SRC`` — expliziter Pfad
      2. ``BASE_DIR/dashboard/admin/`` (Single-Source-of-Truth, sowohl im
         Container via Dockerfile-COPY als auch lokal als Repo-Datei).
    """
    explicit = os.environ.get("REPORTING_ADMIN_SRC", "").strip()
    src = Path(explicit) if explicit else BASE_DIR / "dashboard" / "admin"
    if not src.is_dir():
        return
    dst = _tenant_out(srv_name) / "admin"
    if dst.exists():
        shutil.rmtree(dst)
    if src.is_file():
        dst.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst / src.name)
    else:
        shutil.copytree(src, dst)


def _copy_tenant_json(tenant_json_path: Path, srv_name: str) -> None:
    """Admin-UI lädt `../tenant.json` — d.h. /reporting/tenant.json.
    Wir spiegeln das Quelle→Web-Root bei jedem Worker-Run."""
    dst = _tenant_out(srv_name) / "tenant.json"
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(tenant_json_path, dst)


def _discover_tenants() -> list[dict]:
    """Alle `<Tenants>/<tid>/.../tenant.json` einsammeln."""
    tenants = []
    for tid in discover_tenant_ids():
        tfile = tenant_config_file(tid, "tenant.json")
        try:
            raw = json.loads(tfile.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            print(f"  ⚠  {tfile}: JSON-Fehler — {exc}")
            continue
        tid = raw.get("tenant_id", tid)
        srv_name = (raw.get("deploy") or {}).get("srv_name") or tid
        entities = [e.get("id") for e in (raw.get("entities") or []) if e.get("id")]
        features = raw.get("features") or {}
        variants = sorted(raw.get("variants") or {})
        virtual: list[str] = []
        if features.get("consolidation") and len(entities) > 1:
            virtual.append("GRP")
        tenants.append(
            {
                "tenant_id": tid,
                "srv_name": srv_name,
                "entities": entities,
                "virtual_entities": virtual,
                "variants": variants,
                "path": tfile,
            }
        )
    return tenants


def _has_staff_json(tenant_id: str) -> bool:
    """Gibt es einen staff.json-Snapshot für diesen Mandanten?"""
    return tenant_config_file(tenant_id, "staff.json").exists()


def _sync_pexcom(tenant_id: str, dry_run: bool) -> None:
    """Pre-Stage: Pexcom-current.json einmal pro Tenant in den staff.json-
    Snapshot ziehen — VOR dem Entity-Loop, damit alle Entities mit derselben
    Version arbeiten und der Pull nicht pro Entity wiederholt wird.

    Die Entity-Loops rufen ``pipeline.run --skip-staff-live``, daher findet
    der Live-Pull **nur** hier statt. Bei ungültigem Schema oder unerreich-
    barer Quelle bleibt der bestehende Snapshot stehen — Pipeline läuft so
    auch bei Pexcom-Fehlern weiter.
    """
    if dry_run:
        print(f"  → {tenant_id}: pexcom-sync (skipped: dry-run)")
        return

    # Lazy imports — _sync_pexcom ist nur ein Pre-Hook, das Modul muss sich
    # nicht beim Import von build_all_tenants laden lassen.
    from pipeline.staff_fetch import sync_staff_snapshot
    from pipeline.tenant_config import load_tenant

    snapshot = tenant_config_file(tenant_id, "staff.json")
    try:
        tenant = load_tenant(tenant_id=tenant_id)
    except Exception as exc:
        print(
            f"  ⚠  {tenant_id}: tenant.json-Load fehlgeschlagen ({exc}) — pexcom-sync übersprungen"
        )
        return
    cc_ids = {c["id"] for c in (tenant.cost_centers or []) if isinstance(c, dict) and c.get("id")}

    print(f"  → {tenant_id}: pexcom-sync")
    try:
        sync_staff_snapshot(
            snapshot,
            tenant_id=tenant_id,
            cost_center_ids=cc_ids or None,
        )
    except Exception as exc:
        # Niemals den ganzen Build killen, nur weil Pexcom-Validation fehlschlägt.
        # Snapshot-Fallback wird intern gemacht; hier fängt der äußere try den
        # Fall „weder Live noch Snapshot vorhanden" ab.
        print(f"    ⚠  pexcom-sync für {tenant_id}: {exc}")


def _run_entity_pipeline(tenant_id: str, entity: str, dry_run: bool) -> bool:
    """Erste Stufe: per-Entity ``pipeline.run`` (SuSa → data/guv/<ENTITY>/*.json)."""
    run_cmd = [
        sys.executable,
        "-m",
        "pipeline.run",
        "--tenant",
        tenant_id,
        "--entity",
        entity,
        "--skip-staff-live",
        "--no-susa-commit",
    ]
    if not _has_staff_json(tenant_id):
        run_cmd.append("--skip-personnel")
    print(f"  → {tenant_id}/{entity}: pipeline.run")
    if dry_run:
        return True
    res = subprocess.run(run_cmd, cwd=str(BASE_DIR))
    if res.returncode != 0:
        print("    ❌ pipeline.run fehlgeschlagen")
        return False
    return True


def _finalize_multi_entity(tenant_id: str, dry_run: bool) -> bool:
    """Zweite Stufe: ILV + Consolidation (schreibt GRP + ggf. meta.ilv_computed)."""
    cmd = [
        sys.executable,
        "-m",
        "pipeline.multi_entity_runner",
        "--tenant",
        tenant_id,
    ]
    print(f"  → {tenant_id}: multi_entity_runner (ILV + Consolidation)")
    if dry_run:
        return True
    res = subprocess.run(cmd, cwd=str(BASE_DIR))
    return res.returncode == 0


def _build_dashboard(
    tenant_id: str, srv_name: str, entity: str, dry_run: bool, variant: str = ""
) -> bool:
    """Dritte Stufe: per-Entity HTML-Dashboard."""
    out_dir = _entity_out(srv_name, entity, variant)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "index.html"
    build_cmd = [
        sys.executable,
        "-m",
        "pipeline.build_dashboard",
        "--tenant",
        tenant_id,
        "--entity",
        entity,
        "--out",
        str(out_file),
    ]
    if variant:
        build_cmd += ["--variant", variant]
    label = f"{tenant_id} ({srv_name})/{entity}" + (f" [{variant}]" if variant else "")
    print(f"  → {label}: build_dashboard")
    if dry_run:
        return True
    res = subprocess.run(build_cmd, cwd=str(BASE_DIR))
    return res.returncode == 0


def main():
    ap = argparse.ArgumentParser(description="Baut alle Tenants in einem Rutsch.")
    ap.add_argument("--only", help="Nur diesen Tenant bauen")
    ap.add_argument("--dry-run", action="store_true", help="Nur anzeigen, nicht bauen")
    ap.add_argument(
        "--variant",
        default="",
        help=(
            "Vorschau-Build nach <srv>/reporting/_<variant>/ mit den Feature-Flags aus "
            "tenant.variants.<variant>. Mandanten ohne diesen Block werden übersprungen. "
            "Ohne die Option wird wie bisher nach Prod gebaut."
        ),
    )
    args = ap.parse_args()
    variant = args.variant.strip()

    tenants = _discover_tenants()
    if args.only:
        tenants = [t for t in tenants if t["tenant_id"] == args.only]
        if not tenants:
            print(f"❌ Tenant {args.only!r} nicht gefunden")
            sys.exit(1)

    if variant:
        # Ein Variant-Build betrifft nur Mandanten, die die Variante deklariert
        # haben. Alles andere zu bauen wäre entweder ein Fehler (load_tenant
        # wirft) oder — schlimmer — ein Prod-identisches Dashboard im
        # Vorschau-Verzeichnis, das niemand als solches erkennt.
        skipped = [t["tenant_id"] for t in tenants if variant not in t["variants"]]
        tenants = [t for t in tenants if variant in t["variants"]]
        if skipped:
            print(f"  ⏭  Variante {variant!r} nicht deklariert bei: {', '.join(skipped)}")
        if not tenants:
            print(f"❌ Kein Mandant deklariert die Variante {variant!r} in tenant.variants")
            sys.exit(1)

    if not tenants:
        print(f"❌ Keine Tenants in {STORAGE}")
        sys.exit(1)

    print(f"Output-Root: {OUT_ROOT}" + (f"  ·  Variante: {variant}" if variant else ""))
    print(f"Baue {len(tenants)} Tenant(s):\n")
    # Wir zählen JEDEN Subprozess-Aufruf (pipeline.run + multi_entity_runner +
    # build_dashboard), nicht nur Dashboard-Builds. Sonst maskieren leise
    # Pipeline-Failures sich als „grüner Build", obwohl das Dashboard mit
    # leeren Daten geschrieben (oder gar nicht geschrieben) wurde.
    total, ok = 0, 0
    for t in tenants:
        t_total0, t_ok0 = total, ok
        if not args.dry_run and not variant:
            # Admin-UI + tenant.json-Spiegel gehören zum Prod-Web-Root. Ein
            # Variant-Build lässt sie unangetastet — sonst schriebe eine
            # Vorschau in die Konfigurationsoberfläche der Produktion.
            _bootstrap_admin(t["srv_name"])
            _copy_tenant_json(t["path"], t["srv_name"])
        ents = t["entities"] or [""]
        virtual = t.get("virtual_entities") or []

        # Pre-Stage: Pexcom-current.json einmal pro Tenant in staff.json
        # spiegeln. Schema-validiert; bei Fehler bleibt Snapshot stehen.
        _sync_pexcom(t["tenant_id"], args.dry_run)

        # Stufe 1: pro Entity pipeline.run ausführen — Ergebnis pro Entity
        # tracken (Set der erfolgreichen). Eine fehlgeschlagene Entity (z.B.
        # fehlende SuSa einer Tochter) darf nicht die Dashboards der gesunden
        # Entities blockieren.
        ok_entities: list[str] = []
        for ent in ents:
            total += 1
            if _run_entity_pipeline(t["tenant_id"], ent, args.dry_run):
                ok += 1
                ok_entities.append(ent)
        all_ok = len(ok_entities) == len(ents)

        # Stufe 2: Multi-Entity-Hooks (ILV + Consolidation) — nur wenn
        # ALLE Entity-Läufe durchliefen (sonst wäre die GRP-Konsolidierung
        # unvollständig). Bei Teil-Erfolg überspringen, Einzel-Dashboards
        # in Stufe 3 laufen trotzdem.
        grp_ok = False
        if all_ok and len(ents) > 1:
            total += 1
            if _finalize_multi_entity(t["tenant_id"], args.dry_run):
                ok += 1
                grp_ok = True
            else:
                print("    ⚠  multi_entity_runner fehlgeschlagen — GRP-Dashboard übersprungen")
        elif not all_ok and len(ents) > 1:
            missing = [e for e in ents if e not in ok_entities]
            print(
                f"    ⚠  multi_entity_runner übersprungen — {len(missing)} Entity-Pipeline(s) fehlgeschlagen: {', '.join(missing)}"
            )

        # Stufe 3: Dashboards bauen — nur für Entities mit erfolgreicher
        # pipeline.run, plus GRP wenn Stufe 2 sauber lief.
        dashboard_targets = list(ok_entities) + (list(virtual) if grp_ok else [])
        skipped = [e for e in (list(ents) + list(virtual)) if e not in dashboard_targets]
        for ent in dashboard_targets:
            total += 1
            if _build_dashboard(t["tenant_id"], t["srv_name"], ent, args.dry_run, variant):
                ok += 1
                if not args.dry_run and not variant:
                    from pipeline.outputs import copy_validation

                    copy_validation(
                        output_root(),
                        t["tenant_id"],
                        ent,
                        _entity_out(t["srv_name"], ent) / "reporting_validation.json",
                    )
        if skipped:
            total += len(skipped)
            print(
                f"    ⚠  {len(skipped)} Dashboard-Build(s) für {t['tenant_id']} übersprungen: {', '.join(skipped)}"
            )

        if not args.dry_run and t["entities"]:
            # Virtuelle Entity (GRP) als Default, wenn vorhanden — die
            # konsolidierte Gruppen-Sicht ist der sinnvolle Einstieg.
            landing_entities = list(virtual) + list(t["entities"])
            _write_tenant_landing(t["srv_name"], t["tenant_id"], landing_entities)

        # Zeitstempel für Abnehmer (MCP: „wie frisch sind die Daten?“) nur,
        # wenn jeder Schritt dieses Mandanten durchlief.
        if not args.dry_run and not variant and ok - t_ok0 == total - t_total0:
            from pipeline.outputs import write_last_run

            write_last_run(output_root(), t["tenant_id"], dashboard_targets)
    print(f"\nFertig: {ok}/{total} Subprozess-Steps erfolgreich.")
    sys.exit(0 if ok == total else 1)


if __name__ == "__main__":
    main()
