"""
drivers_config.py
-----------------
Lädt `drivers.json` (Schema v1, siehe `docs/drivers-schema.md`) neben
`tenant.json` aus dem Tenant-Storage und liefert eine Zeitreihen-API mit
Forward-Fill-Semantik (Sparse → Dense).

Verwendung:

    from pipeline.drivers_config import load_drivers

    drv = load_drivers("demo-gmbh")              # {} wenn Datei fehlt (kein Fehler)
    if drv:
        sve_sep25 = drv.value("sve", "HOL", "2025-09")  # 520
        anteile = drv.shares("sve", ["HOL","OPA","OPB"], "2025-09")

ILV-Engine und Dashboard-KPIs greifen hier ab. Fehlt die Datei, sind
Driver-basierte Features (z. B. `ilv_rules` mit `basis_driver`) deaktiviert
— der Pipeline-Lauf bricht nicht ab.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from pipeline._remote import RemoteUnavailable, read_container_file

REPO_ROOT = Path(__file__).parent.parent


class DriversConfigError(Exception):
    """Fehler beim Laden oder Validieren von drivers.json."""


@dataclass(frozen=True)
class DriversConfig:
    tenant_id: str
    primary_driver: Optional[str]
    drivers: dict  # {driver_id: {label, unit, source, actual, plan}}
    source: str

    # ── Basis-Zugriff ────────────────────────────────────────────────

    def has(self, driver_id: str) -> bool:
        return driver_id in self.drivers

    def label(self, driver_id: str) -> str:
        d = self.drivers.get(driver_id) or {}
        return d.get("label") or driver_id

    # ── Zeitreihen mit Forward-Fill ──────────────────────────────────

    def value(
        self,
        driver_id: str,
        entity_id: str,
        period_key: str,  # "YYYY-MM"
        *,
        scenario: str = "actual",
    ) -> float:
        """Driver-Wert einer Entity für genau einen Monat.

        Sparse → Dense via Forward-Fill: sucht den jüngsten Change-Punkt
        `<= period_key` und gibt dessen Wert zurück. Gibt 0.0 zurück,
        wenn:
        - Driver unbekannt,
        - Entity fehlt im Scenario,
        - `period_key` liegt vor dem ersten Change-Punkt.
        """
        d = self.drivers.get(driver_id)
        if not d:
            return 0.0
        sc = d.get(scenario) or {}
        series = sc.get(entity_id) or {}
        if not series:
            return 0.0
        # Sortierte Change-Punkte (Strings "YYYY-MM" sind lexikographisch OK)
        latest = None
        for k in sorted(series.keys()):
            if k <= period_key:
                latest = series[k]
            else:
                break
        if latest is None:
            return 0.0
        try:
            return float(latest)
        except (TypeError, ValueError):
            return 0.0

    def pool(
        self,
        driver_id: str,
        entity_ids: list[str],
        period_key: str,
        *,
        scenario: str = "actual",
    ) -> float:
        """Summe des Drivers über mehrere Entities in einer Periode."""
        return sum(self.value(driver_id, eid, period_key, scenario=scenario) for eid in entity_ids)

    def shares(
        self,
        driver_id: str,
        entity_ids: list[str],
        period_key: str,
        *,
        scenario: str = "actual",
    ) -> dict[str, float]:
        """Anteile (Summe = 1.0, außer Pool = 0) je Entity."""
        vals = {
            eid: self.value(driver_id, eid, period_key, scenario=scenario) for eid in entity_ids
        }
        total = sum(vals.values())
        if total <= 0:
            return {eid: 0.0 for eid in entity_ids}
        return {eid: (v / total) for eid, v in vals.items()}


# ─── Source-Resolution ─────────────────────────────────────────────────


def _resolve_source(tenant_id: str) -> tuple[bytes | None, str | None]:
    """`drivers.json` ist optional — gibt (None, None) zurück, wenn absent."""
    explicit = os.environ.get("REPORTING_DRIVERS_FILE", "").strip()
    if explicit:
        p = Path(explicit)
        if p.exists():
            return p.read_bytes(), f"file:{p}"
        return None, None

    from pipeline._paths import tenant_config_file, tenants_root

    local_path = tenant_config_file(tenant_id, "drivers.json")
    if local_path.exists():
        try:
            label = local_path.relative_to(tenants_root())
        except ValueError:
            label = local_path
        return local_path.read_bytes(), f"local:{label}"

    remote_path = f"/data/{tenant_id}/drivers.json"
    try:
        return read_container_file(remote_path), f"remote:{remote_path}"
    except RemoteUnavailable:
        return None, None


def _validate(raw: dict) -> None:
    if not isinstance(raw, dict):
        raise DriversConfigError("drivers.json: Root muss Objekt sein")
    ver = raw.get("schema_version")
    if ver != 1:
        raise DriversConfigError(
            f"drivers.json: schema_version={ver!r} nicht unterstützt (erwartet 1)"
        )
    drivers = raw.get("drivers")
    if not isinstance(drivers, dict):
        raise DriversConfigError("drivers.json: drivers muss Objekt sein")
    for did, d in drivers.items():
        if not isinstance(d, dict):
            raise DriversConfigError(f"drivers.{did}: kein Objekt")
        for scenario in ("actual", "plan"):
            sc = d.get(scenario)
            if sc is None:
                continue
            if not isinstance(sc, dict):
                raise DriversConfigError(f"drivers.{did}.{scenario}: muss Objekt sein")
            for ent, series in sc.items():
                if not isinstance(series, dict):
                    raise DriversConfigError(f"drivers.{did}.{scenario}.{ent}: muss Objekt sein")
                for pk in series.keys():
                    if not (
                        isinstance(pk, str)
                        and len(pk) == 7
                        and pk[4] == "-"
                        and pk[:4].isdigit()
                        and pk[5:].isdigit()
                    ):
                        raise DriversConfigError(
                            f"drivers.{did}.{scenario}.{ent}: Key {pk!r} ist kein YYYY-MM"
                        )


_cache: dict[str, DriversConfig | None] = {}


def load_drivers(tenant_id: str) -> DriversConfig | None:
    """Lädt drivers.json. Gibt `None` zurück, wenn die Datei nicht existiert."""
    if tenant_id in _cache:
        return _cache[tenant_id]

    raw_bytes, source = _resolve_source(tenant_id)
    if raw_bytes is None:
        _cache[tenant_id] = None
        return None

    try:
        raw = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DriversConfigError(f"drivers.json JSON-Fehler ({source}): {exc}")

    _validate(raw)

    cfg = DriversConfig(
        tenant_id=tenant_id,
        primary_driver=raw.get("primary_driver"),
        drivers=dict(raw.get("drivers") or {}),
        source=source or "",
    )
    _cache[tenant_id] = cfg
    print(f"  ✓  drivers.json geladen: {tenant_id} ({source})")
    return cfg
