"""get_bwa — BWA (P&L) for one entity and period.

Args:
  entity   : entity id (e.g. "ZEN", "PGH") or "consolidated"
             (maps to "GRP" if pipeline produces consolidated output there).
  period   : "YYYY-MM" for a single month, or "YYYY" for YTD.
  mode     : "ist" | "plan" | "fc" (default "ist").

Returns the standard `{_context, data}` envelope. `data` has:
  entity, period, mode, summary{ebitda, ebt, total_ertraege, total_aufwendungen},
  positions[category][position_name] = signed value (€).

Sign convention: P&L positive = positive impact on EBT (Erlöse +, Aufwand −).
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

# Categories tagged as GuV in tenant.json (vs balance_sheet)
_GUV_CATEGORIES = {
    "revenue",
    "ilv_revenue",
    "other_income",
    "opex",
    "personnel",
    "depreciation",
    "ilv_expense",
    "material",
    "financial",
}


class BWAError(Exception):
    """User-facing BWA-tool error with HTTP-equivalent status."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _resolve_entity(entity: str, tenant_json: dict) -> str:
    """Map 'consolidated' to the GRP entity if available; else accept as-is."""
    if entity in {"consolidated", "GRP", "grp"}:
        # GRP is the convention for consolidated outputs.
        # Other tenants may not have GRP; for now assume it.
        return "GRP"
    return entity


def _validate_scope(auth: AuthContext, entity: str) -> None:
    if entity == "GRP" and not auth.scope.consolidated:
        raise BWAError(
            f"Consolidated view (GRP) not in your scope; principal={auth.scope.principal}",
            status=403,
        )
    if not auth.scope.entity_allowed(entity if entity != "GRP" else "consolidated"):
        # entity_allowed treats "consolidated" specially; for GRP we already
        # checked above, so for any other entity require explicit allow.
        if entity != "GRP" and not auth.scope.entity_allowed(entity):
            raise BWAError(
                f"Entity {entity!r} not in your scope; principal={auth.scope.principal}",
                status=403,
            )


def _aggregate(
    months: list[MonthlyData], mode: str, pos_meta: dict, with_accounts: bool = False
) -> dict[str, Any]:
    """Sum monthly rows into a single result. Returns positions-by-category +
    summary fields. Filters rows by mode.

    When with_accounts is True, also returns accounts_by_position: per position
    name the contributing SuSa/DATEV accounts (nr, name, amount summed across
    months). Only available for ist/fc (plan_positions carry no accounts)."""
    by_cat: dict[str, dict[str, float]] = {}
    # position name → konto-nr → {name, amount_eur}
    accounts_by_position: dict[str, dict[str, dict[str, Any]]] = {}
    ebt = 0.0
    ebitda = 0.0
    total_ertraege = 0.0
    total_aufwendungen = 0.0
    used_months: list[str] = []
    warnings: list[str] = []
    abschreibungen_total = 0.0
    financial_net = 0.0

    for m in months:
        # mode filter
        if mode == "ist":
            if m.is_forecast:
                warnings.append(f"{m.period}: forecast row excluded from IST aggregate")
                continue
            raw = m.positions
        elif mode == "fc":
            if not m.is_forecast:
                warnings.append(f"{m.period}: not a forecast row, excluded from FC aggregate")
                continue
            raw = m.positions
        elif mode == "plan":
            if not m.has_plan_delta:
                warnings.append(f"{m.period}: no plan_positions, excluded from PLAN aggregate")
                continue
            # plan_positions has the same shape as positions ({name: {value_eur, ...}}),
            # but lacks accounts. Pass through directly.
            raw = m.plan_positions
        else:
            raise BWAError(f"Unknown mode {mode!r}; expected ist|plan|fc")

        used_months.append(m.period)

        for name, payload in raw.items():
            meta = pos_meta.get(name)
            if meta is None or meta.kind != "guv":
                continue  # BS positions handled by get_bilanz
            value_raw = float(payload.get("value_eur", 0.0))
            value = signed_value(value_raw, meta.sign)
            category = meta.category or "uncategorized"

            by_cat.setdefault(category, {})
            by_cat[category][name] = by_cat[category].get(name, 0.0) + value

            # Per-account drill-down (SuSa/DATEV Kontonummern). plan_positions
            # have no accounts; only ist/fc carry them.
            if with_accounts:
                for acc in payload.get("accounts") or []:
                    nr = str(acc.get("nr", "")).strip()
                    if not nr:
                        continue
                    amt = float(acc.get("amount_eur") or 0.0)
                    slot = accounts_by_position.setdefault(name, {})
                    entry = slot.setdefault(nr, {"name": acc.get("name"), "amount_eur": 0.0})
                    entry["amount_eur"] += amt

            ebt += value
            if category == "depreciation":
                abschreibungen_total += value
            if category == "financial":
                financial_net += value
            else:
                # EBITDA excludes depreciation + financial
                if category != "depreciation":
                    ebitda += value if category != "financial" else 0

            if meta.sign == "credit":
                total_ertraege += value_raw
            else:
                total_aufwendungen += value_raw

    # EBITDA: revenue + ilv_revenue + other_income − (opex + personnel + ilv_expense + material)
    #   i.e. EBT − depreciation − financial
    ebitda = ebt - abschreibungen_total - financial_net

    # Project account drill-down into sorted lists per position (by |amount| desc).
    accounts_out: dict[str, list[dict[str, Any]]] = {}
    if with_accounts:
        for pos_name, by_nr in accounts_by_position.items():
            rows = [
                {"konto": nr, "name": e["name"], "amount_eur": round(e["amount_eur"], 2)}
                for nr, e in by_nr.items()
            ]
            rows.sort(key=lambda r: abs(r["amount_eur"]), reverse=True)
            accounts_out[pos_name] = rows

    result = {
        "summary": {
            "ebt_eur": round(ebt, 2),
            "ebitda_eur": round(ebitda, 2),
            "total_ertraege_eur": round(total_ertraege, 2),
            "total_aufwendungen_eur": round(total_aufwendungen, 2),
        },
        "positions": {cat: {k: round(v, 2) for k, v in d.items()} for cat, d in by_cat.items()},
        "used_months": used_months,
        "warnings": warnings,
    }
    if with_accounts:
        result["accounts_by_position"] = accounts_out
        if mode == "plan":
            warnings.append(
                "with_accounts: Plan-Daten haben keine Konten-Aufschlüsselung "
                "(nur Positions-Summen verfügbar)."
            )
    return result


