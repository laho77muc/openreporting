"""search_konten — Volltext-Suche über Konto-Nummern + -Bezeichnungen.

Durchsucht die accounts in pipeline-Output positions des Entity über alle
Perioden, gefiltert durch optionalen entity/period-Scope. Liefert die
matchenden Konten zurück, inkl. dem jeweils latest-IST Saldo.

Args:
  q        : Suchstring (case-insensitive, matcht Konto-Nr ODER Bezeichnung)
  entity   : optional — wenn weggelassen, durchsucht alle Entities im Scope
  period   : optional — "YYYY" für Periode (default: aktuelles Jahr per
             list_guv_periods); konkrete Periode "YYYY-MM" gibt Saldo
             für genau diesen Monat.
"""

from __future__ import annotations

from typing import Any

from ..adapter.pipeline_output import PipelineDataError, load_monthly, parse_period
from ..auth import AuthContext
from ..config import Settings
from .bwa import BWAError, _resolve_entity, _validate_scope


def _resolve_search_entities(auth: AuthContext, entity: str | None) -> list[str]:
    """Determine which entities to search.

    If entity is given, use just that one (after scope check). If None, iterate
    everything in scope.entities_allowed (or "*" → caller must supply candidates).
    """
    if entity is not None:
        resolved = _resolve_entity(entity, {})
        _validate_scope(auth, resolved)
        return [resolved]
    if auth.scope.entities == "*":
        # Caller didn't specify; we can't enumerate "*" without tenant.json.
        # We let the tool body fall through and use the tenant.json entities.
        return []
    return list(auth.scope.entities)


def _latest_year(settings: Settings, tenant_id: str, entity: str) -> int | None:
    periods = settings.list_guv_periods(tenant_id, entity)
    if not periods:
        return None
    return max(y for y, _ in periods)


def search_konten(
    settings: Settings,
    auth: AuthContext,
    *,
    q: str,
    entity: str | None = None,
    period: str | None = None,
) -> dict[str, Any]:
    tenant_id = auth.scope.tenant_id
    q_lower = q.strip().lower()
    if not q_lower:
        raise BWAError("Search query 'q' must not be empty", status=400)

    # Resolve entity candidates
    candidates = _resolve_search_entities(auth, entity)
    if not candidates:
        # Pull from tenant.json
        from ..adapter.tenant_context import _load_tenant_json

        tj = _load_tenant_json(settings, tenant_id)
        candidates = [e["id"] for e in tj.get("entities", []) if e.get("id")]
        # Filter by scope
        if auth.scope.entities != "*":
            candidates = [c for c in candidates if c in auth.scope.entities]

    # Resolve period: explicit > latest year YTD
    target_year: int | None
    target_month: int | None
    if period is not None:
        try:
            target_year, target_month = parse_period(period)
        except ValueError as exc:
            raise BWAError(str(exc)) from exc
    else:
        target_year = None  # will derive per-entity
        target_month = None

    results: list[dict[str, Any]] = []
    warnings: list[str] = []
    last_run_ts: str | None = None  # latest generated_at across loaded months

    for ent in candidates:
        year = target_year if target_year is not None else _latest_year(settings, tenant_id, ent)
        if year is None:
            continue
        periods = [(y, mm) for y, mm in settings.list_guv_periods(tenant_id, ent) if y == year]
        if target_month is not None:
            periods = [(y, mm) for y, mm in periods if mm == target_month]
        if not periods:
            continue
        periods.sort()

        # Accumulate amount_eur for matching accounts; track latest occurrence
        matches: dict[str, dict[str, Any]] = {}
        for y, mm in periods:
            try:
                md = load_monthly(settings, tenant_id, ent, y, mm)
            except PipelineDataError:
                continue
            if md is None:
                continue
            if md.generated_at and (last_run_ts is None or md.generated_at > last_run_ts):
                last_run_ts = md.generated_at
            for position_name, payload in md.positions.items():
                pos_lower = position_name.lower()
                for acc in payload.get("accounts") or []:
                    nr = str(acc.get("nr", ""))
                    name = str(acc.get("name", ""))
                    if (
                        q_lower not in nr.lower()
                        and q_lower not in name.lower()
                        and q_lower not in pos_lower
                    ):
                        continue
                    key = f"{nr}|{name}"
                    entry = matches.setdefault(
                        key,
                        {
                            "konto": nr,
                            "name": name,
                            "mapped_to_position": position_name,
                            "amount_eur": 0.0,
                            "last_period_with_value": None,
                        },
                    )
                    amt = float(acc.get("amount_eur") or 0.0)
                    entry["amount_eur"] = round(entry["amount_eur"] + amt, 2)
                    if amt != 0:
                        entry["last_period_with_value"] = md.period

        for m in matches.values():
            m["entity"] = ent
            m["year"] = year
            results.append(m)

    # Sort by absolute amount desc — most material matches first
    results.sort(key=lambda r: abs(r["amount_eur"]), reverse=True)

    if not results:
        warnings.append(
            f"Keine Konten-Treffer für q={q!r}. Prüfe Schreibweise oder erweitere "
            "den Period/Entity-Scope."
        )

    data = {
        "query": q,
        "entity_filter": entity,
        "period_filter": period,
        "matches": results,
        "match_count": len(results),
        "searched_entities": candidates,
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
