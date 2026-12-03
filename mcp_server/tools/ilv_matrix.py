"""get_ilv_matrix — Intercompany-Matrix mit Symmetrie-Check.

Liest ILV-Erlöse (am Holding) und ILV-Aufwand (an den Töchtern) aus dem
pipeline-Output und prüft Position-by-Position-Symmetrie.

Args:
  period   : "YYYY-MM" oder "YYYY" (YTD)

Returns: pro ILV-Säule (Verwaltung/Software/Bes.Leistungen/Mgmt-Umlage)
  - erloes_at_holder   : Erlöse beim Holding-Entity
  - aufwand_by_receiver: Aufwand pro Tochter-Entity
  - aufwand_total      : Σ Tochter-Aufwand
  - symmetrie_diff     : erloes − aufwand_total (sollte ≈ 0)
  - symmetrie_status   : 'ok' | 'asymmetric'

Voraussetzung: Konsolidierte Sicht — Scope.consolidated_allowed muss true sein
(weil wir Daten ALLER Entities aggregieren).
"""

from __future__ import annotations

from typing import Any

from ..adapter.pipeline_output import (
    MonthlyData,
    PipelineDataError,
    build_position_meta,
    load_monthly,
    parse_period,
)
from ..adapter.tenant_context import _load_tenant_json
from ..auth import AuthContext
from ..config import Settings
from .bwa import BWAError

_ILV_TOLERANCE_EUR = 1.0


def _load_period_months(
    settings: Settings, tenant_id: str, entity: str, year: int, month: int | None
) -> list[MonthlyData]:
    out: list[MonthlyData] = []
    if month is not None:
        m = load_monthly(settings, tenant_id, entity, year, month)
        if m is not None:
            out.append(m)
        return out
    for y, mm in settings.list_guv_periods(tenant_id, entity):
        if y != year:
            continue
        try:
            md = load_monthly(settings, tenant_id, entity, y, mm)
        except PipelineDataError:
            continue
        if md is not None and not md.is_forecast:
            out.append(md)
    return out


