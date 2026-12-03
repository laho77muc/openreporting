"""
multi_entity_runner.py
----------------------
Post-Step nach allen per-Entity ``pipeline.run``-Läufen: liest die
geschriebenen GuV-JSONs je Entity ein, wendet die Multi-Entity-Hooks
(ILV + Konsolidierung) auf das Gesamt-Dict an und schreibt die Ergebnisse
zurück:

  - Je Einzel-Entity: ``data/guv/<TID>/<ENTITY>/<YYYY>_<MM>.json`` bleibt
    strukturell identisch, aber ``meta.ilv_computed`` wird (optional)
    hinzugefügt.
  - GRP-Pseudo-Entity: ``data/guv/<TID>/GRP/<YYYY>_<MM>.json`` neu geschrieben
    (aggregiert + ILV-eliminiert), wenn ``features.consolidation=true``.

Der Runner wird vom ``build_all_tenants.py``-Orchestrator aufgerufen,
nachdem alle per-Entity ``pipeline.run``-Subprozesse durchgelaufen sind,
aber bevor ``pipeline.build_dashboard`` die Entity-HTMLs erzeugt.

Single-Entity-Tenants: No-Op (frühes Return).
"""

from __future__ import annotations

import json
from pathlib import Path

from pipeline._paths import output as _output
from pipeline.drivers_config import load_drivers
from pipeline.multi_entity_hooks import apply_consolidation, apply_ilv_allocations
from pipeline.tenant_config import TenantConfig, load_tenant

BASE_DIR = Path(__file__).parent.parent
# Default-Pfade. Werden in finalize() durch tenant-spezifische überschrieben,
# damit mehrere Multi-Entity-Mandanten sich nicht beim GRP-
# Aggregat überschreiben.
# Werden in finalize() je Mandant gesetzt (Pfade aus reporting_store).
GUV_DIR: Path | None = None
PERSONNEL_DIR: Path | None = None


