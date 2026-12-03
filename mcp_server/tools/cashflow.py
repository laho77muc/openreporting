"""get_cashflow — Indirect cashflow for an entity, YTD scope.

Args:
  entity   : entity id or "consolidated"/"GRP".
  period   : "YYYY" for YTD (recommended) or "YYYY-MM" for YTD-through-month.
             Single-month delta CF is not supported in v1 — request consecutive
             YTDs and subtract client-side if needed.

Method: indirect cashflow.
  Operative CF   = EBT_ytd + Abschreibungen_ytd + Δ working-capital
                   (Δ receivables − Δ payables − Δ other operating items;
                   credit side gets opposite sign)
  Investitions CF = −Δ Anlagevermögen − Δ Finanzanlagen + Abschreibungen_ytd
  Finanzierungs CF = Δ Eigenkapital_(ex_lfd) + Δ Darlehen + Δ Verb-verb-Unt
                     − Δ Darlehen-an-VU
  Total CF        = Op + Inv + Fin
  Liquidität_actual = Kasse_close − Kasse_open
  Drift = Liquidität_actual − Total CF
    (Sub-Cent OK; meaningful drift → flagged in warnings)

Categorization follows build_dashboard.py finK/invK split:
  FIN_IDS = {eigenkapital, darlehen, verbVerbUnt, darlehenAnVU, forschungszulage,
             konsDiffIc}
  INV_IDS = {anlage, finanzanlagen}      (+ depreciation flow-through)
  Everything else BS goes into OP (working capital).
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
from .bilanz import _ebt_for_month
from .bwa import BWAError, _resolve_entity, _validate_scope

_CF_DRIFT_TOLERANCE_EUR = 1.0

# Classification by tenant.json position-id
_FIN_IDS = {
    "eigenkapital",
    "darlehen",
    "verbVerbUnt",
    "darlehenAnVU",
    "forschungszulage",
    # Nur GRP: Rest der Intercompany-Eliminierung (wie bsKonsDiff im Dashboard)
    "konsDiffIc",
}
_INV_IDS = {"anlage", "finanzanlagen"}
_LIQUID_IDS = {"kasse"}  # excluded from CF deltas; serves as drift reference


def _delta_by_id(
    opening_bs: dict[str, float],
    closing: MonthlyData,
    pos_meta: dict,
) -> dict[str, float]:
    """Compute Δ stock per position id (closing - opening). Includes only BS
    positions defined in tenant.json; pipeline-only positions are skipped."""
    # closing is name-keyed; opening_bs is also name-keyed (pipeline writes
    # opening_bs by display name like 'Kassenbestand / Bankguthaben').
    deltas: dict[str, float] = {}
    for name, payload in closing.positions.items():
        meta = pos_meta.get(name)
        if meta is None or meta.kind != "bs":
            continue
        close_v = float(payload.get("value_eur", 0.0))
        open_v = float(opening_bs.get(name, 0.0))
        deltas[meta.id] = round(close_v - open_v, 2)
    # also catch positions present in opening but not closing (deleted-row case)
    for name, open_v in opening_bs.items():
        meta = pos_meta.get(name)
        if meta is None or meta.kind != "bs" or meta.id in deltas:
            continue
        deltas[meta.id] = round(-float(open_v), 2)
    return deltas


def _abschreibungen_ytd(months: list[MonthlyData], pos_meta: dict) -> float:
    """Sum 'depreciation'-category positions across IST months as positive €."""
    total = 0.0
    for m in months:
        if m.is_forecast:
            continue
        for name, payload in m.positions.items():
            meta = pos_meta.get(name)
            if meta is None or meta.category != "depreciation":
                continue
            total += float(payload.get("value_eur", 0.0))
    return total


def get_cashflow(
    settings: Settings,
    auth: AuthContext,
    *,
    entity: str,
    period: str,
) -> dict[str, Any]:
    tenant_id = auth.scope.tenant_id
    tenant_json = _load_tenant_json(settings, tenant_id)
    pos_meta = build_position_meta(tenant_json)
    name_by_id = {m.id: m.name for m in pos_meta.values() if m.kind == "bs"}

    resolved_entity = _resolve_entity(entity, tenant_json)
    _validate_scope(auth, resolved_entity)

    try:
        year, month = parse_period(period)
    except ValueError as exc:
        raise BWAError(str(exc)) from exc

    # Load all IST months up to and including the target.
    ist_months: list[MonthlyData] = []
    for y, mm in settings.list_guv_periods(tenant_id, resolved_entity):
        if y != year:
            continue
        if month is not None and mm > month:
            continue
        try:
            md = load_monthly(settings, tenant_id, resolved_entity, y, mm)
        except PipelineDataError as exc:
            raise BWAError(f"Pipeline output corrupt: {exc}", status=500) from exc
        if md is not None and not md.is_forecast:
            ist_months.append(md)
    if not ist_months:
        raise BWAError(f"No IST months found for {resolved_entity} {period!r}", status=404)

    ist_months.sort(key=lambda m: (m.year, m.month))

    # Opening BS comes from the January file (or first available month's opening_bs).
    jan = next((m for m in ist_months if m.month == 1), ist_months[0])
    opening_bs = dict(jan.opening_bs)
    closing = ist_months[-1]
    as_of_period = closing.period

    deltas = _delta_by_id(opening_bs, closing, pos_meta)

    ebt_ytd = sum(_ebt_for_month(m, pos_meta) for m in ist_months)
    abschreibungen_ytd = _abschreibungen_ytd(ist_months, pos_meta)

    # Δ Working Capital (operative): non-FIN, non-INV, non-LIQUID positions.
    # Sign rules: aktiva side ↑ → cash ↓ (subtract); passiva side ↑ → cash ↑ (add).
    op_delta_total = 0.0
    op_breakdown: dict[str, float] = {}
    inv_breakdown: dict[str, float] = {}
    fin_breakdown: dict[str, float] = {}

    for pid, delta in deltas.items():
        if pid in _LIQUID_IDS:
            continue
        meta = next((m for m in pos_meta.values() if m.id == pid and m.kind == "bs"), None)
        if meta is None:
            continue
        side_sign = -1 if meta.side == "aktiva" else +1  # aktiva ↑ = cash ↓
        cf_value = side_sign * delta
        if pid in _FIN_IDS:
            fin_breakdown[pid] = round(cf_value, 2)
        elif pid in _INV_IDS:
            inv_breakdown[pid] = round(cf_value, 2)
        else:
            op_breakdown[pid] = round(cf_value, 2)
            op_delta_total += cf_value

    operativ_cf = ebt_ytd + abschreibungen_ytd + op_delta_total
    # Anlagevermögen kommt als NETTO-Buchwert aus der SuSa, d.h. die Δ-Position
    # (inv_breakdown[anlage] = −ΔAnlage_netto) enthält die AfA bereits (Buchwert
    # sank um die Abschreibung). Im operativen CF wird die AfA als nicht-zahlungs-
    # wirksam zurückaddiert. Um den Investitions-CF auf die echte Auszahlung
    # (Capex = ΔAnlage_netto + AfA) zu bringen, muss die AfA hier EINMAL
    # abgezogen werden — sonst zählt sie doppelt (+AfA operativ, +AfA versteckt
    # im Netto-Buchwert) und total_cf ist um genau die AfA zu hoch (Drift = −AfA).
    inv_cf = sum(inv_breakdown.values()) - abschreibungen_ytd
    fin_cf = sum(fin_breakdown.values())
    total_cf = operativ_cf + inv_cf + fin_cf

    # Liquidität actual delta
    kasse_open = 0.0
    kasse_close = 0.0
    for name, value in opening_bs.items():
        meta = pos_meta.get(name)
        if meta and meta.id in _LIQUID_IDS:
            kasse_open += float(value)
    for name, payload in closing.positions.items():
        meta = pos_meta.get(name)
        if meta and meta.id in _LIQUID_IDS:
            kasse_close += float(payload.get("value_eur", 0.0))
    liquid_actual = kasse_close - kasse_open
    drift = liquid_actual - total_cf

    warnings: list[str] = []
    drift_status = "ok"
    if abs(drift) > _CF_DRIFT_TOLERANCE_EUR:
        drift_status = "drift"
        warnings.append(
            f"CF-Drift {drift:+.2f} € (actual ΔKasse vs. modellierter CF). "
            "Ursachen meist: nicht-erfasste BS-Positionen, ILV-Asymmetrie (GRP), "
            "oder unmappte Konten."
        )

    def _label(pid: str) -> str:
        return name_by_id.get(pid, pid)

    data = {
        "entity": resolved_entity,
        "entity_requested": entity,
        "period": period,
        "as_of_period": as_of_period,
        "scope": "ytd",
        "operativ_cf_eur": round(operativ_cf, 2),
        "investitions_cf_eur": round(inv_cf, 2),
        "finanzierungs_cf_eur": round(fin_cf, 2),
        "total_cf_eur": round(total_cf, 2),
        "liquid_open_eur": round(kasse_open, 2),
        "liquid_close_eur": round(kasse_close, 2),
        "liquid_delta_actual_eur": round(liquid_actual, 2),
        "drift_eur": round(drift, 2),
        "drift_status": drift_status,
        "breakdown": {
            "ebt_ytd_eur": round(ebt_ytd, 2),
            "abschreibungen_ytd_eur": round(abschreibungen_ytd, 2),
            "working_capital_delta_eur": round(op_delta_total, 2),
            "operativ_positions": {_label(k): v for k, v in op_breakdown.items()},
            "investitions_positions": {_label(k): v for k, v in inv_breakdown.items()},
            "finanzierungs_positions": {_label(k): v for k, v in fin_breakdown.items()},
        },
        "used_months": [m.period for m in ist_months],
    }

    envelope = {
        "_context": {
            "tenant_id": tenant_id,
            "principal": auth.scope.principal,
            "last_pipeline_run_ts": closing.generated_at,
            "warnings": warnings,
        },
        "data": data,
    }
    return envelope
