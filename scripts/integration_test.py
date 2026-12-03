#!/usr/bin/env python3
"""
integration_test.py
-------------------
Invariant-basierter Integrationstest pro Tenant (Phase 9).

Pro Tenant/Entity wird die Pipeline komplett durchlaufen und anschließend
gegen eine kleine Zahl von Invarianten geprüft:

  1. Pipeline-Run produziert für jede erwartete Periode eine GuV-JSON.
  2. `build_dashboard.validate_gkv_ukv_consistency` liefert max Δ < 1 €.
  3. Keine unmapped P&L-Konten in einer der Perioden.
  4. GuV-Summen (Erträge/Aufwendungen/EBITDA) sind endlich (keine NaN/inf).

Ein echter Snapshot-Test (Golden-File-Vergleich) ist bewusst *nicht* hier —
die Reporting-Logik evolviert zu oft, als dass sich ein Byte-Vergleich
ökonomisch verwalten ließe. Die Invarianten sind stabil und fangen die
relevanten Regressions-Klassen.

Verwendung:
    python scripts/integration_test.py --tenant demo-gmbh --entity DEMO
    python scripts/integration_test.py --all   # alle Tenants, exit-code 1 bei Fehler
"""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(BASE_DIR))

from pipeline._paths import discover_tenant_ids, output, tenant_config_file  # noqa: E402

MAX_GKV_UKV_DELTA_EUR = 1.00


def _discover_tenants() -> list[tuple[str, list[str]]]:
    out = []
    for tid in discover_tenant_ids():
        f = tenant_config_file(tid, "tenant.json")
        raw = json.loads(f.read_text(encoding="utf-8"))
        ents = [e["id"] for e in raw.get("entities", []) if e.get("id")]
        out.append((raw["tenant_id"], ents))
    return out


def _count_guv_files(tenant: str, entity: str) -> int:
    d = output().guv_dir(tenant, entity)
    return len(list(d.glob("*.json"))) if d.exists() else 0


def _run_pipeline(tenant: str, entity: str) -> bool:
    env = dict(os.environ, REPORTING_LOCAL_MODE="1")
    cmd = [
        sys.executable,
        "-m",
        "pipeline.run",
        "--tenant",
        tenant,
        "--entity",
        entity,
        "--skip-personnel",
        "--skip-staff-live",
        "--skip-susa-sync",
        "--no-susa-commit",
    ]
    res = subprocess.run(cmd, cwd=str(BASE_DIR), env=env, capture_output=True, text=True)
    if res.returncode != 0:
        print(res.stdout)
        print(res.stderr, file=sys.stderr)
    return res.returncode == 0


def _check_invariants(tenant: str, entity: str) -> list[str]:
    """Gibt Liste von Fehlermeldungen zurück (leer = alles grün)."""
    errors: list[str] = []

    guv_dir = output().guv_dir(tenant, entity)
    if not guv_dir.exists():
        errors.append(f"GuV-Verzeichnis {guv_dir} existiert nicht")
        return errors

    files = sorted(guv_dir.glob("*.json"))
    if not files:
        errors.append("keine GuV-JSONs erzeugt")
        return errors

    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            errors.append(f"{f.name}: JSON-Fehler {e}")
            continue

        unmapped = data.get("unmapped_accounts") or []
        if unmapped:
            errors.append(
                f"{f.name}: {len(unmapped)} unmapped P&L-Konten "
                f"({', '.join(u.get('nr', '?') for u in unmapped[:5])}"
                f"{', …' if len(unmapped) > 5 else ''})"
            )

        summary = data.get("summary") or {}
        for k in ("total_ertraege_eur", "total_aufwendungen_eur", "ebitda_eur"):
            v = summary.get(k)
            if v is None or (isinstance(v, float) and not math.isfinite(v)):
                errors.append(f"{f.name}: summary.{k} ungültig ({v!r})")

    # GKV↔UKV-Konsistenz via build_dashboard-Funktion — wir rufen es über
    # einen Subprozess auf, damit Modul-Level-State je Tenant frisch ist.
    env = dict(os.environ, REPORTING_LOCAL_MODE="1")
    script = (
        "from pipeline.build_dashboard import build_all_data, "
        "validate_gkv_ukv_consistency;"
        "v = validate_gkv_ukv_consistency(build_all_data());"
        "import json; print(json.dumps({'ok': v['ok'], 'max': v.get('max_delta_eur', 0)}))"
    )
    cmd = [
        sys.executable,
        "-c",
        f"import sys; sys.argv=['build_dashboard','--tenant','{tenant}','--entity','{entity}']; "
        + script,
    ]
    res = subprocess.run(cmd, cwd=str(BASE_DIR), env=env, capture_output=True, text=True)
    if res.returncode != 0:
        errors.append(f"GKV↔UKV-Check crashte: {res.stderr.strip()[:200]}")
    else:
        try:
            v = json.loads(res.stdout.strip().splitlines()[-1])
            if v["max"] >= MAX_GKV_UKV_DELTA_EUR:
                errors.append(f"GKV↔UKV Δ={v['max']:.2f} € ≥ {MAX_GKV_UKV_DELTA_EUR:.2f} €")
        except (json.JSONDecodeError, KeyError, IndexError) as e:
            errors.append(f"GKV↔UKV-Output unparseable: {e}")

    return errors


def test_tenant_entity(tenant: str, entity: str) -> bool:
    print(f"\n── {tenant}/{entity} ──")
    ok = _run_pipeline(tenant, entity)
    if not ok:
        print("  ❌ pipeline.run schlug fehl")
        return False
    n = _count_guv_files(tenant, entity)
    print(f"  ✓ pipeline.run OK, {n} GuV-JSONs")

    errors = _check_invariants(tenant, entity)
    if errors:
        for e in errors:
            print(f"  ❌ {e}")
        return False
    print("  ✓ alle Invarianten grün")
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tenant")
    ap.add_argument("--entity")
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args()

    targets: list[tuple[str, str]] = []
    if args.all:
        for tid, ents in _discover_tenants():
            for ent in ents:
                targets.append((tid, ent))
    elif args.tenant and args.entity:
        targets.append((args.tenant, args.entity))
    else:
        ap.error("--all oder --tenant + --entity angeben")

    passed = sum(test_tenant_entity(t, e) for t, e in targets)
    total = len(targets)
    print(f"\n{'=' * 50}\n{passed}/{total} grün\n{'=' * 50}")
    sys.exit(0 if passed == total else 1)


if __name__ == "__main__":
    main()
