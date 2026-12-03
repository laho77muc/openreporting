"""Tests für UKV-Position-Splits (ukv_buckets.position_splits).

Deckt zwei Ebenen ab:
  1. Schema-Validierung in tenant_config._validate (gültige + ungültige Splits).
  2. Die Split-Arithmetik in build_dashboard.apply_position_split
     (Flächenschlüssel + fixer Betrag + centgenaue Reconciliation).

Hintergrund: Ein Mandant schlüsselt die Raumkosten nach Flächenschlüssel auf
OPS/PRD/GAD/SAL um (Parkplatzmiete 475 €/M fix auf GAD). Die Summe der
Bucket-Anteile muss exakt der GuV-Position „Raumkosten" entsprechen.
"""

from __future__ import annotations

import json
import os

import pytest

from pipeline.tenant_config import TenantConfigError, load_tenant
from pipeline.ukv_splits import apply_position_split

# ─── Schema-Validierung ──────────────────────────────────────────────────────


def _minimal_tenant(**ukv_extra) -> dict:
    """Minimale, valide tenant.json mit einer splitbaren Position + 2 Buckets."""
    ukv = {
        "buckets": [
            {"id": "bA", "label": "A", "kind": "cogs"},
            {"id": "bB", "label": "B", "kind": "gad"},
        ],
        "position_mapping": {"sonstigeAufwand": "bB"},
    }
    ukv.update(ukv_extra)
    return {
        "schema_version": 1,
        "tenant_id": "x",
        "company_name": "X",
        "entities": [{"id": "X", "name": "X"}],
        "guv_positions": [
            {"id": "raumkosten", "name": "Raumkosten", "accounts": ["4200-4299"], "sign": "debit"},
            {
                "id": "sonstigeAufwand",
                "name": "Sonstige",
                "accounts": ["4300-4599"],
                "sign": "debit",
            },
        ],
        "ukv_buckets": ukv,
    }


def _load(raw: dict, tmp_path):
    p = tmp_path / "tenant.json"
    p.write_text(json.dumps(raw), encoding="utf-8")
    os.environ["REPORTING_TENANT_FILE"] = str(p)
    try:
        return load_tenant(raw["tenant_id"])
    finally:
        os.environ.pop("REPORTING_TENANT_FILE", None)


def test_valid_split_loads(tmp_path):
    cfg = _load(
        _minimal_tenant(
            position_splits=[
                {
                    "position": "raumkosten",
                    "shares": {"bA": 0.6, "bB": 0.4},
                    "fixed_eur": {"bB": 100.0},
                }
            ]
        ),
        tmp_path,
    )
    splits = cfg.position_splits()
    assert len(splits) == 1
    assert splits[0]["position"] == "raumkosten"


def test_split_shares_must_sum_to_one(tmp_path):
    with pytest.raises(TenantConfigError, match="Σ shares"):
        _load(
            _minimal_tenant(
                position_splits=[{"position": "raumkosten", "shares": {"bA": 0.6, "bB": 0.2}}]
            ),
            tmp_path,
        )


def test_split_unknown_bucket_rejected(tmp_path):
    with pytest.raises(TenantConfigError, match="kein bekannter Bucket"):
        _load(
            _minimal_tenant(
                position_splits=[{"position": "raumkosten", "shares": {"bA": 0.5, "bZ": 0.5}}]
            ),
            tmp_path,
        )


def test_split_unknown_position_rejected(tmp_path):
    with pytest.raises(TenantConfigError, match="nicht in guv_positions"):
        _load(
            _minimal_tenant(
                position_splits=[{"position": "gibtsnicht", "shares": {"bA": 0.5, "bB": 0.5}}]
            ),
            tmp_path,
        )


def test_split_and_mapping_conflict_rejected(tmp_path):
    """Eine Position darf nicht gleichzeitig gemappt UND gesplittet sein."""
    with pytest.raises(TenantConfigError, match="gemappt ODER gesplittet"):
        _load(
            _minimal_tenant(
                position_mapping={"raumkosten": "bB"},
                position_splits=[{"position": "raumkosten", "shares": {"bA": 0.5, "bB": 0.5}}],
            ),
            tmp_path,
        )


# ─── Split-Arithmetik ────────────────────────────────────────────────────────

_COR_SPLIT = {
    "position": "raumkosten",
    "fixed_eur": {"pexGAD": 475.0},
    "shares": {"pexCOGS": 0.41612, "pexPRD": 0.39273, "pexGAD": 0.15291, "pexSAL": 0.03823},
}


def test_split_matches_email_june_check():
    """Juni-2026-Ist Raumkosten 14.480,66 € → OPS 5.828 · PRD 5.500 · GAD 2.617 · SAL 535."""
    row = {"raumkosten": 14480.66}
    apply_position_split(row, _COR_SPLIT, has_plan=False)
    assert round(row["raumkosten__pexCOGS"]) == 5828
    assert round(row["raumkosten__pexPRD"]) == 5500
    assert round(row["raumkosten__pexGAD"]) == 2617
    assert round(row["raumkosten__pexSAL"]) == 535


