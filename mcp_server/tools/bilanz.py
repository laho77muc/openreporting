"""get_bilanz — Balance Sheet for one entity at a point-in-time.

Args:
  entity   : entity id or "consolidated"/"GRP".
  period   : "YYYY-MM" (stock as of end of that month) or "YYYY"
             (stock at end of the latest IST month of that year).

Returns:
  data = {entity, period, as_of_period, aktiva{positions}, passiva{positions},
          sums: {aktiva_total, passiva_total, running_result_ytd,
                 bilanz_differenz}, watchdog_status}

Watchdog: Bilanz-Differenz = Σ Aktiva − (Σ Passiva + Jahresergebnis lfd.).
  Expected ≈ 0; values > tolerance flagged in `warnings` and
  `watchdog_status`.

The running result (lfd. Jahresergebnis) is computed from monthly EBT sums
unless conventions.balance_sheet.bs_running_result_in_ek is true — then it's
already in the EK figure and we don't add it again.
"""

from __future__ import annotations

from typing import Any

from ..adapter.pipeline_output import (
    MonthlyData,
    PipelineDataError,
    build_position_meta,
    load_monthly,
    parse_period,
    signed_value,
)
from ..adapter.tenant_context import _load_tenant_json
from ..auth import AuthContext
from ..config import Settings
from .bwa import BWAError, _resolve_entity, _validate_scope

_BILANZ_TOLERANCE_EUR = 1.0


def _ebt_for_month(m: MonthlyData, pos_meta: dict) -> float:
    """Compute EBT for one IST month from positions + signs."""
    if m.is_forecast:
        return 0.0  # YTD lfd. result is IST-only
    ebt = 0.0
    for name, payload in m.positions.items():
        meta = pos_meta.get(name)
        if meta is None or meta.kind != "guv":
            continue
        ebt += signed_value(float(payload.get("value_eur", 0.0)), meta.sign)
    return ebt


def _bs_stocks(m: MonthlyData, pos_meta: dict) -> dict[str, dict[str, float]]:
    """Return {'aktiva': {...}, 'passiva': {...}} with signed stock values.

    BS sign convention: aktiva positions are positive (debit-side, sign-debit
    means positive stock on aktiva); passiva positions are positive (credit-
    side on passiva). We display all as positive numbers for the user; the
    raw value_eur from pipeline is already in display form.
    """
    aktiva: dict[str, float] = {}
    passiva: dict[str, float] = {}
    for name, payload in m.positions.items():
        meta = pos_meta.get(name)
        if meta is None or meta.kind != "bs":
            continue
        raw = float(payload.get("value_eur", 0.0))
        bucket = aktiva if meta.side == "aktiva" else passiva
        bucket[name] = bucket.get(name, 0.0) + raw
    return {"aktiva": aktiva, "passiva": passiva}


def get_bilanz(
    settings: Settings,
    auth: AuthContext,
    *,
    entity: str,
    period: str,
) -> dict[str, Any]:
    tenant_id = auth.scope.tenant_id
    tenant_json = _load_tenant_json(settings, tenant_id)
    pos_meta = build_position_meta(tenant_json)

    resolved_entity = _resolve_entity(entity, tenant_json)
    _validate_scope(auth, resolved_entity)

    try:
        year, month = parse_period(period)
    except ValueError as exc:
        raise BWAError(str(exc)) from exc

    # Determine the "as-of" month:
    # - explicit month: that month's BS
    # - bare year: the latest IST month of that year (BS is point-in-time)
    if month is not None:
        as_of_month = month
        as_of_period = f"{year:04d}-{month:02d}"
        target = load_monthly(settings, tenant_id, resolved_entity, year, month)
        if target is None:
            raise BWAError(f"No pipeline output for {resolved_entity} {as_of_period}", status=404)
        ist_months_in_year = [target] if not target.is_forecast else []
    else:
        # YTD BS = end-of-last-IST-month in the year
        ist_months_in_year = []
        last_ist_month = None
        for y, mm in settings.list_guv_periods(tenant_id, resolved_entity):
            if y != year:
                continue
            try:
                m_data = load_monthly(settings, tenant_id, resolved_entity, y, mm)
            except PipelineDataError as exc:
                raise BWAError(f"Pipeline output corrupt: {exc}", status=500) from exc
            if m_data is not None and not m_data.is_forecast:
                ist_months_in_year.append(m_data)
                last_ist_month = mm
        if last_ist_month is None:
            raise BWAError(f"No IST month found for {resolved_entity} year={year}", status=404)
        as_of_month = last_ist_month
        as_of_period = f"{year:04d}-{last_ist_month:02d}"
        target = next(m for m in ist_months_in_year if m.month == last_ist_month)

    stocks = _bs_stocks(target, pos_meta)
    aktiva = stocks["aktiva"]
    passiva = stocks["passiva"]

    # Compute YTD lfd. Jahresergebnis from all IST months ≤ as_of_month
    # (only when the EK row does NOT already include it).
    bs_running_in_ek = bool(
        (tenant_json.get("conventions") or {})
        .get("balance_sheet", {})
        .get("bs_running_result_in_ek", False)
    )

    if not bs_running_in_ek:
        # If we only loaded the explicit-month target, we need to also load
        # months 1..as_of_month-1 for cumulative EBT.
        if month is not None:
            cumulative_months = []
            for y, mm in settings.list_guv_periods(tenant_id, resolved_entity):
                if y == year and mm <= as_of_month:
                    md = load_monthly(settings, tenant_id, resolved_entity, y, mm)
                    if md is not None and not md.is_forecast:
                        cumulative_months.append(md)
        else:
            cumulative_months = ist_months_in_year
        running_ytd = sum(_ebt_for_month(m, pos_meta) for m in cumulative_months)
    else:
        running_ytd = 0.0  # Already in EK

    aktiva_total = sum(aktiva.values())
    passiva_total = sum(passiva.values())
    bilanz_diff = aktiva_total - (passiva_total + running_ytd)

    warnings: list[str] = []
    watchdog_status = "ok"
    if abs(bilanz_diff) > _BILANZ_TOLERANCE_EUR:
        watchdog_status = "drift"
        warnings.append(
            f"Bilanz-Differenz {bilanz_diff:+.2f} € überschreitet Toleranz "
            f"{_BILANZ_TOLERANCE_EUR:.2f} €. Mögliche Ursachen: "
            "unmappte Konten, ILV-Asymmetrie (bei GRP), oder EK enthält "
            "bereits lfd. Ergebnis (Flag bs_running_result_in_ek prüfen)."
        )

    data = {
        "entity": resolved_entity,
        "entity_requested": entity,
        "period": period,
        "as_of_period": as_of_period,
        "aktiva": {k: round(v, 2) for k, v in aktiva.items()},
        "passiva": {k: round(v, 2) for k, v in passiva.items()},
        "sums": {
            "aktiva_total_eur": round(aktiva_total, 2),
            "passiva_total_eur": round(passiva_total, 2),
            "running_result_ytd_eur": round(running_ytd, 2),
            "bilanz_differenz_eur": round(bilanz_diff, 2),
            "bs_running_result_in_ek": bs_running_in_ek,
        },
        "watchdog_status": watchdog_status,
    }

    envelope = {
        "_context": {
            "tenant_id": tenant_id,
            "principal": auth.scope.principal,
            "last_pipeline_run_ts": target.generated_at,
            "warnings": warnings,
        },
        "data": data,
    }
    return envelope