def get_ilv_matrix(
    settings: Settings,
    auth: AuthContext,
    *,
    period: str,
) -> dict[str, Any]:
    if not auth.scope.consolidated:
        raise BWAError(
            "get_ilv_matrix requires consolidated_allowed in your scope.",
            status=403,
        )

    tenant_id = auth.scope.tenant_id
    tenant_json = _load_tenant_json(settings, tenant_id)
    pos_meta = build_position_meta(tenant_json)

    # ILV-Verfügbarkeit: features.ilv (kanonisches Flag) ODER
    # conventions.struktur.ilv / conventions.ilv.enabled. Single-Entity-Tenants
    # (z.B. ohne Holding) haben features.ilv=false → klare "nicht anwendbar"-Meldung
    # statt leerer Null-Matrix.
    features = tenant_json.get("features") or {}
    conv = tenant_json.get("conventions") or {}
    ilv_conv = conv.get("ilv") or {}
    struktur = conv.get("struktur") or {}
    ilv_enabled = (
        features.get("ilv", True) and struktur.get("ilv", True) and ilv_conv.get("enabled", True)
    )
    if not ilv_enabled:
        raise BWAError(
            "ILV ist für diesen Tenant nicht anwendbar (Einzelgesellschaft / "
            "keine Intercompany-Leistungen). Es gibt keine ILV-Matrix.",
            status=400,
        )
    holder = ilv_conv.get("holder") or tenant_json.get("consolidation", {}).get("root_entity")

    try:
        year, month = parse_period(period)
    except ValueError as exc:
        raise BWAError(str(exc)) from exc

    entities = [e["id"] for e in tenant_json.get("entities") or [] if e.get("id")]
    if holder is None and entities:
        holder = entities[0]

    # Pull ILV positions: 'ilv_revenue' = at holder, 'ilv_expense' = at receivers.
    # We collect by position-NAME (the matching key across entities should be the
    # same when conventions are aligned), then check symmetry by name.

    erloes_at_holder: dict[str, float] = {}  # ilv-pillar name → € (signed credit)
    aufwand_by_entity: dict[str, dict[str, float]] = {}  # entity → {pillar name → €}
    used_holder_periods: list[str] = []
    last_run_ts: str | None = None  # latest generated_at across all loaded months

    for ent in entities:
        months = _load_period_months(settings, tenant_id, ent, year, month)
        if not months:
            continue

        for m in months:
            if m.generated_at and (last_run_ts is None or m.generated_at > last_run_ts):
                last_run_ts = m.generated_at
            for name, payload in m.positions.items():
                meta = pos_meta.get(name)
                if meta is None or meta.kind != "guv":
                    continue
                raw = float(payload.get("value_eur", 0.0))
                if meta.category == "ilv_revenue":
                    if ent != holder:
                        # ILV-Erlöse sind per Konvention nur am holder; sonst Warning später.
                        continue
                    erloes_at_holder[name] = erloes_at_holder.get(name, 0.0) + raw
                elif meta.category == "ilv_expense":
                    aufwand_by_entity.setdefault(ent, {})
                    aufwand_by_entity[ent][name] = aufwand_by_entity[ent].get(name, 0.0) + raw

            if ent == holder:
                used_holder_periods.append(m.period)

    # Säulen-Matrix bauen. Mapping erloes ↔ aufwand per Konvention:
    # 'ILV Verwaltung' ↔ 'ILV Aufwand Verwaltung'
    # 'ILV Software' ↔ 'ILV Aufwand Software'
    # 'ILV Bes. Leistungen' ↔ 'ILV Aufwand Bes. Leistungen'
    # 'ILV Mgmt-Umlage' ↔ 'ILV Aufwand Mgmt-Umlage' (administrative Weiterberechnung, kein externer Umsatz)
    pillars: list[dict[str, Any]] = []
    all_erloes_names = set(erloes_at_holder.keys())
    # Map erloes name → expected aufwand name by stripping/inserting 'Aufwand'
    pillar_map = {
        "ILV Verwaltung": "ILV Aufwand Verwaltung",
        "ILV Software": "ILV Aufwand Software",
        "ILV Bes. Leistungen": "ILV Aufwand Bes. Leistungen",
        "ILV Mgmt-Umlage": "ILV Aufwand Mgmt-Umlage",
    }
    matrix_total_erloes = 0.0
    matrix_total_aufwand = 0.0
    pillars_asymmetric = 0

    for erloes_name, aufwand_name in pillar_map.items():
        e_val = round(erloes_at_holder.get(erloes_name, 0.0), 2)
        aufwand_by_recv = {
            ent: round(d.get(aufwand_name, 0.0), 2) for ent, d in aufwand_by_entity.items()
        }
        # Drop empty receivers
        aufwand_by_recv = {ent: v for ent, v in aufwand_by_recv.items() if v != 0.0}
        a_total = round(sum(aufwand_by_recv.values()), 2)
        diff = round(e_val - a_total, 2)
        status = "ok" if abs(diff) <= _ILV_TOLERANCE_EUR else "asymmetric"
        if status == "asymmetric":
            pillars_asymmetric += 1
        pillars.append(
            {
                "pillar": erloes_name.replace("ILV ", ""),
                "erloes_position": erloes_name,
                "aufwand_position": aufwand_name,
                "erloes_at_holder_eur": e_val,
                "aufwand_by_receiver_eur": aufwand_by_recv,
                "aufwand_total_eur": a_total,
                "symmetrie_diff_eur": diff,
                "symmetrie_status": status,
            }
        )
        matrix_total_erloes += e_val
        matrix_total_aufwand += a_total
        all_erloes_names.discard(erloes_name)

    # Catch ILV-Erlös-Positionen, die nicht zur Konvention passen
    extra_warnings: list[str] = []
    for unmapped in sorted(all_erloes_names):
        v = round(erloes_at_holder[unmapped], 2)
        extra_warnings.append(
            f"ILV-Erlös-Position {unmapped!r} (€ {v:+,.2f}) ist im pillar_map nicht erfasst."
        )

    matrix_diff = round(matrix_total_erloes - matrix_total_aufwand, 2)
    matrix_status = "ok" if abs(matrix_diff) <= _ILV_TOLERANCE_EUR else "asymmetric"

    warnings: list[str] = list(extra_warnings)
    if matrix_status == "asymmetric":
        warnings.append(
            f"ILV-Matrix asymmetrisch: gesamt Diff {matrix_diff:+,.2f} €. "
            f"{pillars_asymmetric} Säule(n) betroffen. Mögliche Ursachen: fehlende "
            "Tochter-SuSa, StB-Korrektur ausstehend, oder pillar_map veraltet."
        )

    data = {
        "period": period,
        "holder_entity": holder,
        "pillar_matrix": pillars,
        "matrix_totals": {
            "erloes_total_eur": round(matrix_total_erloes, 2),
            "aufwand_total_eur": round(matrix_total_aufwand, 2),
            "symmetrie_diff_eur": matrix_diff,
            "symmetrie_status": matrix_status,
        },
        "entities_checked": entities,
        "used_holder_periods": used_holder_periods,
    }
    envelope = {
        "_context": {
            "tenant_id": tenant_id,
            "principal": auth.scope.principal,
            "last_pipeline_run_ts": last_run_ts,
            "warnings": warnings,
        },
        "data": data,
    }
    return envelope
