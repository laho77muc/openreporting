"""
storage.py
----------
Dateizugriffe für den Admin-Backend-Service. Alles landet auf dem
`reporting_storage-data`-Volume, gemountet unter `/data` im Container.

Volume-Layout pro Tenant:

    /data/<tenant_id>/
        tenant.json                   # Schema v1; heute manuell gepflegt
        reporting_overrides.json      # was das Admin-UI zurückschreibt
        susa/                         # SuSa-CSVs
            SUSA_*.csv
        backups/                      # Vor-PUT-Snapshots
            reporting_overrides_<YYYYMMDDTHHMMSSZ>.json

API und Worker hängen dasselbe Volume ein. Die API schreibt Overrides und
SuSa, der Worker liest sie und schreibt nur seinen eigenen Status.

Atomicity: immer `.tmp` schreiben → `rename` auf Final. Backups sind
rotierend (N jüngste behalten, Rest löschen).
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from reporting_store import InvalidId, Tenants
from reporting_store import validate_entity_id as _validate_entity_id

# ── Konfiguration ────────────────────────────────────────────────────────

DATA_ROOT = Path(os.environ.get("REPORTING_API_DATA", "/data"))
OVERRIDES_BACKUPS_KEEP = int(os.environ.get("REPORTING_API_BACKUPS_KEEP", "20"))

# Obergrenze je SuSa-Datei. Eine Jahres-SuSa hat wenige hundert KB.
MAX_SUSA_BYTES = int(os.environ.get("REPORTING_API_MAX_SUSA_BYTES", str(20 * 1024 * 1024)))

# Subdir-Namen, die wir nicht als Tenant interpretieren (Robustheit gegen
# Müll im Volume).
_NON_TENANT_DIRS = {".git", "lost+found", "__pycache__"}


class StorageError(Exception):
    """Wrapper für IO-/Validierungsfehler. Trägt HTTP-Statushinweis."""

    def __init__(self, message: str, http_status: int = 500):
        super().__init__(message)
        self.http_status = http_status


@dataclass(frozen=True)
class SusaFile:
    name: str
    size: int
    mtime: str  # ISO-8601, ohne Mikrosekunden

    def to_dict(self) -> dict:
        return {"name": self.name, "size": self.size, "mtime": self.mtime}


# ── Tenant-Resolution ────────────────────────────────────────────────────


def known_tenants() -> list[str]:
    """Liste aller Tenant-Ordner im Volume (schnell, ohne validate)."""
    if not DATA_ROOT.is_dir():
        return []
    return sorted(
        p.name for p in DATA_ROOT.iterdir() if p.is_dir() and p.name not in _NON_TENANT_DIRS
    )


def _tenants() -> Tenants:
    # Bei jedem Aufruf neu: DATA_ROOT ist in Tests umsetzbar.
    return Tenants(DATA_ROOT, "flat")


def _path(make) -> Path:
    """Pfad aus reporting_store; unzulässige IDs werden zu 400."""
    try:
        return make()
    except InvalidId as exc:
        raise StorageError(str(exc), 400) from exc


def tenant_dir(tenant_id: str) -> Path:
    """Pfad zum Mandantenordner (ID geprüft). Er muss nicht existieren —
    PUT /api/data legt ihn bei Bedarf an."""
    return _path(lambda: _tenants().dir(tenant_id))


def config_file(tenant_id: str, name: str) -> Path:
    """tenant.json, reporting_overrides.json, at_to_skr03_mapping.json …"""
    return _path(lambda: _tenants().config_file(tenant_id, name))


# ── Atomic write helpers ─────────────────────────────────────────────────


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def _atomic_write_json(path: Path, payload: dict) -> None:
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    _atomic_write_bytes(path, raw)


def _now_utc_iso_compact() -> str:
    """`20260422T094133Z` — filesystem-safe timestamp."""
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


# ── Reporting-Overrides (Admin-UI-Config-Payload) ────────────────────────


def overrides_path(tenant_id: str) -> Path:
    return config_file(tenant_id, "reporting_overrides.json")


def read_overrides(tenant_id: str) -> dict:
    """Liest reporting_overrides.json; liefert {} wenn noch nichts gespeichert."""
    p = overrides_path(tenant_id)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise StorageError(f"reporting_overrides.json kaputt: {exc}", 500) from exc


def write_overrides(tenant_id: str, payload: dict, actor: str) -> dict:
    """Schreibt overrides atomar und hält ein Backup zurück.

    `actor` landet in einem `_meta`-Block, damit Audit-Log später möglich
    ist. Für MVP ist das einfach der Nutzer aus dem Authelia-Remote-User-
    Header (oder "?" wenn nichts gesetzt).
    """
    if not isinstance(payload, dict):
        raise StorageError("Body muss JSON-Objekt sein", 400)

    backups = _path(lambda: _tenants().backups_dir(tenant_id))
    backups.mkdir(parents=True, exist_ok=True)

    # 1. Bestehende Version sichern, falls vorhanden
    current = overrides_path(tenant_id)
    if current.exists():
        backup = backups / f"reporting_overrides_{_now_utc_iso_compact()}.json"
        shutil.copy2(current, backup)
        _prune_backups(backups, OVERRIDES_BACKUPS_KEEP)

    # 2. Meta-Block anflanschen (nicht-destruktiv — UI ignoriert unbekannte Keys)
    enriched = dict(payload)
    enriched["_meta"] = {
        "savedBy": actor or "?",
        "savedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }

    # 3. Atomic write
    _atomic_write_json(current, enriched)
    return enriched


def _prune_backups(dirpath: Path, keep: int) -> None:
    files = sorted(
        (p for p in dirpath.iterdir() if p.name.startswith("reporting_overrides_")),
        key=lambda p: p.name,  # Zeitstempel im Namen ⇒ lexikographisch = chronologisch
        reverse=True,
    )
    for old in files[keep:]:
        try:
            old.unlink()
        except OSError:
            pass


# ── SuSa-CSV-Verwaltung ──────────────────────────────────────────────────


def validate_entity_id(entity_id: str) -> None:
    """Nur das Format (reporting_store); ob die Gesellschaft in tenant.json
    existiert, weiß der Client und sendet sie mit."""
    _path(lambda: _validate_entity_id(entity_id))


def susa_dir(tenant_id: str, entity_id: str | None = None) -> Path:
    """Pfad zum SuSa-Ordner.

    • Single-Entity-Tenants: ``<tenant>/susa`` (entity_id=None)
    • Multi-Entity-Tenants:  ``<tenant>/susa/<entity>``

    Spiegelt `pipeline.susa_fetch._remote_susa_dir`.
    """
    return _path(lambda: _tenants().susa_dir(tenant_id, entity_id))


def list_susa(tenant_id: str, entity_id: str | None = None) -> list[SusaFile]:
    d = susa_dir(tenant_id, entity_id)
    if not d.is_dir():
        return []
    out: list[SusaFile] = []
    for p in sorted(d.iterdir()):
        if not p.is_file() or not p.name.lower().endswith(".csv"):
            continue
        st = p.stat()
        out.append(
            SusaFile(
                name=p.name,
                size=st.st_size,
                mtime=datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(
                    timespec="seconds"
                ),
            )
        )
    return out


_BROWSER_DUP_RE = re.compile(r" \(\d+\)(?=\.[^.]+$)")


def normalize_susa_name(name: str) -> str:
    """Strippt Browser-Duplikat-Suffix ``" (N)"`` vor der Extension.

    Why: Chrome/Safari hängen beim Re-Download desselben Files automatisch
    `" (1)"`, `" (2)"` an. Der Pipeline-Reader matcht das strikt-namen-Regex
    nicht, d.h. solche Uploads landen zwar im Storage, werden aber bei der
    nächsten Build-Runde ignoriert (siehe ``pipeline/susa_fetch.py``).
    Normalisieren beim Upload sorgt dafür, dass Duplikate das kanonische
    File überschreiben — was der User intuitiv erwartet.
    """
    return _BROWSER_DUP_RE.sub("", name)


def validate_susa_name(name: str) -> None:
    """Rejectet Path-Traversal und nicht-CSV-Dateien.

    Das strikte SUSA_…-Schema wird bewusst NICHT mehr server-seitig erzwungen —
    der Steuerberater-Export heißt oft anders (z.B. ``SuSa_März_2026.csv``
    oder ``datev_export_01.csv``). DATEV-10 liest
    die Periode aus dem CSV-Header, DATEV-8 braucht ``_<YYYY>MMDD_<M>``
    im Dateinamen — das Admin-UI warnt bei Abweichung, blockiert aber nicht.
    """
    if not name or "/" in name or "\\" in name or name.startswith("."):
        raise StorageError(f"Unzulässiger Dateiname: {name!r}", 400)
    if not name.lower().endswith(".csv"):
        raise StorageError(
            f"Nur .csv-Dateien erlaubt (bekommen: {name!r})",
            400,
        )


def write_susa(
    tenant_id: str,
    name: str,
    content: bytes,
    entity_id: str | None = None,
) -> tuple[SusaFile, bool]:
    """Schreibt die SuSa-CSV atomar. Rückgabe: (SusaFile, created).

    ``created`` ist ``True``, wenn die Datei neu angelegt wurde, und ``False``,
    wenn eine bestehende Datei ersetzt wurde — für UX-Feedback im Admin-UI.
    """
    name = normalize_susa_name(name)
    validate_susa_name(name)
    if len(content) > MAX_SUSA_BYTES:
        raise StorageError(f"{name!r} ist größer als {MAX_SUSA_BYTES // (1024 * 1024)} MB", 413)
    d = susa_dir(tenant_id, entity_id)
    d.mkdir(parents=True, exist_ok=True)
    target = d / name
    created = not target.exists()
    _atomic_write_bytes(target, content)
    st = target.stat()
    return (
        SusaFile(
            name=name,
            size=st.st_size,
            mtime=datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(
                timespec="seconds"
            ),
        ),
        created,
    )


def delete_susa(tenant_id: str, name: str, entity_id: str | None = None) -> bool:
    validate_susa_name(name)
    target = susa_dir(tenant_id, entity_id) / name
    if not target.exists():
        return False
    target.unlink()
    return True