def test_split_reconciles_to_parent_exactly():
    """Σ der Bucket-Anteile == Parent-Position, centgenau (Rest auf größten Anteil)."""
    for raum in (14480.66, 14666.80, 9999.99, 500.0):
        row = {"raumkosten": raum}
        apply_position_split(row, _COR_SPLIT, has_plan=False)
        s = sum(row[f"raumkosten__{b}"] for b in _COR_SPLIT["shares"])
        assert round(s, 2) == round(raum, 2), f"Leck bei {raum}: Σ={s}"


def test_split_parking_fixed_to_gad():
    """Der fixe Parkplatz-Betrag (475 €) landet zusätzlich auf GAD."""
    row = {"raumkosten": 475.0}  # nur Parkplatz, base = 0
    apply_position_split(row, _COR_SPLIT, has_plan=False)
    assert row["raumkosten__pexGAD"] == 475.0
    assert row["raumkosten__pexCOGS"] == 0.0


def test_split_applies_to_plan_when_present():
    row = {"raumkosten": 10000.0, "plan_raumkosten": 12000.0}
    apply_position_split(row, _COR_SPLIT, has_plan=True)
    ist = sum(row[f"raumkosten__{b}"] for b in _COR_SPLIT["shares"])
    plan = sum(row[f"plan_raumkosten__{b}"] for b in _COR_SPLIT["shares"])
    assert round(ist, 2) == 10000.0
    assert round(plan, 2) == 12000.0


def test_split_skips_plan_when_absent():
    row = {"raumkosten": 10000.0}
    apply_position_split(row, _COR_SPLIT, has_plan=False)
    assert not any(k.startswith("plan_") for k in row)


# ─── Kostenstellen-Splits (Stufe 3) ─────────────────────────────────────

from pipeline.ukv_splits import (  # noqa: E402
    apply_cost_center_split,
    cost_center_key,
    distribute,
)


def test_cost_center_key_format():
    assert cost_center_key("OPS", "pexCOGS") == "personal_OPS__pexCOGS"


def test_cost_center_split_distributes_and_reconciles():
    """Σ der Bucket-Anteile muss centgenau den Parent-Wert ergeben — das ist
    die Voraussetzung für die GKV↔UKV-Invariante."""
    row = {"personal_OPS": 100000.00}
    apply_cost_center_split(
        row, {"cost_center": "OPS", "shares": {"pexCOGS": 0.513, "pexOPS": 0.487}}, False
    )
    assert row["personal_OPS__pexCOGS"] == 51300.00
    assert row["personal_OPS__pexOPS"] == 48700.00
    assert round(row["personal_OPS__pexCOGS"] + row["personal_OPS__pexOPS"], 2) == 100000.00
    assert row["personal_OPS"] == 100000.00  # Parent bleibt stehen


def test_cost_center_split_rounding_plug_on_largest_share():
    """Shares summieren sich selten exakt auf 1,0 — der größte Anteil trägt
    den Rest, sonst driftet die Summe."""
    row = {"personal_PRD": 1000.01}
    apply_cost_center_split(
        row,
        {"cost_center": "PRD", "shares": {"pexCOGS": 0.257, "pexPRD": 0.743}},
        False,
    )
    total = round(row["personal_PRD__pexCOGS"] + row["personal_PRD__pexPRD"], 2)
    assert total == 1000.01


def test_cost_center_split_handles_plan_and_missing_value():
    row = {"personal_OPS": 200.0, "plan_personal_OPS": 100.0}
    split = {"cost_center": "OPS", "shares": {"a": 0.5, "b": 0.5}}
    apply_cost_center_split(row, split, True)
    assert row["personal_OPS__a"] == 100.0
    assert row["plan_personal_OPS__a"] == 50.0
    # Fehlender Parent-Key → 0,00 statt Absturz
    row2 = {}
    apply_cost_center_split(row2, split, False)
    assert row2["personal_OPS__a"] == 0.0


def test_cost_center_split_without_shares_is_noop():
    row = {"personal_OPS": 5.0}
    apply_cost_center_split(row, {"cost_center": "OPS", "shares": {}}, False)
    assert row == {"personal_OPS": 5.0}


def test_distribute_negative_value():
    """Bestandsabbau/negative Werte müssen genauso aufgehen wie positive."""
    out = distribute(-1000.0, {"a": 0.3, "b": 0.7})
    assert round(sum(out.values()), 2) == -1000.0
    assert out["a"] == -300.0


def test_distribute_with_fixed_amounts():
    """Gemeinsame Arithmetik mit position_splits: fixe Beträge werden vor der
    Quotierung abgezogen und danach wieder aufgeschlagen."""
    out = distribute(1475.0, {"a": 0.5, "b": 0.5}, {"b": 475.0})
    assert out == {"a": 500.0, "b": 975.0}
    assert round(sum(out.values()), 2) == 1475.0
