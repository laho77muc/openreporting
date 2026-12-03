"""get_personalplanung — Personalplanung aus Pexcom, je Mitarbeiter und Monat.

Liest ausschließlich die Live-Daten `/data/<tid>/pexcom/current.json`. Der
Snapshot `staff.json` ist bewusst kein Fallback: er kann Dummy-Daten enthalten,
und erfundene Gehälter wären schlimmer als eine klare Fehlermeldung.

Die Monatszahlen rechnen wie die Monatstabelle in Pexcom (Apps/pexcom/index.html,
monthlyBreakdown): (Grundgehalt + Bonus) × FTE ÷ 12, ein Eintrag zählt voll in
jedem Monat, den er berührt, Lohnnebenkosten pauschal über meta.lnk_rate.

Das Tool liefert Einzelgehälter und steht in SENSITIVE_TOOLS: ein Scope mit
tools="*" reicht nicht, es muss ausdrücklich freigeschaltet sein.
"""

from __future__ import annotations

import json
from calendar import monthrange
from datetime import date
from typing import Any

from ..adapter.pipeline_output import parse_period
from ..auth import AuthContext
from ..config import Settings
from .bwa import BWAError, _validate_scope


def _load_pexcom(settings: Settings, tenant_id: str) -> dict[str, Any] | None:
    path = settings.pexcom_file(tenant_id)
    if path is None:
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BWAError(f"pexcom/current.json nicht lesbar: {exc}", status=500) from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("staff"), list):
        raise BWAError("pexcom/current.json hat kein gültiges Schema.", status=500)
    return raw


def _salary_year_eur(entry: dict[str, Any]) -> float:
    base = entry.get("base_salary_k") or 0.0
    bonus = entry.get("bonus_k") or 0.0
    return (base + bonus) * (entry.get("fte") or 0.0) * 1000


def _overlaps(entry: dict[str, Any], first: str, last: str) -> bool:
    start = entry.get("start_date")
    if not start:
        return False
    return start <= last and (entry.get("end_date") or "9999-12-31") >= first


def _month_row(month: str, entries: list[dict[str, Any]], lnk_rate: float) -> dict[str, Any]:
    year, mon = (int(p) for p in month.split("-"))
    first = f"{month}-01"
    last = f"{month}-{monthrange(year, mon)[1]:02d}"
    active = [e for e in entries if _overlaps(e, first, last)]

    def totals(group: list[dict[str, Any]]) -> dict[str, Any]:
        salary = sum(_salary_year_eur(e) for e in group) / 12
        return {
            "headcount": len({e.get("id") for e in group}),
            "fte": round(sum(e.get("fte") or 0.0 for e in group), 2),
            "salary_eur": round(salary, 2),
            "lnk_eur": round(salary * lnk_rate, 2),
            "total_eur": round(salary * (1 + lnk_rate), 2),
        }

    scenario = [e for e in active if e.get("is_scenario")]
    by_entity = {
        ent: totals([e for e in active if e.get("entity") == ent])
        for ent in sorted({str(e.get("entity")) for e in active})
    }
    return {
        "month": month,
        **totals(active),
        "davon_szenario_total_eur": totals(scenario)["total_eur"],
        "by_entity": by_entity,
    }


def get_personalplanung(
    settings: Settings,
    auth: AuthContext,
    *,
    entity: str | None = None,
    period: str | None = None,
) -> dict[str, Any]:
    tenant_id = auth.scope.tenant_id

    if entity in {"consolidated", "GRP", "grp"}:
        _validate_scope(auth, "GRP")
        entity = None
    elif entity is not None:
        _validate_scope(auth, entity)

    try:
        year, month = parse_period(period or str(date.today().year))
    except ValueError as exc:
        raise BWAError(str(exc)) from exc

    warnings: list[str] = []
    pexcom = _load_pexcom(settings, tenant_id)
    if pexcom is None:
        warnings.append("Für diesen Mandanten liegt keine Personalplanung in Pexcom vor.")
        pexcom = {"meta": {}, "staff": []}

    scope_entities = auth.scope.entities
    entries = [
        e
        for e in pexcom["staff"]
        if isinstance(e, dict)
        and (entity is None or e.get("entity") == entity)
        and (scope_entities == "*" or e.get("entity") in scope_entities)
    ]
    if entity is not None and not entries:
        warnings.append(f"Keine Einträge für Entity {entity!r}.")

    meta = pexcom.get("meta") or {}
    lnk_rate = float(meta.get("lnk_rate") or 0.0)
    months = [f"{year:04d}-{m:02d}" for m in ([month] if month else range(1, 13))]
    first = f"{months[0]}-01"
    last_month = int(months[-1][-2:])
    last = f"{months[-1]}-{monthrange(year, last_month)[1]:02d}"

    employees = [
        {
            "id": e.get("id"),
            "name": e.get("name"),
            "role": e.get("role"),
            "entity": e.get("entity"),
            "start_date": e.get("start_date"),
            "end_date": e.get("end_date"),
            "fte": e.get("fte"),
            "base_salary_k": e.get("base_salary_k"),
            "bonus_k": e.get("bonus_k"),
            "allocation": e.get("allocation"),
            "is_scenario": bool(e.get("is_scenario")),
            "salary_year_eur": round(_salary_year_eur(e), 2),
            "total_month_eur": round(_salary_year_eur(e) / 12 * (1 + lnk_rate), 2),
        }
        for e in sorted(entries, key=lambda x: (str(x.get("name")), str(x.get("start_date"))))
        if _overlaps(e, first, last)
    ]

    return {
        "_context": {
            "tenant_id": tenant_id,
            "principal": auth.scope.principal,
            "last_pipeline_run_ts": None,
            "warnings": warnings,
        },
        "data": {
            "entity_filter": entity,
            "period_filter": period or str(year),
            "lnk_rate": lnk_rate,
            "data_exported": meta.get("exported"),
            "months": [_month_row(m, entries, lnk_rate) for m in months],
            "employees": employees,
        },
    }
