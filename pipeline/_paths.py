"""
_paths.py
---------
Auflösung der Pfade zu Tenant-Daten (Configs + SuSa-CSVs).

Zwei Layouts:

  • **Container** (reporting-api / reporting-worker, Mount ``/data``):
      /data/<tid>/{tenant.json, staff.json, drivers.json, favicon.png,
                   reporting_overrides.json}
      /data/<tid>/susa/[<entity>/]*.csv
    — flach, weil das Storage-Volume älter ist als der `config/`-Split.

  • **Lokal** (Outer-Monorepo Dev-Workflow):
      <Programming>/Tenants/<tid>/config/{tenant.json, staff.json, ...}
      <Programming>/Tenants/<tid>/susa/[<entity>/]*.csv
    — Configs in `config/`-Subdir, damit `.gitignore` Secrets pro Datei
    selektieren kann (favicon.png + tenant.json getrackt, Rest ignored).

Resolution-Order für ``tenants_root()``:
  1. ENV ``REPORTING_TENANTS_ROOT`` — expliziter Override
  2. ``/data`` falls vorhanden — Container-Default
  3. ``<FR-Repo>/../../Tenants`` — Lokal-Default im Outer-Monorepo

Layout-Override per ENV ``REPORTING_TENANTS_LAYOUT`` (`flat`|`split`)
für Edge-Cases (z. B. Tests mit Volume-Layout in lokalem Verzeichnis).
"""

from __future__ import annotations

import os
from pathlib import Path

from reporting_store import InvalidId, Output, Tenants

_FR_ROOT = Path(__file__).resolve().parent.parent


def tenants_root() -> Path:
    explicit = os.environ.get("REPORTING_TENANTS_ROOT", "").strip()
    if explicit:
        return Path(explicit)
    container_root = Path("/data")
    if container_root.is_dir():
        return container_root
    return _FR_ROOT.parent.parent / "Tenants"


def _layout_for(root: Path) -> str:
    override = os.environ.get("REPORTING_TENANTS_LAYOUT", "").strip().lower()
    if override in ("flat", "split"):
        return override
    return "flat" if root == Path("/data") else "split"


def tenants() -> Tenants:
    """Mandantenablage mit dem passenden Layout (siehe reporting_store)."""
    root = tenants_root()
    return Tenants(root, _layout_for(root))


def output_root() -> Path:
    """Ausgabe der Pipeline: ``data/`` neben dem Code (im Worker /app/data)."""
    return _FR_ROOT / "data"


def output() -> Output:
    return Output(output_root())


def tenant_dir(tenant_id: str) -> Path:
    return tenants().dir(tenant_id)


def tenant_config_file(tenant_id: str, name: str) -> Path:
    """Pfad zu einer Config-Datei (tenant.json, staff.json, drivers.json,
    favicon.png, reporting_overrides.json) je nach Layout."""
    return tenants().config_file(tenant_id, name)


def tenant_susa_root(tenant_id: str) -> Path:
    """SuSa-Top-Level pro Tenant; bei Multi-Entity geht ``<entity_id>/``
    nochmal darunter."""
    return tenants().susa_dir(tenant_id)


def discover_tenant_ids() -> list[str]:
    """Liefert alle Tenant-IDs unter ``tenants_root()`` zurück, für die eine
    ``tenant.json`` existiert."""
    root = tenants_root()
    if not root.is_dir():
        return []
    out: list[str] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        try:
            if tenant_config_file(child.name, "tenant.json").is_file():
                out.append(child.name)
        except InvalidId:
            continue  # z. B. _assets/ — kein Mandant
    return out
