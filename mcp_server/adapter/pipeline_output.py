"""Pipeline-Output Adapter — reads per-entity monthly JSONs and projects
them into stable BWA / BS / CF row structures.

Source schema (data/guv/<entity>/<YYYY>_<MM>.json):
  {
    "meta": {entity, period, year, month, is_forecast, has_plan_delta,
             plan_source_files, source_files, generated_at, mapping_used},
    "summary": {total_ertraege_eur, total_aufwendungen_eur, ebitda_eur},
    "positions": {<position_name>: {value_eur, sign, accounts: [{nr, name,
                                    period_soll, period_haben, amount_eur}]}},
    "plan_positions": {<position_name>: <value_eur>},
    "opening_bs": {<position_name>: <value_eur>}    # only in 01 files
  }

Classification:
  Positions are tagged by *category* in tenant.json (guv_positions /
  balance_sheet_positions). The pipeline output uses the position *name*
  (display string) as key, not id; we cross-reference back to tenant.json
  to know whether a row is BWA-flow or BS-stock and what sign + group it has.

  GuV categories: revenue, ilv_revenue, other_income, opex, personnel,
                  depreciation, ilv_expense, material, financial
  BS sides:       aktiva, passiva
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import Settings


class PipelineDataError(Exception):
    """Adapter couldn't load or parse a pipeline output file."""


@dataclass(frozen=True)
class PositionMeta:
    """Classification of a pipeline-output position by tenant.json lookup."""

    id: str  # tenant.json id (e.g. "umsatzVerwaltung")
    name: str  # display name (matches pipeline output key)
    kind: str  # "guv" or "bs"
    category: str | None  # guv category or None for bs
    side: str | None  # bs side (aktiva/passiva) or None for guv
    group: str | None
    sign: str  # "credit" or "debit"


def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise PipelineDataError(f"Invalid JSON in {path}: {exc}") from exc


def build_position_meta(tenant_json: dict[str, Any]) -> dict[str, PositionMeta]:
    """Build a name→PositionMeta lookup from tenant.json.

    Handles both default and legacy_overrides; entries from the default
    block win in the merged result (legacy_overrides supplement names
    that only existed pre-schema-reform).
    """
    out: dict[str, PositionMeta] = {}

    def _add_guv(p: dict[str, Any]) -> None:
        if not isinstance(p, dict):
            return
        nm = p.get("name")
        if not nm or nm in out:
            return
        out[nm] = PositionMeta(
            id=p.get("id", nm),
            name=nm,
            kind="guv",
            category=p.get("category"),
            side=None,
            group=None,
            sign=p.get("sign", "credit"),
        )

    def _add_bs(p: dict[str, Any]) -> None:
        if not isinstance(p, dict):
            return
        nm = p.get("name")
        if not nm or nm in out:
            return
        out[nm] = PositionMeta(
            id=p.get("id", nm),
            name=nm,
            kind="bs",
            category=None,
            side=p.get("side"),
            group=p.get("group"),
            sign=p.get("sign", "debit"),
        )

    for p in tenant_json.get("guv_positions") or []:
        _add_guv(p)
    for p in tenant_json.get("balance_sheet_positions") or []:
        _add_bs(p)

    # Legacy overrides fill in names that only the 2025 schemes used
    # (e.g. PGH SKR04 had different position labels).
    for ov in tenant_json.get("legacy_overrides") or []:
        if not isinstance(ov, dict):
            continue
        for p in ov.get("guv_positions") or []:
            _add_guv(p)
        for p in ov.get("balance_sheet_positions") or []:
            _add_bs(p)

    return out


@dataclass(frozen=True)
class MonthlyData:
    """Loaded + parsed pipeline-output for one (entity, year, month)."""

    entity: str
    year: int
    month: int
    period: str  # "YYYY-MM"
    is_forecast: bool
    has_plan_delta: bool
    generated_at: str | None
    source_files: list[str]
    summary: dict[str, float]
    positions: dict[str, dict[str, Any]]  # name → {value_eur, sign, accounts}
    plan_positions: dict[str, float]
    opening_bs: dict[str, float]


def load_monthly(
    settings: Settings, tenant_id: str, entity: str, year: int, month: int
) -> MonthlyData | None:
    """Load one pipeline-output file. None if not present."""
    path = settings.guv_file(tenant_id, entity, year, month)
    if path is None:
        return None
    raw = _read_json(path)
    meta = raw.get("meta") or {}
    return MonthlyData(
        entity=meta.get("entity", entity),
        year=int(meta.get("year", year)),
        month=int(meta.get("month", month)),
        period=meta.get("period", f"{year:04d}-{month:02d}"),
        is_forecast=bool(meta.get("is_forecast", False)),
        has_plan_delta=bool(meta.get("has_plan_delta", False)),
        generated_at=meta.get("generated_at"),
        source_files=list(meta.get("source_files") or []),
        summary=dict(raw.get("summary") or {}),
        positions=dict(raw.get("positions") or {}),
        plan_positions=dict(raw.get("plan_positions") or {}),
        opening_bs=dict(raw.get("opening_bs") or {}),
    )


def parse_period(period: str) -> tuple[int, int | None]:
    """Parse 'YYYY' or 'YYYY-MM' into (year, month_or_None).

    A bare year means YTD (sum over all available months that year).
    Raises ValueError on malformed input.
    """
    s = period.strip()
    if len(s) == 4 and s.isdigit():
        return int(s), None
    if len(s) == 7 and s[4] == "-" and s[:4].isdigit() and s[5:].isdigit():
        y, m = int(s[:4]), int(s[5:])
        if 1 <= m <= 12:
            return y, m
    raise ValueError(f"Period must be 'YYYY' or 'YYYY-MM'; got {period!r}")


def signed_value(raw_value: float, sign: str) -> float:
    """Apply credit/debit sign convention.

    P&L convention: credit-side items (Erlöse) are positive in the BWA
    rendering, debit-side items (Aufwendungen) are negative. We project
    to a 'sales-out as positive' EBT-style sign.
    """
    if sign == "credit":
        return raw_value
    if sign == "debit":
        return -raw_value
    return raw_value