def _read_entity_results(entity_id: str) -> dict[str, dict]:
    """Liest alle ``data/guv/<TID>/<ENTITY>/<YYYY>_<MM>.json`` zurück in ein Dict."""
    ent_dir = GUV_DIR / entity_id
    if not ent_dir.is_dir():
        return {}
    out: dict[str, dict] = {}
    for f in sorted(ent_dir.glob("*.json")):
        try:
            with open(f, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            print(f"  ⚠  {f.relative_to(BASE_DIR)}: unlesbar ({exc})")
            continue
        period_key = (data.get("meta") or {}).get("period")
        if not period_key:
            # Fallback: aus Dateinamen
            period_key = f.stem.replace("_", "-")
        out[period_key] = data
    return out


def _write_entity_results(entity_id: str, results: dict[str, dict]) -> int:
    ent_dir = GUV_DIR / entity_id
    ent_dir.mkdir(parents=True, exist_ok=True)
    n = 0
    for period_key, data in results.items():
        meta = data.get("meta") or {}
        y = meta.get("year")
        m = meta.get("month")
        if not (y and m):
            # aus period_key ableiten (YYYY-MM)
            try:
                y, m = period_key.split("-")
                y, m = int(y), int(m)
            except (ValueError, AttributeError):
                continue
        out_file = ent_dir / f"{int(y)}_{int(m):02d}.json"
        with open(out_file, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        n += 1
    return n


def _aggregate_grp_personnel(entity_ids: list[str]) -> int:
    """Summiert Personal-KSt-Werte der Child-Entities zu einem GRP-Snapshot.

    Der generic-UKV-Renderer liest `personal_<KSt>` aus dem Entity-Personnel-File;
    für die konsolidierte Gruppen-Ansicht braucht er ein aggregiertes GRP.json.
    Struktur je (year, month):
      - KSt-Keys {GAD, OBJ, …}: `{eur: Σ, pct: None}`
      - Summen: `actual_total_eur`, `modeled_total_eur`, `active_headcount`, `active_fte`

    ILV zwischen Schwester-Entities läuft nicht über Personalkosten (sondern
    über ILV-Expense/Revenue-Positionen in der GuV), deshalb keine Elimination
    auf Personalebene. Einfache Summe ist konsolidierungskonform.
    """
    agg: dict[str, dict[str, dict]] = {}
    for eid in entity_ids:
        f = PERSONNEL_DIR / f"{eid}.json"
        if not f.is_file():
            continue
        try:
            with open(f, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            print(f"  ⚠  {f.relative_to(BASE_DIR)}: unlesbar ({exc})")
            continue
        for year, months in data.items():
            if not isinstance(months, dict):
                continue
            for month, snap in months.items():
                if not isinstance(snap, dict):
                    continue
                bucket = agg.setdefault(year, {}).setdefault(month, {})
                for k, v in snap.items():
                    if isinstance(v, dict) and "eur" in v:  # KSt-Snapshot
                        prev = bucket.setdefault(k, {"eur": 0.0, "pct": None})
                        prev["eur"] = round(prev["eur"] + (v.get("eur") or 0.0), 2)
                    elif k in (
                        "actual_total_eur",
                        "modeled_total_eur",
                        "active_headcount",
                        "active_fte",
                    ):
                        bucket[k] = round((bucket.get(k) or 0) + (v or 0), 2)
    if not agg:
        return 0
    PERSONNEL_DIR.mkdir(parents=True, exist_ok=True)
    with open(PERSONNEL_DIR / "GRP.json", "w", encoding="utf-8") as fh:
        json.dump(agg, fh, ensure_ascii=False, indent=2)
    return sum(len(m) for m in agg.values())


def finalize(tenant: TenantConfig) -> dict:
    """Hook-Phase: ILV + Consolidation auf allen bereits geschriebenen
    Entity-GuVs. Single-Entity-Tenants kurzschließen.

    Rückgabe: Telemetrie-Dict für den Orchestrator-Log.
    """
    # Tenant-isolierte Pfade aktivieren (Fix Tenant-Collision GRP).
    global GUV_DIR, PERSONNEL_DIR
    GUV_DIR = _output().guv_tenant_dir(tenant.tenant_id)
    PERSONNEL_DIR = _output().personnel_dir(tenant.tenant_id)

    entity_ids = tenant.entity_ids()
    if len(entity_ids) <= 1:
        return {"skipped": True, "reason": "single_entity", "entities": entity_ids}

    # Alle Einzel-Entity-Outputs einlesen
    entities_guv: dict[str, dict[str, dict]] = {}
    for eid in entity_ids:
        res = _read_entity_results(eid)
        if res:
            entities_guv[eid] = res

    if not entities_guv:
        return {"skipped": True, "reason": "no_guv_outputs", "entities": entity_ids}

    # drivers.json (optional) — ILV-Schlüssel nur mit Drivers auflösbar
    drivers = load_drivers(tenant.tenant_id)

    # ILV-Hook (no-op für IST, aktiv für Forecast)
    entities_guv = apply_ilv_allocations(entities_guv, tenant, drivers=drivers)

    # Konsolidierungs-Hook (erzeugt GRP-Pseudo-Entity)
    entities_guv = apply_consolidation(entities_guv, tenant)

    # Ergebnisse zurückschreiben
    written = {}
    for eid, results in entities_guv.items():
        n = _write_entity_results(eid, results)
        written[eid] = n

    # Konsolidierte Pseudo-Entities (GRP) entstehen nur hier; Monate, die es
    # in keiner Einzel-Entity mehr gibt, fallen auch dort weg.
    from pipeline.outputs import prune_period_files

    for eid, results in entities_guv.items():
        if eid not in entity_ids:
            removed = prune_period_files(GUV_DIR / eid, results.keys())
            if removed:
                print(f"  🧹 {eid}: ohne Quelle entfernt: {', '.join(removed)}")

    # Personnel-Aggregat für die GRP-Pseudo-Entity — nötig, damit der
    # generic-UKV-Renderer im GRP-Dashboard Personal je KSt ausweisen kann.
    grp_personnel_months = _aggregate_grp_personnel(entity_ids)

    return {
        "skipped": False,
        "entities": list(entities_guv.keys()),
        "written": written,
        "grp_personnel_months": grp_personnel_months,
        "drivers_loaded": drivers is not None,
    }


def main():
    """CLI: ``python -m pipeline.multi_entity_runner --tenant=<id>``."""
    import argparse
    import os
    import sys

    ap = argparse.ArgumentParser(description="Post-Step Multi-Entity Hooks (ILV + Consolidation)")
    ap.add_argument("--tenant", help="Tenant-ID (überschreibt TENANT_ID)")
    args = ap.parse_args()

    if args.tenant:
        os.environ["TENANT_ID"] = args.tenant

    try:
        tenant = load_tenant()
    except Exception as exc:
        print(f"❌ tenant.json: {exc}")
        sys.exit(1)

    print(f"\n  Multi-Entity-Finalize: {tenant.company_name} ({tenant.tenant_id})")
    stats = finalize(tenant)
    if stats.get("skipped"):
        print(f"    → übersprungen ({stats.get('reason')})")
        return
    print(f"    → Entities: {stats['entities']}")
    print(f"    → Files geschrieben: {stats['written']}")
    print(f"    → GRP-Personnel-Aggregat: {stats.get('grp_personnel_months', 0)} Perioden")
    print(f"    → drivers.json: {'ja' if stats['drivers_loaded'] else 'nein'}")


if __name__ == "__main__":
    main()