def get_bwa(
    settings: Settings,
    auth: AuthContext,
    *,
    entity: str,
    period: str,
    mode: str = "ist",
    with_accounts: bool = False,
) -> dict[str, Any]:
    if mode not in {"ist", "plan", "fc"}:
        raise BWAError(f"mode must be one of ist|plan|fc; got {mode!r}")

    tenant_id = auth.scope.tenant_id
    tenant_json = _load_tenant_json(settings, tenant_id)
    pos_meta = build_position_meta(tenant_json)

    resolved_entity = _resolve_entity(entity, tenant_json)
    _validate_scope(auth, resolved_entity)

    try:
        year, month = parse_period(period)
    except ValueError as exc:
        raise BWAError(str(exc)) from exc

    # Collect monthly files
    months: list[MonthlyData] = []
    if month is not None:
        m = load_monthly(settings, tenant_id, resolved_entity, year, month)
        if m is None:
            raise BWAError(
                f"No pipeline output for entity={resolved_entity!r} period={period!r}",
                status=404,
            )
        months = [m]
    else:
        for y, mm in settings.list_guv_periods(tenant_id, resolved_entity):
            if y != year:
                continue
            try:
                m = load_monthly(settings, tenant_id, resolved_entity, y, mm)
            except PipelineDataError as exc:
                raise BWAError(f"Pipeline output corrupt: {exc}", status=500) from exc
            if m is not None:
                months.append(m)
        if not months:
            raise BWAError(
                f"No pipeline output found for entity={resolved_entity!r} year={year}",
                status=404,
            )

    agg = _aggregate(months, mode, pos_meta, with_accounts=with_accounts)

    data = {
        "entity": resolved_entity,
        "entity_requested": entity,
        "period": period,
        "mode": mode,
        "summary": agg["summary"],
        "positions": agg["positions"],
        "used_months": agg["used_months"],
    }
    if with_accounts:
        data["accounts_by_position"] = agg.get("accounts_by_position", {})

    envelope = {
        "_context": {
            "tenant_id": tenant_id,
            "principal": auth.scope.principal,
            "last_pipeline_run_ts": months[0].generated_at if months else None,
            "warnings": agg["warnings"],
        },
        "data": data,
    }
    return envelope
