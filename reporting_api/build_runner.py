"""
build_runner.py
---------------
Reicht den „Build jetzt"-Button der Admin-Oberfläche an den Pipeline-Worker
weiter (``POST <worker>/trigger`` mit ``{"tenant": <tid>}``) und liest dessen
Status (``GET <worker>/status``).

Warum nicht mehr als Subprozess im API-Container? Dort fehlen das
Ausgabe-Volume (``/app/data``) und die Personal-Mounts. Ein Build aus der API
schrieb seine Monatsdateien in den flüchtigen Container, ohne Personaldaten,
und lief am Lock des Workers vorbei, also womöglich parallel zum Timer-Lauf.
Der Worker hat genau eine Warteschlange (Lock + Entprellung) für Timer und
Button.

Mandantentrennung: Der Worker-Status ist global. Wer welchen Lauf ausgelöst
hat und die Fehlermeldung eines Laufs gibt die API nur an den Mandanten
weiter, der ihn angestoßen hat; alle anderen sehen nur Zustand und Zeiten.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request

log = logging.getLogger("reporting-api.build")

WORKER_URL = os.environ.get("REPORTING_WORKER_URL", "http://reporting-pipeline-worker:8001").rstrip(
    "/"
)
TIMEOUT_S = float(os.environ.get("REPORTING_WORKER_TIMEOUT", "5"))

# Felder, die die Admin-Oberfläche liest (siehe dashboard/admin/index.html).
_PUBLIC_FIELDS = ("status", "started_at", "finished_at", "duration_s")


class WorkerUnavailable(Exception):
    """Worker nicht erreichbar oder Antwort unbrauchbar."""


def _request(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        WORKER_URL + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data else {},
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            return json.loads(resp.read() or b"{}")
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise WorkerUnavailable(f"{method} {WORKER_URL}{path}: {exc}") from exc


def _source(tenant_id: str, actor: str) -> str:
    return f"admin:{tenant_id}:{actor}"


def trigger(tenant_id: str, actor: str = "?") -> dict:
    """Stößt einen Lauf nur für ``tenant_id`` an. Der Worker entprellt und
    reiht ein, ein zweiter Klick während eines Laufs ist also unschädlich."""
    res = _request("POST", "/trigger", {"tenant": tenant_id, "source": _source(tenant_id, actor)})
    log.info("trigger tenant=%s actor=%s → %s", tenant_id, actor, res.get("current_status"))
    return {"ok": True, "queued": bool(res.get("accepted", True)), "tenant": tenant_id}


def status_for(tenant_id: str) -> dict:
    """Worker-Status, auf das zugeschnitten, was ``tenant_id`` sehen darf."""
    raw = _request("GET", "/status")
    out = {k: raw.get(k) for k in _PUBLIC_FIELDS}
    last_tenant = raw.get("last_tenant")
    source = raw.get("last_trigger") or ""
    own = isinstance(source, str) and source.startswith(f"admin:{tenant_id}:")
    if own:
        out["last_trigger"] = {"by": source.split(":", 2)[2], "tenant": tenant_id}
    elif last_tenant in (None, tenant_id) and not source.startswith("admin:"):
        out["last_trigger"] = source  # z. B. "systemd-timer", "startup"
    else:
        out["last_trigger"] = None
    if raw.get("last_error"):
        out["last_error"] = (
            raw["last_error"]
            if own or last_tenant == tenant_id
            else "Build fehlgeschlagen (Details im Worker-Log)"
        )
    else:
        out["last_error"] = None
    return out
