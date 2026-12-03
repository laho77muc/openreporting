"""Tests für die Tenant-Pfad-Resolution in pipeline._paths.

Resolution-Logik ist Container-vs-Lokal-Unterscheidung; falsch hier
bedeutet: Pipeline liest aus dem falschen Verzeichnis. Hat in der
Vergangenheit zu silent-failures geführt.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pipeline import _paths


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """Stellt sicher, dass die Tests keine vorhandenen REPORTING_*-Env
    Vars sehen — sonst würden Default-Werte verschleiert."""
    for var in ("REPORTING_TENANTS_ROOT", "REPORTING_TENANTS_LAYOUT"):
        monkeypatch.delenv(var, raising=False)


def test_tenants_root_explicit_env_override(monkeypatch, tmp_path):
    """REPORTING_TENANTS_ROOT überschreibt alles."""
    monkeypatch.setenv("REPORTING_TENANTS_ROOT", str(tmp_path))
    assert _paths.tenants_root() == tmp_path


def test_layout_split_for_outer_tenants(monkeypatch, tmp_path):
    """Lokales Outer-Tenants/-Layout = split (config/-Subdir)."""
    monkeypatch.setenv("REPORTING_TENANTS_ROOT", str(tmp_path))
    assert _paths._layout_for(tmp_path) == "split"


def test_layout_flat_for_data_volume(monkeypatch):
    """Container-Volume /data ist flat (kein config/-Subdir)."""
    monkeypatch.setenv("REPORTING_TENANTS_ROOT", "/data")
    assert _paths._layout_for(Path("/data")) == "flat"


def test_layout_env_override_to_flat(monkeypatch, tmp_path):
    """REPORTING_TENANTS_LAYOUT=flat erzwingt flat auch außerhalb /data."""
    monkeypatch.setenv("REPORTING_TENANTS_ROOT", str(tmp_path))
    monkeypatch.setenv("REPORTING_TENANTS_LAYOUT", "flat")
    assert _paths._layout_for(tmp_path) == "flat"


def test_tenant_config_file_split(monkeypatch, tmp_path):
    monkeypatch.setenv("REPORTING_TENANTS_ROOT", str(tmp_path))
    p = _paths.tenant_config_file("acme", "tenant.json")
    assert p == tmp_path / "acme" / "config" / "tenant.json"


def test_tenant_config_file_flat(monkeypatch, tmp_path):
    monkeypatch.setenv("REPORTING_TENANTS_ROOT", str(tmp_path))
    monkeypatch.setenv("REPORTING_TENANTS_LAYOUT", "flat")
    p = _paths.tenant_config_file("acme", "tenant.json")
    assert p == tmp_path / "acme" / "tenant.json"


def test_tenant_susa_root_unaffected_by_layout(monkeypatch, tmp_path):
    """SuSa-Root ist immer <root>/<tid>/susa — egal ob flat oder split."""
    monkeypatch.setenv("REPORTING_TENANTS_ROOT", str(tmp_path))
    assert _paths.tenant_susa_root("acme") == tmp_path / "acme" / "susa"

    monkeypatch.setenv("REPORTING_TENANTS_LAYOUT", "flat")
    assert _paths.tenant_susa_root("acme") == tmp_path / "acme" / "susa"


def test_discover_tenant_ids_finds_split_layout(monkeypatch, tmp_path):
    """discover_tenant_ids() muss tenant.json in <tid>/config/ finden."""
    monkeypatch.setenv("REPORTING_TENANTS_ROOT", str(tmp_path))
    (tmp_path / "acme" / "config").mkdir(parents=True)
    (tmp_path / "acme" / "config" / "tenant.json").write_text("{}")
    (tmp_path / "no-config").mkdir()  # ohne tenant.json — wird ignoriert
    (tmp_path / ".hidden").mkdir()  # versteckte Dirs werden ignoriert

    assert _paths.discover_tenant_ids() == ["acme"]


def test_discover_tenant_ids_finds_flat_layout(monkeypatch, tmp_path):
    monkeypatch.setenv("REPORTING_TENANTS_ROOT", str(tmp_path))
    monkeypatch.setenv("REPORTING_TENANTS_LAYOUT", "flat")
    (tmp_path / "acme").mkdir()
    (tmp_path / "acme" / "tenant.json").write_text("{}")

    assert _paths.discover_tenant_ids() == ["acme"]
