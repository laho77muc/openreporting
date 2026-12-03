"""Pytest-Konfig: Repo-Root, Beispiel-Mandanten und optional echte Mandanten.

Echte Mandantendaten liegen nie in diesem Repo. Wer lokal zusätzlich gegen
sie prüfen will, setzt ``OPENREPORTING_TENANTS_ROOT`` auf ein Verzeichnis im
Layout ``<tid>/config/tenant.json`` + ``<tid>/susa/``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def tenants_root() -> Path:
    """Verzeichnis mit echten Mandanten (optional, siehe Moduldoku)."""
    raw = os.environ.get("OPENREPORTING_TENANTS_ROOT", "").strip()
    if not raw or not Path(raw).is_dir():
        pytest.skip("OPENREPORTING_TENANTS_ROOT nicht gesetzt — echte Mandanten übersprungen")
    return Path(raw)


@pytest.fixture(scope="session")
def examples_dir() -> Path:
    return REPO_ROOT / "examples"


# pytest-Discovery soll auch ohne pip install funktionieren.
sys.path.insert(0, str(REPO_ROOT))


@pytest.fixture(autouse=True)
def _clear_tenant_cache():
    """Der TenantConfig-Loader cached pro tenant_id prozessweit. Ohne Reset
    zwischen Tests würde ein erfolgreicher Load die (De-)Validierung eines
    späteren Tests mit derselben tenant_id überspringen (z.B. mehrere Tests
    mit tenant_id 'x')."""
    from pipeline import tenant_config

    tenant_config._cache.clear()
    yield
    tenant_config._cache.clear()
