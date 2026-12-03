"""
run.py
------
Haupt-Einstiegspunkt der Controlling Pipeline (tenant-agnostisch).

Tenant + Entity kommen aus `tenant.json` (siehe `pipeline/tenant_config.py`).
Ausgewählt via `TENANT_ID` env var; bei Multi-Entity zusätzlich `TENANT_ENTITY`.

Verwendung:
    # Alle verfügbaren Monate für den Mandanten "demo-gmbh":
    TENANT_ID=demo-gmbh python pipeline/run.py

    # Einzelner Monat (YYYY-MM):
    TENANT_ID=demo-gmbh python pipeline/run.py --month 2025-01

    # Multi-Entity: Entity explizit wählen
    TENANT_ID=<mandant> TENANT_ENTITY=<entity> python pipeline/run.py

    # Nur Vorschau (kein Schreiben):
    python pipeline/run.py --dry-run

    # Ohne Personalkostenverteilung (nur GuV):
    python pipeline/run.py --skip-personnel

    # Lokaler `susa/`-Ordner ist die einzige Quelle (kein Live-Pull):
    python pipeline/run.py --skip-susa-sync

    # Sync läuft, aber kein automatischer Git-Commit der neuen CSVs:
    python pipeline/run.py --no-susa-commit

Output:
    data/guv/<ENTITY>/{YYYY}_{MM}.json
    data/personnel/<ENTITY>.json

Nebenwirkungen:
    Standardmäßig macht die Pipeline einen Auto-Commit aller frisch aus
    dem Reporting-Storage gesyncten SuSa-CSVs (nur diese Dateien, kein Push).
    Damit ist nach jedem Lauf in der Git-Historie nachvollziehbar, welche
    Periode in welcher Form reinkam. Pipeline-Outputs (`data/guv/`) bleiben
    außerhalb des Auto-Commits — der User entscheidet bewusst, wann er
    eine GuV-Snapshot-Version commitet.
"""

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

# Sicherstellen dass Projekt-Root im Python-Pfad liegt
sys.path.insert(0, str(Path(__file__).parent.parent))

# Pfade relativ zur Projekt-Root
BASE_DIR = Path(__file__).parent.parent
# OUTPUT_DIR / PERSONNEL_DIR werden tenant-spezifisch nach TENANT-Init gesetzt
# (siehe unten). Vorher waren sie global, was die GRP-Pseudo-Entity über
# Tenants kollidieren ließ (mehrere multi-entity-Tenants schrieben in den
# selben /data/guv/GRP/-Ordner → letzter Build gewinnt).

from pipeline._paths import output as _output  # noqa: E402
from pipeline._paths import tenant_config_file  # noqa: E402
from pipeline.tenant_config import TenantConfigError, load_tenant  # noqa: E402


def _prescan_tenant_flags(argv: list[str]) -> None:
    """`--tenant=<id>` / `--entity=<id>` → TENANT_ID / TENANT_ENTITY env.

    Muss vor `load_tenant()` laufen (Module-Import-Zeit), damit Orchestrator-
    Aufrufe (Phase 7) je Tenant denselben Worker-Prozess wiederverwenden
    können, ohne Subprocess-Spawn.
    """
    for i, tok in enumerate(argv):
        for flag, env in (("--tenant", "TENANT_ID"), ("--entity", "TENANT_ENTITY")):
            if tok == flag and i + 1 < len(argv):
                os.environ[env] = argv[i + 1]
            elif tok.startswith(flag + "="):
                os.environ[env] = tok.split("=", 1)[1]


_prescan_tenant_flags(sys.argv[1:])

try:
    TENANT = load_tenant()
    ENTITY = TENANT.resolve_entity_id()
except TenantConfigError as _e:
    raise SystemExit(f"❌ tenant.json: {_e}")

