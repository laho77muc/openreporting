"""
worker.py — reporting-pipeline-worker
=====================================

FastAPI-Worker, der nach Trigger-Events die Multi-Tenant-Reporting-Pipeline
neu baut und Outputs ins Storage-Volume kopiert.

Der Vorgänger-Worker hat ein separates Single-Tenant-
Repo geklont und ``pipeline/build_dashboard.py`` als Subprozess gestartet
(legacy). Seit Session E (Repo-Restrukturierung) liegt die Pipeline direkt
gebündelt im Image — kein git-clone mehr — und wir rufen den Multi-Tenant-
Orchestrator ``scripts/build_all_tenants.py`` auf.

Endpoints
---------
- POST /trigger     — Body optional ``{"source": "...", "tenant": "<tid>"}``.
                      ``tenant`` filtert auf einen einzelnen Build (sonst alle).
                      Plant einen Build (debounced 10 s). Returnt 202 sofort.
- GET  /status      — Aktuelle Build-Info (running? letzter Build OK?).
- GET  /healthz     — Liveness-Probe (200 OK, immer).

Build-Schritte
--------------
1. ``python -m scripts.build_all_tenants [--only <tid>]`` aus ``$PIPELINE_ROOT``.
   Der Orchestrator iteriert über alle Mandanten unter
   ``$REPORTING_TENANTS_ROOT`` (Default: ``/data``), liest tenant.json + SuSa
   pro Tenant und schreibt Dashboard + Validation-Snapshot nach
   ``$REPORTING_OUT/<srv_name>/reporting/<entity>/`` (Default ``/srv``).
2. Status nach ``$STATUS_PATH`` schreiben (atomisch).

Concurrency
-----------
- Ein Build aktiv (asyncio.Lock).
- Maximal ein "pending"-Build queued (Debounce 10 s).
- Trigger während laufendem Build → setzt Pending-Flag, hängt einen weiteren
  Build hinten dran.

Fehlerverhalten
---------------
- Build-Step failed: status="error", existierende Outputs bleiben unangetastet.
  Die nächste Trigger-Welle versucht es erneut.
- Beim Container-Start: optionaler synchroner Initial-Build (env
  ``REPORTING_INITIAL_BUILD=0`` zum Deaktivieren).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

# ── Konfiguration via env ────────────────────────────────────────────────
PIPELINE_ROOT = Path(os.environ.get("PIPELINE_ROOT", "/app"))
STATUS_PATH = Path(os.environ.get("REPORTING_STATUS_PATH", "/data/reporting/build_status.json"))
DEBOUNCE_SECONDS = float(os.environ.get("REPORTING_DEBOUNCE_SECONDS", "10"))
INITIAL_BUILD = os.environ.get("REPORTING_INITIAL_BUILD", "1") not in ("", "0", "false", "False")
INITIAL_BUILD_TIMEOUT = float(os.environ.get("REPORTING_INITIAL_BUILD_TIMEOUT", "180"))
PIPELINE_TIMEOUT = float(os.environ.get("REPORTING_PIPELINE_TIMEOUT", "600"))

# ── Logging ──────────────────────────────────────────────────────────────
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("worker")

# ── Build-State (in-process) ─────────────────────────────────────────────
_build_lock = asyncio.Lock()
_pending_trigger: dict | None = None  # nächste Welle, falls einer während Build kommt
_state: dict = {
    "status": "idle",
    "started_at": None,
    "finished_at": None,
    "duration_s": None,
    "last_trigger": None,
    "last_tenant": None,
    "last_error": None,
}


def _now_iso() -> str:
    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def _write_status() -> None:
    try:
        STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATUS_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(_state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATUS_PATH)
    except Exception as exc:
        log.warning("status persist failed: %s", exc)


def _do_build(trigger_source: str, tenant: str | None) -> None:
    """Synchroner Build-Lauf via build_all_tenants. Mutiert _state."""
    global _state
    started = datetime.utcnow()
    _state.update(
        {
            "status": "running",
            "started_at": _now_iso(),
            "finished_at": None,
            "duration_s": None,
            "last_trigger": trigger_source,
            "last_tenant": tenant,
            "last_error": None,
        }
    )
    _write_status()

    cmd = [sys.executable, "-m", "scripts.build_all_tenants"]
    if tenant:
        cmd += ["--only", tenant]

    try:
        log.info("[build] $ %s (cwd=%s)", " ".join(cmd), PIPELINE_ROOT)
        res = subprocess.run(
            cmd,
            cwd=str(PIPELINE_ROOT),
            env=os.environ.copy(),
            capture_output=True,
            text=True,
            timeout=PIPELINE_TIMEOUT,
        )
        if res.stdout:
            log.info("[build] %s", res.stdout.strip())
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip()
            if len(err) > 1500:
                err = err[:1500] + "...[truncated]"
            raise RuntimeError(f"build_all_tenants failed (exit {res.returncode}): {err}")

        finished = datetime.utcnow()
        _state.update(
            {
                "status": "ok",
                "finished_at": finished.isoformat() + "Z",
                "duration_s": round((finished - started).total_seconds(), 2),
            }
        )
        log.info(
            "✓ Build OK in %.1fs (tenant=%s, src=%s)",
            _state["duration_s"],
            tenant or "ALL",
            trigger_source,
        )

    except Exception as exc:
        finished = datetime.utcnow()
        _state.update(
            {
                "status": "error",
                "finished_at": finished.isoformat() + "Z",
                "duration_s": round((finished - started).total_seconds(), 2),
                "last_error": str(exc),
            }
        )
        log.error(
            "✗ Build FAILED in %.1fs (tenant=%s, src=%s): %s",
            _state["duration_s"],
            tenant or "ALL",
            trigger_source,
            exc,
        )
    finally:
        _write_status()


async def _build_with_debounce(initial: dict) -> None:
    """Debounce-Welle: sammeln, Lock holen, Build, ggf. Nachschlag."""
    global _pending_trigger
    await asyncio.sleep(DEBOUNCE_SECONDS)

    while True:
        async with _build_lock:
            payload = _pending_trigger or initial
            _pending_trigger = None
            await asyncio.to_thread(
                _do_build, payload.get("source", "unknown"), payload.get("tenant")
            )
        if _pending_trigger is None:
            return
        initial = _pending_trigger
        _pending_trigger = None


# ── FastAPI ──────────────────────────────────────────────────────────────
app = FastAPI(title="reporting-pipeline-worker")
_debounce_task: asyncio.Task | None = None


@app.on_event("startup")
async def _on_startup():
    log.info(
        "worker startup, PIPELINE_ROOT=%s STATUS=%s TENANTS_ROOT=%s OUT=%s",
        PIPELINE_ROOT,
        STATUS_PATH,
        os.environ.get("REPORTING_TENANTS_ROOT", "/data (default)"),
        os.environ.get("REPORTING_OUT", "/srv (default)"),
    )
    if not INITIAL_BUILD:
        log.info("REPORTING_INITIAL_BUILD=0 → skip initial build")
        return
    log.info("Running initial build (timeout %.0fs)…", INITIAL_BUILD_TIMEOUT)
    try:
        await asyncio.wait_for(
            asyncio.to_thread(_do_build, "startup", None),
            timeout=INITIAL_BUILD_TIMEOUT,
        )
    except asyncio.TimeoutError:
        log.error("Initial build timed out after %.0fs", INITIAL_BUILD_TIMEOUT)


@app.post("/trigger")
async def trigger(request: Request):
    """Plant einen Build. Body optional: ``{"source": "...", "tenant": "<tid>"}``."""
    global _debounce_task, _pending_trigger
    payload: dict = {"source": "unknown", "tenant": None}
    try:
        body = await request.json()
        if isinstance(body, dict):
            if "source" in body:
                payload["source"] = str(body["source"])[:64]
            if body.get("tenant"):
                payload["tenant"] = str(body["tenant"])[:64]
    except Exception:
        pass

    if _debounce_task is None or _debounce_task.done():
        log.info(
            "trigger received (source=%s, tenant=%s) → debounce window starts",
            payload["source"],
            payload["tenant"],
        )
        _debounce_task = asyncio.create_task(_build_with_debounce(payload))
    else:
        log.info(
            "trigger received (source=%s, tenant=%s) → coalesced into running window",
            payload["source"],
            payload["tenant"],
        )
        _pending_trigger = payload

    return JSONResponse(
        {"accepted": True, **payload, "current_status": _state["status"]},
        status_code=202,
    )


@app.get("/status")
async def status():
    return _state


@app.get("/healthz")
async def healthz():
    return {"ok": True}
