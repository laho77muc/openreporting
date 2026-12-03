"""list_kostenstellen — Kostenstellen-Definitionen + Personal-Salden.

v1 liefert:
  - definitions      : aus tenant.json.cost_centers + ukv-Bucket-Mapping
  - personal_by_kst  : aus reporting_validation.json (Personal-Allokation
                       per KSt und Monat), gefiltert auf gewünschte Periode

Args:
  entity   : entity id (consolidated/GRP wird abgelehnt — KSt sind Entity-lokal)
  period   : optional — "YYYY-MM" oder "YYYY" (default: alle vorhandenen Monate)
"""

from __future__ import annotations

import json
from typing import Any

from ..adapter.pipeline_output import parse_period
from ..adapter.tenant_context import _load_tenant_json
from ..auth import AuthContext
from ..config import Settings
from .bwa import BWAError, _resolve_entity, _validate_scope


def list_kostenstellen(
    settings: Settings,
    auth: AuthContext,
    *,
    entity: str,
    period: str | None = None,
) -> dict[str, Any]:
    tenant_id = auth.scope.tenant_id
    tenant_json = _load_tenant_json(settings, tenant_id)
    resolved_entity = _resolve_entity(entity, tenant_json)
    if resolved_entity == "GRP":
        raise BWAError(
            "list_kostenstellen unterstützt kein consolidated/GRP — wähle eine Entity.",
            status=400,
        )
    _validate_scope(auth, resolved_entity)

    # Definitions
    cost_centers = tenant_json.get("cost_centers", [])
    ukv = tenant_json.get("ukv_buckets") or {}
    ks_to_bucket = ukv.get("cost_center_mapping") or {}
    bucket_labels = {
        b["id"]: b.get("label", b["id"]) for b in (ukv.get("buckets") or []) if "id" in b
    }

    definitions = []
    for cc in cost_centers:
        cid = cc.get("id")
        bucket = ks_to_bucket.get(cid)
        definitions.append(
            {
                "id": cid,
                "label": cc.get("label"),
                "ukv_bucket": bucket,
                "ukv_bucket_label": bucket_labels.get(bucket) if bucket else None,
            }
        )

    # Personal-Salden aus reporting_validation.json (optional)
    personal_by_kst_per_period: dict[str, dict[str, float]] = {}
    target_year: int | None = None
    target_month: int | None = None
    if period is not None:
        try:
            target_year, target_month = parse_period(period)
        except ValueError as exc:
            raise BWAError(str(exc)) from exc

    val_path = settings.validation_file(tenant_id, resolved_entity)
    warnings: list[str] = []
    if val_path is None:
        warnings.append(
            "reporting_validation.json nicht gefunden — Personal-Salden je KSt "
            "stehen v1 noch nicht zur Verfügung. Nur Definitionen ausgegeben."
        )
    else:
        try:
            raw = json.loads(val_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            warnings.append(f"reporting_validation.json korrupt: {exc}")
            raw = {"periods": []}
        for p in raw.get("periods", []):
            p_period: str = p.get("period", "")
            try:
                y_s, m_s = p_period.split("-")
                y_i, m_i = int(y_s), int(m_s)
            except ValueError:
                continue
            if target_year is not None and y_i != target_year:
                continue
            if target_month is not None and m_i != target_month:
                continue
            personal_by_kst_per_period[p_period] = {
                k: round(float(v), 2) for k, v in (p.get("personal_by_kst") or {}).items()
            }

    # Sum-up across selected periods for a quick "total YTD" view
    totals: dict[str, float] = {}
    for _p, d in personal_by_kst_per_period.items():
        for k, v in d.items():
            totals[k] = round(totals.get(k, 0.0) + v, 2)

    data = {
        "entity": resolved_entity,
        "period_filter": period,
        "definitions": definitions,
        "personal_by_kst_per_period": personal_by_kst_per_period,
        "personal_by_kst_total_eur": totals,
        "personal_data_source": str(val_path) if val_path else None,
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
