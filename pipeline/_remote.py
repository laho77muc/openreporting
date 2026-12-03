"""
_remote.py
----------
Helper zum Lesen Container-interner Dateien im Reporting-Storage (generisch,
mandantenfähig). Zwei Modi:

1. **SSH-Mode (Default, Dev-Mac):** SSH+docker exec auf den Server.
   Steuerbar via REPORTING_SSH_HOST (z.B. `root@vps.example.tld`).

2. **Local-Mode (Worker-Container):** wenn `REPORTING_LOCAL_MODE=1` gesetzt ist,
   liest direkt aus dem Filesystem. Voraussetzung: das Storage-Volume ist im
   Container unter dem gleichen Pfad gemountet (typisch `reporting-data:/data:ro`).

Beide Modi werfen `RemoteUnavailable` bei Fehler — Caller-Code (staff_fetch,
susa_fetch, tenant_config) sieht nur diesen einen Fehlertyp und kann fallback
auf Snapshots/Defaults.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

LOCAL_MODE = bool(os.environ.get("REPORTING_LOCAL_MODE"))
SSH_HOST = os.environ.get("REPORTING_SSH_HOST", "")
CONTAINER = os.environ.get("REPORTING_STORAGE_CONTAINER", "reporting-storage")
SSH_TIMEOUT = int(os.environ.get("REPORTING_SSH_TIMEOUT", "10"))


class RemoteUnavailable(Exception):
    """Zugriff auf Reporting-Storage fehlgeschlagen (SSH down, Datei fehlt, …)."""


def _read_local(remote_path: str) -> bytes:
    """Local-Mode: Datei direkt vom Filesystem (Volume-Mount)."""
    try:
        return Path(remote_path).read_bytes()
    except (FileNotFoundError, IsADirectoryError, PermissionError, OSError) as exc:
        raise RemoteUnavailable(f"local read {remote_path}: {exc}") from exc


def _read_ssh(remote_path: str) -> bytes:
    """SSH-Mode: ssh <host> 'docker exec <container> cat <path>'."""
    if not SSH_HOST:
        raise RemoteUnavailable("REPORTING_SSH_HOST nicht gesetzt (und REPORTING_LOCAL_MODE aus)")
    try:
        return subprocess.check_output(
            [
                "ssh",
                "-o",
                "ConnectTimeout=5",
                "-o",
                "BatchMode=yes",
                SSH_HOST,
                f"docker exec {CONTAINER} cat {remote_path}",
            ],
            stderr=subprocess.DEVNULL,
            timeout=SSH_TIMEOUT,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError) as exc:
        raise RemoteUnavailable(str(exc)) from exc


def read_container_file(remote_path: str) -> bytes:
    """
    Liest Datei aus Reporting-Storage. Modus via REPORTING_LOCAL_MODE-Env.
    Raises RemoteUnavailable bei Fehler.
    """
    if LOCAL_MODE:
        return _read_local(remote_path)
    return _read_ssh(remote_path)
