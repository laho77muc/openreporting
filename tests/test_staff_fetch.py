"""Tests für ``pipeline.staff_fetch.validate_pexcom_payload`` und den
Snapshot-Fallback bei ungültiger Live-Quelle.

Fokus: das Schema ist nun die Vertragsschnittstelle zwischen Pexcom (UI)
und der Reporting-Pipeline. Bricht der Vertrag, soll die Pipeline den
letzten validen Snapshot weiterbenutzen — niemals halb-valide Daten in
``personnel_allocator`` durchreichen, weil das geräuschlos die KSt-
Verteilung verfälschen würde.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pipeline.staff_fetch import (
    PexcomValidationError,
    sync_staff_snapshot,
    validate_pexcom_payload,
)

# ─── validate_pexcom_payload ────────────────────────────────────────────────


def _valid_payload() -> dict:
    return {
        "meta": {
            "departments": {"GAD": "Verwaltung", "EW": "Energiewirt.", "EE": "Effizienz"},
            "entities": ["DEMO"],
        },
        "staff": [
            {"id": "A", "allocation": {"GAD": 0.2, "EW": 0.4, "EE": 0.4}},
            {"id": "B", "allocation": {"EW": 1.0}},
        ],
    }


def test_valid_payload_returns_no_errors():
    errors, warnings = validate_pexcom_payload(
        _valid_payload(), cost_center_ids={"GAD", "EW", "EE"}
    )
    assert errors == []
    assert warnings == []


def test_missing_department_for_cost_center_is_warning_not_error():
    """Eine KSt ohne Department in pexcom ist OK — sie bekommt einfach 0 €."""
    data = _valid_payload()
    data["meta"]["departments"].pop("EE")
    # Mitarbeiter mit EE-allocation entfernen (sonst greift die echte
    # Fehlerprüfung "allocation-Key ohne Department" — anderer Code-Pfad).
    for emp in data["staff"]:
        emp["allocation"] = {k: v for k, v in emp["allocation"].items() if k != "EE"}
    # Renormalize remaining values
    for emp in data["staff"]:
        s = sum(emp["allocation"].values())
        if s and s != 1.0:
            emp["allocation"] = {k: round(v / s, 4) for k, v in emp["allocation"].items()}
    errors, warnings = validate_pexcom_payload(data, cost_center_ids={"GAD", "EW", "EE"})
    assert errors == []
    assert any("EE" in w for w in warnings)


def test_unknown_allocation_key():
    data = _valid_payload()
    data["staff"].append({"id": "X", "allocation": {"FOO": 1.0}})
    errors, _warnings = validate_pexcom_payload(data, cost_center_ids={"GAD", "EW", "EE"})
    assert any("FOO" in e for e in errors)


def test_allocation_sum_not_one():
    data = _valid_payload()
    data["staff"][0]["allocation"] = {"GAD": 0.5}
    errors, _warnings = validate_pexcom_payload(data, cost_center_ids={"GAD", "EW", "EE"})
    assert any("0.5" in e or "Σ" in e for e in errors)


def test_empty_allocation_is_ok():
    """Inaktive/ausgeschiedene MA dürfen leere allocation haben."""
    data = _valid_payload()
    data["staff"].append({"id": "INACTIVE", "allocation": {}})
    errors, _warnings = validate_pexcom_payload(data, cost_center_ids={"GAD", "EW", "EE"})
    assert errors == []


def test_allocation_tolerance_within_one_percent():
    """0.99 + 0.01 Rundungsspiel ist erlaubt."""
    data = _valid_payload()
    data["staff"][0]["allocation"] = {"GAD": 0.333, "EW": 0.333, "EE": 0.334}
    errors, _warnings = validate_pexcom_payload(data, cost_center_ids={"GAD", "EW", "EE"})
    assert errors == []


def test_top_level_must_be_dict():
    errors, _warnings = validate_pexcom_payload([1, 2, 3], cost_center_ids={"GAD"})
    assert any("dict" in e for e in errors)


def test_staff_must_be_list():
    data = _valid_payload()
    data["staff"] = "not-a-list"
    errors, _warnings = validate_pexcom_payload(data, cost_center_ids={"GAD", "EW", "EE"})
    assert any("staff" in e for e in errors)


# ─── sync_staff_snapshot Fallback-Verhalten ─────────────────────────────────


def test_invalid_schema_falls_back_to_snapshot(tmp_path: Path, monkeypatch, capsys):
    """Bei Schema-Verstoß wird der lokale Snapshot weiterbenutzt + lautes Log."""
    snapshot = tmp_path / "staff.json"
    snapshot_data = {"meta": {"company_name": "Old Snapshot"}, "staff": []}
    snapshot.write_text(json.dumps(snapshot_data), encoding="utf-8")

    # Echter Error (kein Warning): staff allokiert auf Department, das nicht
    # in meta.departments steht — Allocator hätte keinen Anhaltspunkt.
    bad_payload = {
        "meta": {"departments": {"GAD": "Verwaltung"}},
        "staff": [{"id": "X", "allocation": {"FOO": 1.0}}],
    }
    monkeypatch.setattr(
        "pipeline.staff_fetch._read_with_fallback",
        lambda tid: (json.dumps(bad_payload).encode(), "/data/test/pexcom/current.json"),
    )

    result = sync_staff_snapshot(snapshot, tenant_id="test", cost_center_ids={"GAD"})
    assert result == snapshot_data  # Snapshot, nicht Live-Payload

    out = capsys.readouterr().out
    assert "Schema-Validierung" in out
    assert "FOO" in out


def test_invalid_schema_raises_when_no_offline_allowed(tmp_path: Path, monkeypatch):
    snapshot = tmp_path / "staff.json"
    snapshot.write_text("{}", encoding="utf-8")
    bad_payload = {
        "meta": {"departments": {"GAD": "Verwaltung"}},
        "staff": [{"id": "X", "allocation": {"FOO": 1.0}}],
    }
    monkeypatch.setattr(
        "pipeline.staff_fetch._read_with_fallback",
        lambda tid: (json.dumps(bad_payload).encode(), "/x"),
    )
    with pytest.raises(PexcomValidationError):
        sync_staff_snapshot(
            snapshot, tenant_id="test", cost_center_ids={"GAD"}, allow_offline=False
        )


def test_no_cost_center_ids_skips_validation(tmp_path: Path, monkeypatch):
    """Migrations-Hilfe: ohne cost_center_ids wird nicht validiert (alter Aufrufer)."""
    snapshot = tmp_path / "staff.json"
    snapshot.write_text("{}", encoding="utf-8")
    payload = {"meta": {"departments": {}}, "staff": []}
    monkeypatch.setattr(
        "pipeline.staff_fetch._read_with_fallback",
        lambda tid: (json.dumps(payload).encode(), "/x"),
    )
    result = sync_staff_snapshot(snapshot, tenant_id="test")
    assert result == payload


def test_valid_payload_overwrites_snapshot(tmp_path: Path, monkeypatch):
    snapshot = tmp_path / "staff.json"
    snapshot.write_text("{}", encoding="utf-8")
    payload = _valid_payload()
    monkeypatch.setattr(
        "pipeline.staff_fetch._read_with_fallback",
        lambda tid: (json.dumps(payload).encode(), "/data/demo-gmbh/pexcom/current.json"),
    )
    result = sync_staff_snapshot(
        snapshot, tenant_id="demo-gmbh", cost_center_ids={"GAD", "EW", "EE"}
    )
    assert result == payload
    on_disk = json.loads(snapshot.read_text(encoding="utf-8"))
    assert on_disk == payload