# Tenant-isolierte Output-Pfade (Fix Tenant-Collision GRP):
#   data/guv/<tenant_id>/<entity>/<YYYY>_<MM>.json
#   data/personnel/<tenant_id>/<entity>.json
OUTPUT_DIR = _output().guv_tenant_dir(TENANT.tenant_id)
PERSONNEL_DIR = _output().personnel_dir(TENANT.tenant_id)


def _resolve_staff_path(tenant_id: str) -> Path:
    """staff.json des Mandanten (Container ``/data/<tid>/``, lokal
    ``Tenants/<tid>/config/``)."""
    return tenant_config_file(tenant_id, "staff.json")


STAFF_PATH = _resolve_staff_path(TENANT.tenant_id)


def _auto_commit_susa(base_dir: Path, susa_dir: Path, downloaded_names: list) -> bool:
    """
    Committet ausschließlich die in dieser Sync-Runde geschriebenen `susa/`-CSVs.

    Scope bewusst eng gehalten:
      • Nur die Dateinamen aus `downloaded_names` landen im `git add`, damit
        lokal zu Testzwecken manipulierte CSVs nicht mit hochgezogen werden.
      • Keine abgeleiteten Files (`data/guv/`, `dashboard/`) — der Commit
        dokumentiert ausschließlich: „diese SuSa-Rohdaten hat der Upload
        aus dem Admin gebracht, Pipeline-Rerun ist reproduzierbar".
      • Kein Push. Lässt sich bei Fehlern jederzeit per `git reset HEAD~1`
        rückgängig machen.

    Returns: True wenn ein Commit entstand, False wenn übersprungen.
    """
    if not downloaded_names:
        return False
    # Im Pipeline-Worker (Local-Mode) gibt es kein User-konfiguriertes Git
    # — und das Repo wird sowieso bei jedem Build via `git reset --hard`
    # auf origin gebracht. Auto-Commit hier wäre kontraproduktiv.
    if os.environ.get("REPORTING_LOCAL_MODE"):
        return False

    # Ist base_dir überhaupt ein Git-Repo? Wenn nicht (z. B. CI-Rerun aus
    # Tarball), still durchlaufen.
    try:
        subprocess.check_call(
            ["git", "-C", str(base_dir), "rev-parse", "--is-inside-work-tree"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        print("  ℹ  Auto-Commit: kein Git-Repo, übersprungen")
        return False

    # Pfade relativ zur Repo-Wurzel (git -C erwartet repo-relative Pfade,
    # nur dann greifen .gitignore-Regeln korrekt).
    rel_paths = []
    for name in downloaded_names:
        p = susa_dir / name
        try:
            rel_paths.append(str(p.relative_to(base_dir)))
        except ValueError:
            # Pfad liegt außerhalb der Repo-Wurzel → silent skip
            continue
    if not rel_paths:
        return False

    # Stage nur diese Dateien
    subprocess.check_call(
        ["git", "-C", str(base_dir), "add", "--"] + rel_paths,
    )

    # Gibt es wirklich einen staged Diff? (read-only Puts ohne Content-Änderung
    # wären denkbar, sollten aber nicht vorkommen — read_bytes-Compare fängt
    # das eigentlich schon im Sync ab.)
    res = subprocess.run(
        ["git", "-C", str(base_dir), "diff", "--cached", "--quiet", "--"] + rel_paths,
    )
    if res.returncode == 0:
        print("  ℹ  Auto-Commit: keine staged Änderungen, übersprungen")
        return False

    # Commit-Message: eine Zeile + Liste der betroffenen Files
    subject = f"sync(susa): {len(downloaded_names)} SuSa-Datei{'en' if len(downloaded_names) != 1 else ''} aus Admin-Upload"
    body = "\n".join(f"- {n}" for n in sorted(downloaded_names))
    full_msg = f"{subject}\n\n{body}\n"
    subprocess.check_call(
        ["git", "-C", str(base_dir), "commit", "-m", full_msg, "--"] + rel_paths,
    )
    print(f"  ✓  Auto-Commit: {len(downloaded_names)} SuSa-Datei(en) in Git committed")
    return True


def process_entity_period(period_key: str, period_data: dict, dry_run: bool) -> dict:
    """Wendet Mapping an und schreibt JSON. Gibt Ergebnis-Dict zurück."""
    from pipeline.position_mapper import apply_bs_opening_mapping, apply_mapping

    year = period_data["year"]
    month = period_data["month"]
    accounts = period_data["accounts"]

    guv = apply_mapping(
        accounts,
        ENTITY,
        year,
        month,
        TENANT.guv_positions,
        TENANT.balance_sheet_positions,
        TENANT.legacy_overrides,
    )

    # Plan-Daten mappen, falls IST+PF gleichzeitig vorliegen
    plan_guv = None
    if period_data.get("has_plan_delta"):
        plan_guv = apply_mapping(
            period_data["plan_accounts"],
            ENTITY,
            year,
            month,
            TENANT.guv_positions,
            TENANT.balance_sheet_positions,
            TENANT.legacy_overrides,
        )

    # Für Januar: Eröffnungsbilanzsalden (31.12. Vorjahr) aus EB-Spalten berechnen
    opening_bs: dict = {}
    if month == 1:
        opening_bs = apply_bs_opening_mapping(
            accounts,
            ENTITY,
            year,
            TENANT.balance_sheet_positions,
            TENANT.legacy_overrides,
        )

    output = {
        "meta": {
            "entity": ENTITY,
            "period": period_key,
            "year": year,
            "month": month,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "source_files": sorted(period_data["source_files"]),
            "mapping_used": guv["mapping_used"],
            "has_plan_delta": bool(plan_guv),
            "plan_source_files": sorted(period_data.get("plan_source_files", [])),
            "is_forecast": period_data.get("is_forecast", False),
        },
        "summary": guv["summary"],
        "positions": {
            name: {
                "value_eur": pos["value_eur"],
                "sign": pos["sign"],
                "accounts": pos["accounts"],
            }
            for name, pos in guv["positions"].items()
        },
        "unmapped_accounts": guv["unmapped_accounts"],
        "opening_bs": opening_bs,
    }

    if plan_guv:
        output["plan_positions"] = {
            name: {"value_eur": pos["value_eur"]} for name, pos in plan_guv["positions"].items()
        }

    if not dry_run:
        out_folder = OUTPUT_DIR / ENTITY
        out_folder.mkdir(parents=True, exist_ok=True)
        out_file = out_folder / f"{year}_{month:02d}.json"
        with open(out_file, "w", encoding="utf-8") as f:
            json.dump(output, f, ensure_ascii=False, indent=2)
        print(f"  ✓ Geschrieben: {out_file.relative_to(BASE_DIR)}")
    else:
        print(
            f"  [dry-run] Würde schreiben: data/guv/{TENANT.tenant_id}/{ENTITY}/{year}_{month:02d}.json"
        )

    return output


def run(
    month_filter: Optional[str],
    dry_run: bool,
    skip_personnel: bool,
    skip_staff_live: bool = False,
    skip_susa_sync: bool = False,
    no_susa_commit: bool = False,
):
    from pipeline.multi_entity_hooks import apply_consolidation, apply_ilv_allocations
    from pipeline.personnel_allocator import run_entity as run_personnel
    from pipeline.staff_fetch import sync_staff_snapshot
    from pipeline.susa_fetch import local_susa_dir, sync_susa_snapshot
    from pipeline.susa_reader import read_susa_folder

    is_multi_entity = len(TENANT.entity_ids()) > 1
    entity_susa_dir = local_susa_dir(
        TENANT.tenant_id,
        ENTITY,
        is_multi_entity=is_multi_entity,
    )
    entity_susa_dir.mkdir(parents=True, exist_ok=True)

    print(f"\n{'=' * 60}")
    print(f"  Controlling Pipeline – {TENANT.company_name} / Entity: {ENTITY}")
    print(f"{'=' * 60}")

    # staff.json aus Pexcom-Backend holen (Snapshot wird überschrieben).
    # Bei fehlender SSH-Verbindung ODER ungültigem Schema wird der vorhandene
    # Snapshot weiterbenutzt. KSt-IDs aus tenant.json::cost_centers werden
    # gegen meta.departments + allocation-Keys validiert.
    if not skip_staff_live and not dry_run:
        print()
        cc_ids = {
            c["id"] for c in (TENANT.cost_centers or []) if isinstance(c, dict) and c.get("id")
        }
        sync_staff_snapshot(
            STAFF_PATH,
            tenant_id=TENANT.tenant_id,
            cost_center_ids=cc_ids or None,
        )

    # SuSa-CSVs aus dem Reporting-Tenant holen (analog #1.1 staff.json).
    # User uploadet im Admin → Storage hält die Wahrheit → wir spiegeln
    # nach dem per ``local_susa_dir`` bestimmten Pfad (single-entity: flat
    # unter ``susa/<tenant>/``, multi-entity: ``susa/<tenant>/<entity>/``).
    # Local-only-Dateien bleiben unangetastet (offline-Fall).
    if not skip_susa_sync and not dry_run:
        sync_stats = sync_susa_snapshot(
            entity_susa_dir,
            tenant_id=TENANT.tenant_id,
            entity_id=ENTITY,
            is_multi_entity=is_multi_entity,
        )
        # Auto-Commit der frisch gesyncten SuSas — macht jede Pipeline-Runde
        # nach Admin-Upload selbst-dokumentierend (Git-Historie zeigt, wann
        # welche Periode reinkam). Scope eng: nur die heruntergeladenen Files,
        # keine Pipeline-Outputs. Über `--no-susa-commit` deaktivierbar.
        if not no_susa_commit and not sync_stats.get("offline"):
            _auto_commit_susa(BASE_DIR, entity_susa_dir, sync_stats.get("downloaded_names", []))

    # Nach dem (möglichen) Sync prüfen, ob überhaupt etwas zu verarbeiten ist
    if not any(entity_susa_dir.glob("SUSA_*.csv")):
        print(f"❌ Kein einziger SuSa-CSV in {entity_susa_dir} (auch nicht nach Sync). Abbruch.")
        sys.exit(1)

    try:
        periods = read_susa_folder(entity_susa_dir, ENTITY)
    except FileNotFoundError as e:
        print(f"  ❌ {e}")
        sys.exit(1)

    total_ok = 0
    total_warn = 0
    entity_results: dict = {}

    for period_key in sorted(periods.keys()):
        # Monatsfilter anwenden
        if month_filter and period_key != month_filter:
            continue

        print(f"\n  Periode: {period_key}")
        period_data = periods[period_key]
        print(f"  Dateien: {len(period_data['source_files'])} CSV-Dateien")
        print(f"  Konten:  {len(period_data['accounts'])} Sachkonten")

        result = process_entity_period(period_key, period_data, dry_run)
        entity_results[period_key] = result

        # Zusammenfassung ausgeben
        s = result["summary"]
        print(f"  Erträge:       {s['total_ertraege_eur']:>12,.2f} EUR")
        print(f"  Aufwendungen:  {s['total_aufwendungen_eur']:>12,.2f} EUR")
        print(f"  EBITDA:        {s['ebitda_eur']:>12,.2f} EUR")

        # Warnungen bei nicht gemappten Konten
        unmapped = result["unmapped_accounts"]
        if unmapped:
            total_warn += 1
            print(f"  ⚠  {len(unmapped)} nicht gemappte P&L-Konten:")
            for u in unmapped:
                net = u["period_haben"] - u["period_soll"]
                print(f"     {u['nr']:6s}  {u['name']:<45}  Haben-Soll: {net:>10,.2f} EUR")
        else:
            total_ok += 1
            print("  ✓  Alle P&L-Konten gemappt")

    # ── Verwaiste Monatsdateien entfernen ───────────────────────────────
    # Nur bei einem vollständigen Lauf: Ein Monat, zu dem es keine SuSa mehr
    # gibt, darf nicht aus einer alten Ausgabe weiter im Dashboard stehen.
    if not month_filter and not dry_run:
        from pipeline.outputs import prune_period_files

        removed = prune_period_files(OUTPUT_DIR / ENTITY, periods.keys())
        if removed:
            print(f"\n  🧹 Ohne SuSa entfernt: {', '.join(removed)}")

    # ── Multi-Entity-Hooks (no-op bei Single-Entity / Feature aus) ──────
    # Aktueller Run verarbeitet genau eine Entity; die Hooks sind dann
    # Pass-Throughs. Für Holding-Strukturen liefert eine übergeordnete
    # Orchestrierung die `entities_guv`-Dicts mehrerer Entities und füttert
    # sie in genau diese Funktionen — Signatur bleibt stabil.
    entities_guv = {ENTITY: entity_results}
    entities_guv = apply_ilv_allocations(entities_guv, TENANT)
    entities_guv = apply_consolidation(entities_guv, TENANT)

    # ── Personalkostenverteilung ─────────────────────────────────────────
    if not skip_personnel and not dry_run and STAFF_PATH.exists():
        guv_dir = OUTPUT_DIR / ENTITY
        if guv_dir.exists():
            out_path, n = run_personnel(
                entity=ENTITY,
                guv_dir=guv_dir,
                staff_path=STAFF_PATH,
                output_dir=PERSONNEL_DIR,
                merged_from={
                    e["id"]: str(e["merged_on"])
                    for e in TENANT.entities
                    if e.get("merged_into") == ENTITY and e.get("merged_on")
                },
            )
            print(f"\n  👥 Personal: {n} Monate → {out_path.relative_to(BASE_DIR)}")
        else:
            print("\n  👥 Personal: übersprungen (kein GuV-Output)")
    elif skip_personnel:
        print("\n  👥 Personal: übersprungen (--skip-personnel)")

    print(f"\n{'=' * 60}")
    print(f"Fertig: {total_ok} Perioden OK, {total_warn} mit Warnungen")


def main():
    parser = argparse.ArgumentParser(description="Controlling Pipeline – SuSa → GuV JSON")
    parser.add_argument(
        "--tenant",
        help="Tenant-ID (überschreibt TENANT_ID env var; Prescan-Flag)",
    )
    parser.add_argument(
        "--entity",
        help="Entity-ID (überschreibt TENANT_ENTITY env var; Prescan-Flag)",
    )
    parser.add_argument(
        "--month",
        help="Nur diesen Monat verarbeiten, Format: YYYY-MM (z.B. 2025-01)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Nur Vorschau – keine JSON-Dateien schreiben",
    )
    parser.add_argument(
        "--skip-personnel",
        action="store_true",
        help="Personalkostenverteilung nicht berechnen",
    )
    parser.add_argument(
        "--skip-staff-live",
        action="store_true",
        help="staff.json NICHT live aus Pexcom holen, nur den lokalen Snapshot nutzen",
    )
    parser.add_argument(
        "--skip-susa-sync",
        action="store_true",
        help="SuSa-CSVs NICHT aus Reporting-Storage synchronisieren, nur lokalen Ordner nutzen",
    )
    parser.add_argument(
        "--no-susa-commit",
        action="store_true",
        help="Keinen Auto-Commit der gesyncten SuSa-CSVs anlegen",
    )
    args = parser.parse_args()

    run(
        args.month,
        args.dry_run,
        args.skip_personnel,
        args.skip_staff_live,
        args.skip_susa_sync,
        args.no_susa_commit,
    )


if __name__ == "__main__":
    main()
