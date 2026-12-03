"""Tests für die Konsolidierungsdifferenz (consolidation.difference_positions).

Hintergrund: Die GRP-Konsolidierung setzt Intercompany-Positionen auf beiden
Seiten auf 0. Buchen Mutter und Tochter unterschiedlich (Darlehen im Mai bei
HOL, im Juni bei OPC; ILV-Rechnung bei HOL storniert, bei der Tochter nicht),
muss der Rest als eigene Position stehen bleiben — sonst landet er im
Konzern-Cashflow als „Abweichung zur Kasse".
"""

from __future__ import annotations

import json
import os

import pytest

from pipeline.multi_entity_hooks import apply_consolidation
from pipeline.tenant_config import TenantConfigError, load_tenant


def _raw(**cons_extra) -> dict:
    return {
        "schema_version": 1,
        "tenant_id": "kd",
        "company_name": "KD",
        "features": {"consolidation": True},
        "entities": [
            {"id": "M", "name": "Mutter", "role": "holding"},
            {"id": "T", "name": "Tochter", "role": "operating", "parent_id": "M"},
        ],
        "guv_positions": [
            {
                "id": "umsatz",
                "name": "Umsatz",
                "category": "revenue",
                "accounts": ["4400"],
                "sign": "credit",
            },
            {
                "id": "ilvErloese",
                "name": "ILV Erlöse",
                "category": "ilv_revenue",
                "accounts": ["4401"],
                "sign": "credit",
            },
            {
                "id": "konsDiffIlv",
                "name": "Konsolidierungsdifferenz ILV",
                "category": "other_income",
                "accounts": [],
                "sign": "credit",
                "computed": True,
            },
            {
                "id": "ilvAufwand",
                "name": "ILV Aufwand",
                "category": "ilv_expense",
                "accounts": ["6840"],
                "sign": "debit",
            },
        ],
        "balance_sheet_positions": [
            {
                "id": "kasse",
                "name": "Kassenbestand / Bankguthaben",
                "accounts": ["1800"],
                "sign": "debit",
            },
            {
                "id": "darlehenAnVU",
                "name": "Darlehen an verbundene Unternehmen",
                "accounts": ["1300"],
                "sign": "debit",
            },
            {
                "id": "verbVerbUnt",
                "name": "Verbindlichkeiten verb. Unt. / Gesellschafter",
                "accounts": ["3566"],
                "sign": "credit",
            },
            {
                "id": "konsDiffIc",
                "name": "Konsolidierungsdifferenz Intercompany",
                "accounts": [],
                "sign": "credit",
                "computed": True,
            },
        ],
        "consolidation": {"root_entity": "M", "eliminate_intercompany": True, **cons_extra},
    }


def _load(raw: dict, tmp_path):
    p = tmp_path / "tenant.json"
    p.write_text(json.dumps(raw), encoding="utf-8")
    os.environ["REPORTING_TENANT_FILE"] = str(p)
    try:
        return load_tenant(raw["tenant_id"])
    finally:
        os.environ.pop("REPORTING_TENANT_FILE", None)


def _per(positions: dict, opening: dict | None = None) -> dict:
    out = {
        "meta": {"year": 2026, "month": 5},
        "positions": {n: {"value_eur": v, "sign": s} for n, (v, s) in positions.items()},
    }
    if opening:
        out["opening_bs"] = opening
    return out


def _entities():
    # Mutter: Darlehen 160k vergeben, ILV-Rechnung 21.178,31.
    # Tochter: Darlehen erst 90k gebucht, ILV-Aufwand 20.988,31.
    return {
        "M": {
            "2026-05": _per(
                {
                    "Darlehen an verbundene Unternehmen": (160000.0, "debit"),
                    "ILV Erlöse": (21178.31, "credit"),
                    "Umsatz": (1000.0, "credit"),
                },
                opening={"Darlehen an verbundene Unternehmen": 50000.0},
            )
        },
        "T": {
            "2026-05": _per(
                {
                    "Verbindlichkeiten verb. Unt. / Gesellschafter": (90000.0, "credit"),
                    "ILV Aufwand": (20988.31, "debit"),
                },
                opening={"Verbindlichkeiten verb. Unt. / Gesellschafter": 50000.0},
            )
        },
    }


def test_difference_positions_carry_residual(tmp_path):
    tenant = _load(_raw(difference_positions={"guv": "konsDiffIlv", "bs": "konsDiffIc"}), tmp_path)
    grp = apply_consolidation(_entities(), tenant)["GRP"]["2026-05"]
    pos = grp["positions"]
    assert pos["ILV Erlöse"]["value_eur"] == 0.0
    assert pos["ILV Aufwand"]["value_eur"] == 0.0
    assert pos["Darlehen an verbundene Unternehmen"]["value_eur"] == 0.0
    assert pos["Verbindlichkeiten verb. Unt. / Gesellschafter"]["value_eur"] == 0.0
    # ILV-Erlöse − ILV-Aufwand
    assert pos["Konsolidierungsdifferenz ILV"]["value_eur"] == pytest.approx(190.0)
    # IC-Verbindlichkeiten − IC-Forderungen
    assert pos["Konsolidierungsdifferenz Intercompany"]["value_eur"] == pytest.approx(-70000.0)
    # Eröffnung deckt sich → Differenz 0, aber Key vorhanden (Januar-Δ)
    assert grp["opening_bs"]["Konsolidierungsdifferenz Intercompany"] == pytest.approx(0.0)
    # Die GuV-Differenz zählt in die Erträge, die Bilanz-Differenz nicht
    assert grp["summary"]["total_ertraege_eur"] == pytest.approx(1190.0)


def test_without_config_behaviour_unchanged(tmp_path):
    tenant = _load(_raw(), tmp_path)
    pos = apply_consolidation(_entities(), tenant)["GRP"]["2026-05"]["positions"]
    assert "Konsolidierungsdifferenz ILV" not in pos
    assert "Konsolidierungsdifferenz Intercompany" not in pos


def test_empty_accounts_only_for_computed(tmp_path):
    raw = _raw()
    del raw["guv_positions"][2]["computed"]
    with pytest.raises(TenantConfigError, match="accounts"):
        _load(raw, tmp_path)
