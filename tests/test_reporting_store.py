"""reporting_store: Pfade, Layouts und ID-Prüfung."""

from __future__ import annotations

import pytest

from reporting_store import InvalidId, Output, Tenants


def test_tenant_layouts(tmp_path):
    flat, split = Tenants(tmp_path, "flat"), Tenants(tmp_path, "split")
    assert flat.config_file("acme", "tenant.json") == tmp_path / "acme" / "tenant.json"
    assert split.config_file("acme", "tenant.json") == tmp_path / "acme" / "config" / "tenant.json"
    assert flat.susa_dir("acme") == tmp_path / "acme" / "susa"
    assert flat.susa_dir("acme", "HOL") == tmp_path / "acme" / "susa" / "HOL"
    assert flat.pexcom_file("acme") == tmp_path / "acme" / "pexcom" / "current.json"


def test_tenant_ids_need_tenant_json(tmp_path):
    (tmp_path / "acme").mkdir()
    (tmp_path / "acme" / "tenant.json").write_text("{}")
    (tmp_path / "leer").mkdir()
    (tmp_path / "_assets").mkdir()
    assert Tenants(tmp_path).tenant_ids() == ["acme"]


def test_output_layout_and_periods(tmp_path):
    out = Output(tmp_path)
    f = out.guv_file("acme", "HOL", 2026, 3)
    assert f == tmp_path / "guv" / "acme" / "HOL" / "2026_03.json"
    f.parent.mkdir(parents=True)
    for name in ("2026_03.json", "2025_12.json", "notiz.json"):
        (f.parent / name).write_text("{}")
    assert out.periods("acme", "HOL") == [(2025, 12), (2026, 3)]
    assert out.periods("acme", "OPA") == []
    assert out.dashboard_file("acme", "HOL") == tmp_path / "dashboard" / "acme" / "HOL.json"
    assert out.validation_file("acme", "HOL") == tmp_path / "validation" / "acme" / "HOL.json"
    assert out.last_run_file("acme") == tmp_path / "last_run" / "acme.json"
    assert out.personnel_dir("acme") == tmp_path / "personnel" / "acme"


@pytest.mark.parametrize("bad", ["../etc", "a/b", "", ".hidden", "x" * 65, "a b"])
def test_bad_tenant_ids(tmp_path, bad):
    with pytest.raises(InvalidId):
        Tenants(tmp_path).dir(bad)
    with pytest.raises(InvalidId):
        Output(tmp_path).last_run_file(bad)


@pytest.mark.parametrize("bad", ["../HOL", "HOL/x", "", "_next"])
def test_bad_entity_ids(tmp_path, bad):
    with pytest.raises(InvalidId):
        Output(tmp_path).guv_dir("acme", bad)
