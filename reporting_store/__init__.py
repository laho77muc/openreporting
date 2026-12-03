"""reporting_store — wo welche Datei liegt.

Die einzige Stelle, die die Ablage von OpenReporting kennt. Pipeline,
Reporting-API und MCP-Server holen ihre Pfade hier, statt sie selbst
zusammenzusetzen. Das Modul liefert nur Pfade und prüft IDs; lesen und
schreiben tun die Aufrufer.

Zwei Ablagen:

``Tenants`` — Mandantendaten, gepflegt über die API::

    <root>/<tid>/tenant.json                 (Layout "flat", Volume /data)
    <root>/<tid>/config/tenant.json          (Layout "split", Repo mit .gitignore je Datei)
    …/reporting_overrides.json, drivers.json, staff.json, favicon.png  (wie tenant.json)
    <root>/<tid>/susa/[<entity>/]*.csv
    <root>/<tid>/pexcom/current.json
    <root>/<tid>/backups/

``Output`` — Ausgabe der Pipeline (``data/`` des Workers)::

    <root>/guv/<tid>/<entity>/<YYYY>_<MM>.json
    <root>/personnel/<tid>/<entity>.json
    <root>/dashboard/<tid>/<entity>.json
    <root>/validation/<tid>/<entity>.json
    <root>/last_run/<tid>.json
"""

from __future__ import annotations

import re
from pathlib import Path

__all__ = ["InvalidId", "Output", "Tenants", "validate_entity_id", "validate_tenant_id"]

_TENANT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_ENTITY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
_PERIOD_FILE = re.compile(r"^(\d{4})_(\d{2})\.json$")


class InvalidId(ValueError):
    """Mandanten- oder Gesellschafts-ID, die nicht in einen Pfad darf."""


def validate_tenant_id(tenant_id: str) -> str:
    if not isinstance(tenant_id, str) or not _TENANT_ID.match(tenant_id):
        raise InvalidId(f"Unzulässige Mandanten-ID: {tenant_id!r}")
    return tenant_id


def validate_entity_id(entity_id: str) -> str:
    if not isinstance(entity_id, str) or not _ENTITY_ID.match(entity_id):
        raise InvalidId(f"Unzulässige Gesellschafts-ID: {entity_id!r}")
    return entity_id


class Tenants:
    """Mandantendaten unter ``root``. ``layout`` ist ``flat`` (Volume) oder
    ``split`` (Konfiguration in ``config/``)."""

    def __init__(self, root: Path | str, layout: str = "flat") -> None:
        if layout not in ("flat", "split"):
            raise ValueError(f"layout muss flat oder split sein, nicht {layout!r}")
        self.root = Path(root)
        self.layout = layout

    def dir(self, tenant_id: str) -> Path:
        return self.root / validate_tenant_id(tenant_id)

    def config_file(self, tenant_id: str, name: str) -> Path:
        """tenant.json, reporting_overrides.json, drivers.json, staff.json, favicon.png."""
        base = self.dir(tenant_id)
        return (base / name) if self.layout == "flat" else (base / "config" / name)

    def susa_dir(self, tenant_id: str, entity_id: str | None = None) -> Path:
        base = self.dir(tenant_id) / "susa"
        return base if entity_id is None else base / validate_entity_id(entity_id)

    def pexcom_file(self, tenant_id: str) -> Path:
        return self.dir(tenant_id) / "pexcom" / "current.json"

    def backups_dir(self, tenant_id: str) -> Path:
        return self.dir(tenant_id) / "backups"

    def tenant_ids(self) -> list[str]:
        """Alle Mandanten mit einer tenant.json."""
        if not self.root.is_dir():
            return []
        out = []
        for child in sorted(self.root.iterdir()):
            if child.is_dir() and _TENANT_ID.match(child.name):
                if self.config_file(child.name, "tenant.json").is_file():
                    out.append(child.name)
        return out


class Output:
    """Ausgabe der Pipeline unter ``root`` (das ``data/`` des Workers)."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)

    def guv_tenant_dir(self, tenant_id: str) -> Path:
        return self.root / "guv" / validate_tenant_id(tenant_id)

    def guv_dir(self, tenant_id: str, entity_id: str) -> Path:
        return self.guv_tenant_dir(tenant_id) / validate_entity_id(entity_id)

    def guv_file(self, tenant_id: str, entity_id: str, year: int, month: int) -> Path:
        return self.guv_dir(tenant_id, entity_id) / f"{year:04d}_{month:02d}.json"

    def periods(self, tenant_id: str, entity_id: str) -> list[tuple[int, int]]:
        """(Jahr, Monat) aller vorhandenen Monatsdateien, aufsteigend."""
        d = self.guv_dir(tenant_id, entity_id)
        if not d.is_dir():
            return []
        found = []
        for f in d.iterdir():
            m = _PERIOD_FILE.match(f.name)
            if m:
                found.append((int(m.group(1)), int(m.group(2))))
        return sorted(found)

    def personnel_dir(self, tenant_id: str) -> Path:
        return self.root / "personnel" / validate_tenant_id(tenant_id)

    def dashboard_file(self, tenant_id: str, entity_id: str) -> Path:
        return (
            self.root
            / "dashboard"
            / validate_tenant_id(tenant_id)
            / f"{validate_entity_id(entity_id)}.json"
        )

    def validation_file(self, tenant_id: str, entity_id: str) -> Path:
        return (
            self.root
            / "validation"
            / validate_tenant_id(tenant_id)
            / f"{validate_entity_id(entity_id)}.json"
        )

    def last_run_file(self, tenant_id: str) -> Path:
        return self.root / "last_run" / f"{validate_tenant_id(tenant_id)}.json"
