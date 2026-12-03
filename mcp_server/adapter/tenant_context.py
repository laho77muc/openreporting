"""TenantContext adapter — projects tenant.json + reporting_overrides.json
into the stable `TenantContext` schema v1 that the LLM consumes.

Schema v1 fields:
  context_schema_version  : int
  tenant_id               : str
  company_name            : str
  locale                  : str
  currency                : str
  fiscal_year_start_month : int
  chart_of_accounts       : str            # human-readable description
  entities                : list[{id, name, role, parent_id}]
  cost_centers            : list[{id, label}]
  conventions             : dict           # structured rules (passed through)
  cfo_notes_markdown      : str            # heuristics prose (passed through)
  scope                   : dict           # injected by tool layer, not adapter
  last_pipeline_run_ts    : str | None     # ISO; aus last_run/<tid>.json
  warnings                : list[str]      # adapter-level diagnostics
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..config import Settings
from ..scope_db import Scope

TENANT_CONTEXT_SCHEMA_VERSION = 1


class TenantContextError(Exception):
    """Adapter couldn't produce a usable context (file missing, JSON corrupt)."""


def _read_json(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise TenantContextError(f"Invalid JSON in {path}: {exc}") from exc


def _load_tenant_json(settings: Settings, tenant_id: str) -> dict:
    path = settings.tenant_config_file(tenant_id, "tenant.json")
    if path is None:
        raise TenantContextError(f"tenant.json not found for tenant_id={tenant_id!r}")
    data = _read_json(path)
    if not isinstance(data, dict):
        raise TenantContextError(f"tenant.json malformed (not an object) at {path}")
    return data


def _load_overrides(settings: Settings, tenant_id: str) -> dict:
    path = settings.tenant_config_file(tenant_id, "reporting_overrides.json")
    if path is None:
        return {}
    data = _read_json(path)
    return data if isinstance(data, dict) else {}


def _last_pipeline_run_ts(settings: Settings, tenant_id: str) -> str | None:
    """Zeitstempel des letzten erfolgreichen Pipeline-Laufs dieses Mandanten
    (``<pipeline_output>/last_run/<tid>.json``, geschrieben vom Orchestrator).
    Fehlt die Datei, warnt der Aufrufer."""
    path = settings.last_run_file(tenant_id)
    if path is None:
        return None
    data = _read_json(path)
    return data.get("finished_at") if isinstance(data, dict) else None


def _scope_to_dict(scope: Scope) -> dict[str, Any]:
    return {
        "tenant_id": scope.tenant_id,
        "entities_allowed": scope.entities,
        "consolidated_allowed": scope.consolidated,
        "tools_allowed": scope.tools,
        "periods_allowed": scope.periods,
        "principal": scope.principal,
    }


def build_tenant_context(settings: Settings, scope: Scope) -> dict[str, Any]:
    """Top-level adapter entry point.

    Produces the v1 dict consumed by the LLM. Validates that the requested
    tenant_id from the scope matches the file's tenant_id (defense in depth).
    """
    tenant_id = scope.tenant_id
    tenant = _load_tenant_json(settings, tenant_id)
    overrides = _load_overrides(settings, tenant_id)

    file_tid = tenant.get("tenant_id")
    if file_tid and file_tid != tenant_id:
        raise TenantContextError(
            f"tenant.json reports tenant_id={file_tid!r} but request scope is "
            f"{tenant_id!r}; refusing to mix tenants."
        )

    warnings: list[str] = []
    last_run = _last_pipeline_run_ts(settings, tenant_id)
    if last_run is None:
        warnings.append(
            "last_pipeline_run_ts unknown — pipeline timestamp file missing. "
            "Treat data freshness as uncertain."
        )

    # Conventions + cfo_notes_markdown are passed through verbatim. They are
    # editorial fields populated by the operator and read by the LLM.
    conventions = tenant.get("conventions") or overrides.get("conventions") or {}
    cfo_notes = tenant.get("cfo_notes_markdown") or overrides.get("cfo_notes_markdown") or ""
    if not conventions:
        warnings.append(
            "conventions block missing in tenant.json — LLM has no domain rules beyond defaults."
        )
    if not cfo_notes:
        warnings.append("cfo_notes_markdown empty — LLM has no heuristic prose.")

    ctx: dict[str, Any] = {
        "context_schema_version": TENANT_CONTEXT_SCHEMA_VERSION,
        "tenant_id": tenant_id,
        "company_name": tenant.get("company_name", tenant_id),
        "locale": tenant.get("locale", "de-DE"),
        "currency": tenant.get("currency", "EUR"),
        "fiscal_year_start_month": tenant.get("fiscal_year_start_month", 1),
        "chart_of_accounts": tenant.get("chart_of_accounts", ""),
        "entities": _project_entities(tenant.get("entities", [])),
        "cost_centers": _project_cost_centers(tenant.get("cost_centers", [])),
        "features": tenant.get("features", {}),
        "conventions": conventions,
        "cfo_notes_markdown": cfo_notes,
        "scope": _scope_to_dict(scope),
        "last_pipeline_run_ts": last_run,
        "warnings": warnings,
    }
    return ctx


def _project_entities(raw: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        out.append(
            {
                "id": item.get("id"),
                "name": item.get("name"),
                "role": item.get("role"),
                "parent_id": item.get("parent_id"),
            }
        )
    return out


def _project_cost_centers(raw: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        out.append({"id": item.get("id"), "label": item.get("label")})
    return out
