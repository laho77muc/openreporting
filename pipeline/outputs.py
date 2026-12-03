"""
outputs.py
----------
Pflege der Pipeline-Ausgaben unter ``data/``.

``prune_period_files`` entfernt Monatsdateien (``<YYYY>_<MM>.json``), zu denen
es keine Periode mehr gibt — etwa weil eine SuSa-Datei gelöscht oder ersetzt
wurde. Ohne das bleibt die alte Ausgabe liegen und das Dashboard zeigt einen
Monat, für den es keine Quelle mehr gibt.

``write_last_run`` legt nach einem erfolgreichen Build je Mandant
``data/last_run/<tenant_id>.json`` ab; der MCP-Server liest daraus, wie frisch
die Daten sind.

``copy_validation`` legt die ``reporting_validation.json`` eines Dashboards
(Personal je Kostenstelle) zusätzlich unter ``data/validation/<tenant_id>/
<entity>.json`` ab. Das Dashboard-Verzeichnis gehört dem Webserver; Abnehmer
wie der MCP-Server sollen nur das Ausgabe-Volume brauchen.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

from reporting_store import Output

_PERIOD_FILE = re.compile(r"^(\d{4})_(\d{2})\.json$")


def prune_period_files(folder: Path, keep_periods: Iterable[str]) -> list[str]:
    """Löscht ``<YYYY>_<MM>.json`` in ``folder``, deren Periode (``YYYY-MM``)
    nicht in ``keep_periods`` steht. Gibt die gelöschten Dateinamen zurück."""
    if not folder.is_dir():
        return []
    keep = set(keep_periods)
    removed: list[str] = []
    for f in sorted(folder.iterdir()):
        m = _PERIOD_FILE.match(f.name)
        if m and f"{m.group(1)}-{m.group(2)}" not in keep:
            f.unlink()
            removed.append(f.name)
    return removed


def write_last_run(data_dir: Path, tenant_id: str, entities: list[str]) -> Path:
    """Schreibt ``<data_dir>/last_run/<tenant_id>.json`` atomar."""
    target = Output(data_dir).last_run_file(tenant_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "tenant_id": tenant_id,
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "entities": entities,
    }
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)
    return target


def copy_validation(data_dir: Path, tenant_id: str, entity: str, src: Path) -> Path | None:
    """Kopiert ``src`` atomar nach ``<data_dir>/validation/<tenant_id>/<entity>.json``.
    Fehlt ``src``, bleibt eine alte Kopie stehen (None)."""
    if not src.is_file():
        return None
    target = Output(data_dir).validation_file(tenant_id, entity)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    shutil.copyfile(src, tmp)
    tmp.replace(target)
    return target
