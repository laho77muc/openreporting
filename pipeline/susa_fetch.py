"""
susa_fetch.py
-------------
Holt SuSa-CSVs eines Tenants+Entity aus dem Reporting-Storage-Container
und synchronisiert sie in den lokalen SuSa-Ordner des Tenants.

Storage-Layout hängt davon ab, ob der Tenant mehrere Entities hat:
  • Single-Entity-Tenants: ``/data/<tenant_id>/susa/*.csv`` (flat)
    →  lokal ``Tenants/<tenant_id>/susa/*.csv``
  • Multi-Entity-Tenants: ``/data/<tenant_id>/susa/<entity_id>/*.csv``
    →  lokal ``Tenants/<tenant_id>/susa/<entity_id>/*.csv``

Der Aufrufer (``pipeline.run``) gibt über ``is_multi_entity`` an, welche
Variante zu nutzen ist — die Entscheidung fällt in ``TenantConfig``.

Hintergrund: neue SuSa-CSVs werden im Admin (`/reporting/admin/`)
hochgeladen und landen im Storage-Volume pro Tenant/Entity. Damit
`pipeline/run.py` sie verarbeitet, müssen sie als lokale Dateien vorliegen.
Dieser Sync ist die Brücke.

Sync-Semantik:
  • Server ist die Quelle für Dateien, die per Admin gepflegt werden.
  • Remote → Local: alle Remote-CSVs werden geladen; bei inhaltlicher
    Abweichung wird lokal überschrieben (so funktionieren Git-Diffs).
  • Local-only: bleibt unangetastet (dev kann SuSas auch direkt
    `cp` ins Repo legen, das soll nicht gelöscht werden).
  • Remote-only ohne Match im erwarteten Schema → ignoriert (zur
    Sicherheit, falls Storage mal fremd-befüllt wird).

Fallback: SSH/Docker nicht erreichbar → Pipeline läuft offline mit dem
vorhandenen lokalen Snapshot weiter (analog `staff_fetch.py`).

Aufruf-Beispiel:
    from pipeline.susa_fetch import local_susa_dir, sync_susa_snapshot
    target = local_susa_dir("demo-gmbh", "DEMO", is_multi_entity=False)
    sync_susa_snapshot(target, tenant_id="demo-gmbh",
                       entity_id="DEMO", is_multi_entity=False)
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from pipeline._remote import LOCAL_MODE, RemoteUnavailable, read_container_file

# Muss zur Dateinamensprüfung des Storage-Backends (SUSA_FILENAME_RE) passen.
SUSA_FILENAME_RE = re.compile(r"^SUSA_\d{4,8}_\d{4,8}_\d{8}_(?:[1-9]|1[0-2])(?:_pf)?\.csv$")

SSH_HOST = os.environ.get("REPORTING_SSH_HOST", "")
CONTAINER = os.environ.get("REPORTING_STORAGE_CONTAINER", "reporting-storage")
SSH_TIMEOUT = int(os.environ.get("REPORTING_SSH_TIMEOUT", "10"))


def _remote_susa_dir(tenant_id: str, entity_id: str, *, is_multi_entity: bool) -> str:
    """Single-Entity: flat unter ``susa/``. Multi-Entity: Subfolder je Entity."""
    if is_multi_entity:
        return f"/data/{tenant_id}/susa/{entity_id}"
    return f"/data/{tenant_id}/susa"


def local_susa_dir(tenant_id: str, entity_id: str, *, is_multi_entity: bool) -> Path:
    """Spiegel zu ``_remote_susa_dir`` für lokale Snapshots.

    Liefert das Verzeichnis ``Tenants/<tid>/susa[/<entity>]`` (Lokal) bzw.
    ``/data/<tid>/susa[/<entity>]`` (Container) — je nach Resolution in
    ``pipeline._paths.tenants_root()``.
    """
    from pipeline._paths import tenant_susa_root

    root = tenant_susa_root(tenant_id)
    return root / entity_id if is_multi_entity else root


def _list_remote_susas(remote_dir: str) -> list[str]:
    """
    Listet `*.csv` im Remote-SuSa-Ordner; gefiltert nach Schema.
    Local-Mode: direkter Filesystem-Glob; SSH-Mode: ssh + docker exec ls.
    """
    if LOCAL_MODE:
        try:
            entries = list(Path(remote_dir).glob("*.csv"))
        except (FileNotFoundError, PermissionError, OSError) as exc:
            raise RemoteUnavailable(f"local list {remote_dir}: {exc}") from exc
        return sorted(p.name for p in entries if SUSA_FILENAME_RE.match(p.name))

    try:
        raw = subprocess.check_output(
            [
                "ssh",
                "-o",
                "ConnectTimeout=5",
                "-o",
                "BatchMode=yes",
                SSH_HOST,
                f"docker exec {CONTAINER} sh -c 'ls -1 {remote_dir}/*.csv 2>/dev/null || true'",
            ],
            stderr=subprocess.DEVNULL,
            timeout=SSH_TIMEOUT,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError) as exc:
        raise RemoteUnavailable(str(exc)) from exc

    names = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        name = Path(line.strip()).name
        if name and SUSA_FILENAME_RE.match(name):
            names.append(name)
    return sorted(names)


def sync_susa_snapshot(
    local_dir: Path,
    *,
    tenant_id: str,
    entity_id: str,
    is_multi_entity: bool,
    allow_offline: bool = True,
) -> dict:
    """
    Sync-Flow:
      1. Liste Remote-SuSas via SSH+ls.
      2. Lade jede Remote-Datei; schreibe lokal nur, wenn fehlt oder Inhalt ≠.
      3. Bei SSH-Fehler: still durchlaufen (offline-fähig), wenn allow_offline.

    Returns: dict mit Statistiken (n_remote, n_downloaded, n_unchanged,
    n_local_only, n_skipped_invalid).
    """
    remote_dir = _remote_susa_dir(tenant_id, entity_id, is_multi_entity=is_multi_entity)
    try:
        remote_names = _list_remote_susas(remote_dir)
        # Fallback für Single-Entity-Tenants: das Admin-UI legt SuSa-Uploads
        # in Einzelfällen unter ``<susa>/<entity>/`` ab (Multi-Entity-Schema),
        # obwohl tenant.json nur eine Entity führt → flat ist leer,
        # Subdir hat CSVs. Bei Multi-Entity bleibt der strikte Pfad, damit
        # keine Fremdentitäten durchrutschen.
        if not remote_names and not is_multi_entity:
            fallback_dir = f"{remote_dir}/{entity_id}"
            try:
                fallback_names = _list_remote_susas(fallback_dir)
            except RemoteUnavailable:
                fallback_names = []
            if fallback_names:
                print(
                    f"  ℹ  SuSa-Fallback: nutze {fallback_dir} "
                    f"(flat {remote_dir} leer, Entity-Subdir enthält {len(fallback_names)} CSVs)"
                )
                remote_dir = fallback_dir
                remote_names = fallback_names
    except RemoteUnavailable as exc:
        if not allow_offline:
            raise
        print(
            f"  ⚠  Live-SuSa-Sync nicht erreichbar ({type(exc).__name__}), nutze lokalen Snapshot {local_dir}"
        )
        local_count = len(list(local_dir.glob("SUSA_*.csv"))) if local_dir.exists() else 0
        return {
            "n_remote": 0,
            "n_downloaded": 0,
            "n_unchanged": 0,
            "n_local_only": local_count,
            "n_skipped_invalid": 0,
            "downloaded_names": [],
            "offline": True,
        }

    local_dir.mkdir(parents=True, exist_ok=True)
    stats = {
        "n_remote": len(remote_names),
        "n_downloaded": 0,
        "n_unchanged": 0,
        "n_local_only": 0,
        "n_skipped_invalid": 0,
        # Konkrete Dateinamen, die diese Sync-Runde lokal geschrieben hat.
        # Wird vom Auto-Commit in run.py als Stage-Liste verwendet, damit
        # ausschließlich die gesyncten Files in den Commit wandern (und nicht
        # z. B. lokal manipulierte CSVs, die der Dev zu Testzwecken geändert hat).
        "downloaded_names": [],
        "offline": False,
    }

    # Remote → Local
    for name in remote_names:
        try:
            remote_bytes = read_container_file(f"{remote_dir}/{name}")
        except RemoteUnavailable as exc:
            print(f"  ⚠  SuSa {name}: Download fehlgeschlagen ({exc}), übersprungen")
            stats["n_skipped_invalid"] += 1
            continue

        local_path = local_dir / name
        if local_path.exists() and local_path.read_bytes() == remote_bytes:
            stats["n_unchanged"] += 1
        else:
            local_path.write_bytes(remote_bytes)
            stats["n_downloaded"] += 1
            stats["downloaded_names"].append(name)

    # Statistik: Local-only (im Repo aber nicht auf Server)
    local_names = {p.name for p in local_dir.glob("SUSA_*.csv") if SUSA_FILENAME_RE.match(p.name)}
    stats["n_local_only"] = len(local_names - set(remote_names))

    msg_parts = [f"{stats['n_remote']} remote"]
    if stats["n_downloaded"]:
        msg_parts.append(f"{stats['n_downloaded']} neu/aktualisiert")
    if stats["n_unchanged"]:
        msg_parts.append(f"{stats['n_unchanged']} unverändert")
    if stats["n_local_only"]:
        msg_parts.append(f"{stats['n_local_only']} nur lokal (kein Sync)")
    print(f"  ✓  SuSa-Sync: {', '.join(msg_parts)}")
    return stats
