"""
staff_fetch.py
--------------
Holt staff.json live aus dem Pexcom-Tenant des Reporting-Storage-Containers.
Überschreibt den lokalen Snapshot bei Erfolg, damit die Pipeline die Live-
Daten nutzt UND die Versionierung via Git weiterläuft.

Pexcom-Pfad: ``/data/<tenant_id>/pexcom/current.json`` (je Mandant isoliert).

Fallback-Hierarchie bei Fehler / ungültigen Daten:
  • Live-Pull schlägt fehl (RemoteUnavailable / JSONDecode)
  • Schema-Validierung schlägt fehl (siehe ``validate_pexcom_payload``)
  → in beiden Fällen wird der bestehende lokale Snapshot weiterbenutzt,
    sofern ``allow_offline=True``. Pipeline läuft dadurch auch offline +
    bei korrupter Pexcom-Quelle weiter.

Aufruf-Beispiel::

    from pipeline.staff_fetch import sync_staff_snapshot
    sync_staff_snapshot(Path("tenants/demo-gmbh/staff.json"),
                        tenant_id="demo-gmbh",
                        tenant=TENANT)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pipeline._remote import RemoteUnavailable, read_container_file


def _remote_pexcom_path(tenant_id: str) -> str:
    """Tenant-scoped Pfad für die pexcom current.json im Reporting-Storage."""
    return f"/data/{tenant_id}/pexcom/current.json"


def _read_with_fallback(tenant_id: str) -> tuple[bytes, str]:
    """Liest die Pexcom-Datei des Mandanten.

    Returns: (raw_bytes, source_path) — letzteres für Logging.
    Raises: RemoteUnavailable, wenn der Pfad nicht lesbar ist.
    """
    primary = _remote_pexcom_path(tenant_id)
    return read_container_file(primary), primary


# ─── Schema-Validierung ─────────────────────────────────────────────────────


class PexcomValidationError(Exception):
    """Pexcom-Payload entspricht nicht dem erwarteten Schema."""


def validate_pexcom_payload(data: Any, *, cost_center_ids: set[str]) -> tuple[list[str], list[str]]:
    """Validiert eine pexcom current.json gegen das tenant-Setup.

    Trennung zwischen blockierenden Fehlern (errors → Snapshot-Fallback)
    und Warnungen (warnings → Sync läuft trotzdem):

    **Errors** (machen die Verteilung mathematisch unmöglich):
      • Top-Level kein dict / staff keine Liste / meta.departments kein dict
      • allocation-Keys, die kein Department in meta.departments haben
        (Allocator könnte den Anteil nirgends hin verteilen)
      • Σ allocation außerhalb [0.99, 1.01] (Rundungs-Toleranz)
      • allocation-Werte nicht-numerisch

    **Warnings** (Pipeline rechnet trotzdem korrekt, KSt bekommt eben 0 %):
      • Eine tenant.json::cost_centers-ID hat kein Department in pexcom →
        bedeutet praktisch: keine Mitarbeiter sind dieser KSt zugeordnet,
        sie taucht im Personalkosten-Drilldown mit 0 € auf. Häufiger
        Übergangszustand, wenn der Admin via UI eine neue KSt anlegt
        bevor sie in Pexcom mit Department + Mitarbeitern befüllt wird.

    Toleranz für Σ allocation: [0.99, 1.01]. Frontend rundet auf 0.01,
    eine engere Toleranz würde Rundungsfehler durchgehend rejecten,
    eine weitere echte Fehlbuchungen durchwinken.

    Returns: (errors, warnings) — beide Listen leer = vollständig valide.
    """
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(data, dict):
        errors.append(f"Top-Level ist {type(data).__name__}, erwartet dict")
        return errors, warnings

    meta = data.get("meta") or {}
    if not isinstance(meta, dict):
        errors.append("meta ist kein dict")
        return errors, warnings

    deps_raw = meta.get("departments") or {}
    if not isinstance(deps_raw, dict):
        errors.append("meta.departments ist kein dict")
        return errors, warnings
    deps = set(deps_raw.keys())

    missing_cc = cost_center_ids - deps
    if missing_cc:
        warnings.append(
            f"meta.departments fehlt KSt-IDs aus tenant.json::cost_centers "
            f"{sorted(missing_cc)} — diese KSt bekommen 0 € Personalkosten"
        )

    staff = data.get("staff")
    if not isinstance(staff, list):
        errors.append("staff ist keine Liste")
        return errors, warnings

    for idx, emp in enumerate(staff):
        if not isinstance(emp, dict):
            errors.append(f"staff[{idx}]: kein dict ({type(emp).__name__})")
            continue
        ident = emp.get("id") or emp.get("name") or f"<idx {idx}>"
        alloc = emp.get("allocation") or {}
        if not isinstance(alloc, dict):
            errors.append(f"staff[{ident}]: allocation ist kein dict")
            continue
        unknown = set(alloc.keys()) - deps
        if unknown:
            errors.append(
                f"staff[{ident}]: allocation enthält unbekannte Department-IDs "
                f"{sorted(unknown)} (erlaubt: {sorted(deps)})"
            )
        if alloc:
            try:
                total = sum(float(v) for v in alloc.values())
            except (TypeError, ValueError):
                errors.append(f"staff[{ident}]: allocation hat nicht-numerische Werte")
                continue
            if not (0.99 <= total <= 1.01):
                errors.append(f"staff[{ident}]: Σ allocation = {total:.4f}, erwartet ≈ 1.0")

    return errors, warnings


# ─── Sync-Flow ──────────────────────────────────────────────────────────────


def sync_staff_snapshot(
    snapshot_path: Path,
    *,
    tenant_id: str,
    cost_center_ids: set[str] | None = None,
    allow_offline: bool = True,
) -> dict:
    """
    Sync-Flow:
      1. Lese tenant-scoped Pexcom-Pfad (mit Legacy-Fallback).
      2. Validiere Payload gegen ``cost_center_ids`` (wenn übergeben).
      3. Bei Erfolg: Snapshot überschreiben (Indent=2 für Git-Diffs).
      4. Bei Fehler (Remote/JSON/Schema): Snapshot lesen + zurückgeben
         (sofern ``allow_offline``).

    Args:
        snapshot_path: lokale staff.json (wird bei erfolgreichem Sync überschrieben).
        tenant_id:     Tenant-ID für den Remote-Pfad.
        cost_center_ids: KSt-IDs aus tenant.json::cost_centers. Wenn None,
                       wird Schema-Validierung übersprungen (Migrations-Hilfe).
        allow_offline: Bei Fehler Snapshot weiternutzen statt zu raisen.

    Returns: staff-Data-Dict (meta + staff).
    """

    def _fallback_snapshot(reason: str) -> dict:
        if not allow_offline:
            raise PexcomValidationError(reason) if "Schema" in reason else RemoteUnavailable(reason)
        print(f"  ⚠  {reason} — nutze Snapshot {snapshot_path}")
        if not snapshot_path.exists():
            raise RemoteUnavailable(f"{reason} — und Snapshot {snapshot_path} existiert nicht")
        return json.loads(snapshot_path.read_text(encoding="utf-8"))

    # 1. Live-Pull
    try:
        raw, source = _read_with_fallback(tenant_id)
        data = json.loads(raw)
    except RemoteUnavailable as exc:
        return _fallback_snapshot(f"Live-pexcom nicht erreichbar ({type(exc).__name__})")
    except json.JSONDecodeError as exc:
        return _fallback_snapshot(f"Live-pexcom liefert kein valides JSON ({exc})")

    # 2. Schema-Validierung — errors blockieren, warnings werden geloggt.
    if cost_center_ids is not None:
        errors, warnings = validate_pexcom_payload(data, cost_center_ids=cost_center_ids)
        for w in warnings:
            print(f"  ⚠  pexcom-warn: {w}")
        if errors:
            joined = "\n     • ".join(errors)
            return _fallback_snapshot(
                f"Schema-Validierung fehlgeschlagen für {source}:\n     • {joined}"
            )

    # 3. Snapshot updaten
    new_text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    if not snapshot_path.exists() or snapshot_path.read_text(encoding="utf-8") != new_text:
        snapshot_path.parent.mkdir(parents=True, exist_ok=True)
        snapshot_path.write_text(new_text, encoding="utf-8")
        changed = " (Snapshot aktualisiert)"
    else:
        changed = " (Snapshot unverändert)"

    print(f"  ✓  pexcom live: {len(data.get('staff', []))} MA aus {source}{changed}")
    return data
