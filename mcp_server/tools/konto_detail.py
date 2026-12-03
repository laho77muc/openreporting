"""get_konto_detail — Saldo + Monatsbewegung für ein Konto/Entity/Periode.

Liest die per-Konto-Granularität direkt aus pipeline-Output positions.accounts[]
heraus. Da SKR03 Sub-Konten verwendet (Format "XXXX YY"), akzeptiert das Tool
sowohl exakte Treffer ("4400 00") als auch das Hauptkonto ("4400" → alle Subs).

Args:
  entity   : entity id (consolidated/GRP wird abgelehnt — KSt-Detail nur per Entity)
  konto    : Konto-Nummer (mit oder ohne Sub-Suffix)
  period   : "YYYY-MM" (eine Periode) oder "YYYY" (YTD; einzelne Monate werden
             aufgeschlüsselt)
  with_kst : optional — bei Personalkonten (6000-6199) personal_by_kst aus
             reporting_validation.json beilegen
"""

from __future__ import annotations

from typing import Any

from ..adapter.pipeline_output import (
    MonthlyData,
    PipelineDataError,
    load_monthly,
    parse_period,
)
from ..auth import AuthContext
from ..config import Settings
from .bwa import BWAError, _resolve_entity, _validate_scope


def _account_matches(account_nr: str, query_nr: str) -> bool:
    """Match query to account number; query without space matches all sub-accounts.

    Examples:
      query "4400 00" matches "4400 00" only.
      query "4400"    matches "4400 00", "4400 01", "4400 02", ...
      query "6000-6199" matches range
    """
    q = query_nr.strip()
    a = account_nr.strip()
    if " " in q:
        return a == q
    # query is bare main number — match exact OR with any sub-suffix
    if " " in a:
        a_main = a.split(None, 1)[0]
        return a_main == q
    return a == q


def _collect_movements(months: list[MonthlyData], konto: str) -> dict[str, Any]:
    """Walk positions.accounts[] across months; return matched-account
    summaries + per-month breakdown."""
    per_month: list[dict[str, Any]] = []
    by_subaccount: dict[str, dict[str, Any]] = {}
    sum_soll = 0.0
    sum_haben = 0.0
    sum_amount = 0.0
    months_with_data = 0

    for m in months:
        month_total_soll = 0.0
        month_total_haben = 0.0
        month_total_amount = 0.0
        month_subs: dict[str, dict[str, float]] = {}

        for position_name, payload in m.positions.items():
            for acc in payload.get("accounts") or []:
                if not _account_matches(str(acc.get("nr", "")), konto):
                    continue
                nr = str(acc.get("nr", ""))
                soll = float(acc.get("period_soll") or 0.0)
                haben = float(acc.get("period_haben") or 0.0)
                amount = float(acc.get("amount_eur") or 0.0)

                month_total_soll += soll
                month_total_haben += haben
                month_total_amount += amount

                month_subs.setdefault(
                    nr, {"period_soll": 0.0, "period_haben": 0.0, "amount_eur": 0.0}
                )
                month_subs[nr]["period_soll"] += soll
                month_subs[nr]["period_haben"] += haben
                month_subs[nr]["amount_eur"] += amount

                # Aggregate across months
                entry = by_subaccount.setdefault(
                    nr,
                    {
                        "nr": nr,
                        "name": acc.get("name"),
                        "mapped_to_position": position_name,
                        "period_soll": 0.0,
                        "period_haben": 0.0,
                        "amount_eur": 0.0,
                    },
                )
                entry["period_soll"] += soll
                entry["period_haben"] += haben
                entry["amount_eur"] += amount

        if month_subs:
            months_with_data += 1
            per_month.append(
                {
                    "period": m.period,
                    "is_forecast": m.is_forecast,
                    "period_soll": round(month_total_soll, 2),
                    "period_haben": round(month_total_haben, 2),
                    "amount_eur": round(month_total_amount, 2),
                    "by_subaccount": {
                        nr: {k: round(v, 2) for k, v in d.items()} for nr, d in month_subs.items()
                    },
                }
            )

        sum_soll += month_total_soll
        sum_haben += month_total_haben
        sum_amount += month_total_amount

    return {
        "by_subaccount": {
            nr: {**{k: round(v, 2) if isinstance(v, int | float) else v for k, v in d.items()}}
            for nr, d in by_subaccount.items()
        },
        "per_month": per_month,
        "totals": {
            "period_soll_eur": round(sum_soll, 2),
            "period_haben_eur": round(sum_haben, 2),
            "amount_eur": round(sum_amount, 2),
        },
        "months_with_data": months_with_data,
    }


