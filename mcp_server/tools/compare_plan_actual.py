"""compare_plan_actual — Diff zweier get_bwa-Calls (ist vs. plan/fc).

Delegiert die eigentliche Aggregation an get_bwa und bildet position-by-
position die Differenz. Sign-aware: positive Δ heißt 'IST besser als
Vergleichsbasis' (mehr Erlöse oder weniger Aufwand).
"""

from __future__ import annotations

from typing import Any

from ..auth import AuthContext
from ..config import Settings
from .bwa import BWAError, get_bwa


def compare_plan_actual(
    settings: Settings,
    auth: AuthContext,
    *,
    entity: str,
    period: str,
    vs: str = "plan",
) -> dict[str, Any]:
    if vs not in {"plan", "fc"}:
        raise BWAError("vs muss 'plan' oder 'fc' sein", status=400)

    ist = get_bwa(settings, auth, entity=entity, period=period, mode="ist")
    other = get_bwa(settings, auth, entity=entity, period=period, mode=vs)

    ist_data = ist["data"]
    other_data = other["data"]

    # Diff je Kategorie/Position
    diff_positions: dict[str, dict[str, Any]] = {}
    for category in sorted(set(ist_data["positions"]) | set(other_data["positions"])):
        ist_cat = ist_data["positions"].get(category, {})
        other_cat = other_data["positions"].get(category, {})
        diff_cat: dict[str, dict[str, float]] = {}
        for name in sorted(set(ist_cat) | set(other_cat)):
            ist_v = float(ist_cat.get(name, 0.0))
            other_v = float(other_cat.get(name, 0.0))
            diff_cat[name] = {
                "ist_eur": round(ist_v, 2),
                f"{vs}_eur": round(other_v, 2),
                "diff_eur": round(ist_v - other_v, 2),
            }
        diff_positions[category] = diff_cat

    # Summary-Diff
    summary_diff = {}
    for key in ("ebt_eur", "ebitda_eur", "total_ertraege_eur", "total_aufwendungen_eur"):
        ist_v = float(ist_data["summary"].get(key, 0.0))
        other_v = float(other_data["summary"].get(key, 0.0))
        summary_diff[key] = {
            "ist": round(ist_v, 2),
            vs: round(other_v, 2),
            "diff": round(ist_v - other_v, 2),
        }

    warnings = sorted(set(ist["_context"]["warnings"]) | set(other["_context"]["warnings"]))

    data = {
        "entity": ist_data["entity"],
        "period": period,
        "vs": vs,
        "summary_diff": summary_diff,
        "positions_diff": diff_positions,
        "ist_used_months": ist_data["used_months"],
        f"{vs}_used_months": other_data["used_months"],
    }
    envelope = {
        "_context": {
            "tenant_id": ist["_context"]["tenant_id"],
            "principal": auth.scope.principal,
            "last_pipeline_run_ts": ist["_context"]["last_pipeline_run_ts"],
            "warnings": warnings,
        },
        "data": data,
    }
    return envelope
