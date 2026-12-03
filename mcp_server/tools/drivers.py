"""get_drivers — Treiber-Werte (z.B. SVE = Standardverwaltungseinheiten).

Liest drivers.json aus der Tenant-Config. Filtert nach Periode (Year oder
Year-Month) und Entity (optional Whitelist via Scope).
"""

from __future__ import annotations

import json
from typing import Any

from ..auth import AuthContext
from ..config import Settings
from .bwa import BWAError


class _DriversNotFound(Exception):
    pass


def _load_drivers(settings: Settings, tenant_id: str) -> dict[str, Any]:
    path = settings.tenant_config_file(tenant_id, "drivers.json")
    if path is None:
        raise _DriversNotFound("drivers.json nicht gefunden")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BWAError(f"drivers.json korrupt: {exc}", status=500) from exc


def _filter_period(values: dict[str, Any], year: int | None, month: int | None) -> dict[str, Any]:
    """Filter {period_key: value} dict by year/month."""
    if year is None:
        return {k: v for k, v in values.items() if isinstance(v, int | float)}
    out: dict[str, Any] = {}
    for k, v in values.items():
        if not isinstance(v, int | float):
            continue
        # Period keys are typically "YYYY-MM" but spec allows also "YYYY"
        if "-" in k:
            try:
                y_s, m_s = k.split("-")
                y_i, m_i = int(y_s), int(m_s)
            except ValueError:
                continue
            if y_i != year:
                continue
            if month is not None and m_i != month:
                continue
            out[k] = v
        else:
            if k == str(year):
                out[k] = v
    return out


def get_drivers(
    settings: Settings,
    auth: AuthContext,
    *,
    period: str | None = None,
    entity: str | None = None,
    driver: str | None = None,
) -> dict[str, Any]:
    tenant_id = auth.scope.tenant_id

    try:
        drivers = _load_drivers(settings, tenant_id)
    except _DriversNotFound as exc:
        return {
            "_context": {
                "tenant_id": tenant_id,
                "principal": auth.scope.principal,
                "last_pipeline_run_ts": None,
                "warnings": [str(exc)],
            },
            "data": {
                "available_drivers": [],
                "primary_driver": None,
                "values": {},
            },
        }

    year: int | None = None
    month: int | None = None
    if period is not None:
        from ..adapter.pipeline_output import parse_period

        try:
            year, month = parse_period(period)
        except ValueError as exc:
            raise BWAError(str(exc)) from exc

    # Entity whitelist via scope
    scope_entities = auth.scope.entities
    requested_entity = entity

    selected_drivers = [driver] if driver else list((drivers.get("drivers") or {}).keys())

    out_values: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []
    for drv_id in selected_drivers:
        drv = (drivers.get("drivers") or {}).get(drv_id)
        if drv is None:
            warnings.append(f"Driver {drv_id!r} ist in drivers.json nicht definiert.")
            continue
        actuals = drv.get("actual") or {}
        plans = drv.get("plan") or {}
        forecasts = drv.get("forecast") or {}
        per_entity: dict[str, dict[str, Any]] = {}
        for ent in sorted(set(actuals.keys()) | set(plans.keys()) | set(forecasts.keys())):
            if requested_entity is not None and ent != requested_entity:
                continue
            if scope_entities != "*" and ent not in scope_entities:
                # Honour scope: drop entities not allowed
                continue
            per_entity[ent] = {
                "actual": _filter_period(actuals.get(ent) or {}, year, month),
                "plan": _filter_period(plans.get(ent) or {}, year, month),
                "forecast": _filter_period(forecasts.get(ent) or {}, year, month),
            }
        out_values[drv_id] = {
            "label": drv.get("label"),
            "unit": drv.get("unit"),
            "source": drv.get("source"),
            "values_per_entity": per_entity,
        }

    data = {
        "primary_driver": drivers.get("primary_driver"),
        "available_drivers": list((drivers.get("drivers") or {}).keys()),
        "period_filter": period,
        "entity_filter": requested_entity,
        "driver_filter": driver,
        "values": out_values,
    }
    envelope = {
        "_context": {
            "tenant_id": tenant_id,
            "principal": auth.scope.principal,
            "last_pipeline_run_ts": None,
            "warnings": warnings,
        },
        "data": data,
    }
    return envelope