def _personal_by_kst_for_months(
    settings: Settings, tenant_id: str, entity: str, months: list[MonthlyData]
) -> dict[str, dict[str, float]] | None:
    """Best-effort: read reporting_validation.json and extract personal_by_kst
    for the periods we already loaded. Returns None if file not found."""
    path = settings.validation_file(tenant_id, entity)
    if path is None:
        return None
    try:
        import json

        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    target_periods = {m.period for m in months}
    out: dict[str, dict[str, float]] = {}
    for p in raw.get("periods", []):
        if p.get("period") in target_periods:
            out[p["period"]] = {
                k: round(float(v), 2) for k, v in (p.get("personal_by_kst") or {}).items()
            }
    return out


def get_konto_detail(
    settings: Settings,
    auth: AuthContext,
    *,
    entity: str,
    konto: str,
    period: str,
    with_kst: bool = False,
) -> dict[str, Any]:
    tenant_id = auth.scope.tenant_id
    resolved_entity = _resolve_entity(entity, {})  # tenant_json not needed for entity resolution
    if resolved_entity == "GRP":
        raise BWAError(
            "get_konto_detail does not support consolidated/GRP — choose a single entity.",
            status=400,
        )
    _validate_scope(auth, resolved_entity)

    try:
        year, month = parse_period(period)
    except ValueError as exc:
        raise BWAError(str(exc)) from exc

    months: list[MonthlyData] = []
    if month is not None:
        m = load_monthly(settings, tenant_id, resolved_entity, year, month)
        if m is None:
            raise BWAError(f"No pipeline output for {resolved_entity} {period}", status=404)
        months = [m]
    else:
        for y, mm in settings.list_guv_periods(tenant_id, resolved_entity):
            if y != year:
                continue
            try:
                md = load_monthly(settings, tenant_id, resolved_entity, y, mm)
            except PipelineDataError as exc:
                raise BWAError(f"Pipeline output corrupt: {exc}", status=500) from exc
            if md is not None:
                months.append(md)
        if not months:
            raise BWAError(f"No pipeline output for {resolved_entity} year={year}", status=404)

    movements = _collect_movements(months, konto)

    kst_breakdown: dict[str, Any] | None = None
    if with_kst:
        # Only meaningful for personnel accounts in SKR03 (6000-6199).
        # We attach personal_by_kst per-month from the validation file when available.
        # The user can match to their konto themselves; we don't filter further.
        kst_breakdown = (
            _personal_by_kst_for_months(settings, tenant_id, resolved_entity, months) or {}
        )

    warnings: list[str] = []
    if movements["months_with_data"] == 0:
        warnings.append(
            f"Konto {konto!r} hat keine Bewegungen in den geladenen Monaten — "
            "Konto-Nr prüfen (SKR03 nutzt Sub-Konten 'XXXX YY'; eine Konto-Hauptnummer "
            "ohne Sub matched alle Subs)."
        )

    data = {
        "entity": resolved_entity,
        "konto_query": konto,
        "period": period,
        "totals": movements["totals"],
        "by_subaccount": movements["by_subaccount"],
        "per_month": movements["per_month"],
        "personal_by_kst": kst_breakdown,
        "kst_breakdown_available": kst_breakdown is not None and bool(kst_breakdown),
    }

    last_ts = months[-1].generated_at if months else None
    envelope = {
        "_context": {
            "tenant_id": tenant_id,
            "principal": auth.scope.principal,
            "last_pipeline_run_ts": last_ts,
            "warnings": warnings,
        },
        "data": data,
    }
    return envelope
