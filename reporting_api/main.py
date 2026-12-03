"""
main.py
-------
FastAPI-App für das Admin-Backend. Stellt die Endpoints bereit, die
`dashboard/admin/index.html` ruft:

    GET    /api/data                    — aktuelle Admin-Overrides
    PUT    /api/data                    — Admin-Overrides speichern
    GET    /api/susa                    — SuSa-Liste
    POST   /api/susa                    — SuSa-Upload (multipart)
    DELETE /api/susa/{name}             — SuSa löschen
    GET    /api/dashboard/{entity}      — Zahlen + Konfiguration eines Dashboards
    GET    /api/build_status            — Build-Status (vom Pipeline-Worker)
    POST   /api/build/trigger           — Build anstoßen (an den Pipeline-Worker)
    GET    /api/assets/{kind}           — Asset-Listing (Roh-CSVs, PDFs, Bilder)
    POST   /api/assets/{kind}           — Asset-Upload (multipart)
    GET    /api/assets/{kind}/object/{key:path}    — Asset-Download (bytes)
    DELETE /api/assets/{kind}/object/{key:path}    — Asset löschen
    GET    /healthz                     — Liveness

Multi-Tenant-Routing: Caddy setzt beim Reverse-Proxy den Header
`X-Tenant-Id` aus der Subdomain. Fehlt der Header → 400.

Multi-Entity: Header `X-Entity-Id` (optional) setzt den Asset-Scope bzw.
die SuSa-Sub-Partition. Wird zur `scope`-Komponente im Storage-Key.

Authentisierung: macht der vorgelagerte Authelia (forward-auth in Caddy).
Wir vertrauen dem Header `Remote-User` für Audit-Zwecke; fälschbar, aber
das Netz zwischen Caddy ↔ API läuft nur intern (Docker-Network).
"""

from __future__ import annotations

import json
import logging
import os
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from asset_storage import (
    AssetRef,
    AssetStorage,
    AssetStorageError,
    LocalAssetStorage,
    S3AssetStorage,
)
from reporting_api import asset_kinds, build_runner, storage
from reporting_store import InvalidId, Output

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("reporting-api")

app = FastAPI(
    title="reporting-api",
    description="Admin-Backend für /reporting/admin/",
    version="1.1.0",
)


# ── Helpers ──────────────────────────────────────────────────────────────


def _tenant(x_tenant_id: str | None) -> str:
    """Extrahiert die Tenant-ID aus dem Caddy-Header.

    CONTRACT (security-relevant): die Tenant-ID darf NUR aus dem
    `X-Tenant-Id`-Header kommen. Es gibt im gesamten API-Surface keinen
    Endpoint, der `tenant_id` aus Body/Query/Path entgegennimmt — wenn
    ein neuer Endpoint hinzukommt, diese Regel beibehalten.

    Upstream-Setter:
    - Admin-UI-Pfad: Caddy injiziert X-Tenant-Id basierend auf der
      Sub-Domain (z.B. acme.example.com → 'acme'). Client-Header werden
      von Caddy überschrieben.
    - MCP-Pfad: der MCP-Server setzt X-Tenant-Id basierend
      auf der validierten Authelia-Group, NIE aus Client-Argumenten.

    Validierung (Regex in `reporting_store`) erfolgt in
    `storage.tenant_dir`; hier nur Existenz-Check des Headers, damit
    fehlende Config-Setup (Caddy-Bug) sofort ein 400 wirft statt erst
    später eine Pfad-Operation crashen zu lassen.
    """
    if not x_tenant_id:
        raise HTTPException(
            status_code=400,
            detail="X-Tenant-Id fehlt — Caddy muss den Header setzen",
        )
    return x_tenant_id


def _actor(remote_user: str | None, fallback: str = "?") -> str:
    return (remote_user or fallback).strip() or fallback


def _storage_error_response(exc: storage.StorageError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.http_status,
        content={"error": str(exc)},
    )


# ── Asset-Storage-Factory ────────────────────────────────────────────────
#
# Backend-Wahl per ENV:
#   REPORTING_ASSET_BACKEND=local  (default; Layout <root>/<tenant>/<kind>/...)
#   REPORTING_ASSET_BACKEND=s3     (S3-kompatibel; REPORTING_S3_* ENVs, siehe
#                                   asset_storage.S3AssetStorage.from_env)


@lru_cache(maxsize=1)
def _asset_storage() -> AssetStorage:
    backend = os.environ.get("REPORTING_ASSET_BACKEND", "local").lower()
    if backend == "s3":
        return S3AssetStorage.from_env("REPORTING_")
    if backend == "local":
        root = Path(os.environ.get("REPORTING_ASSET_LOCAL_ROOT", "/data/_assets"))
        return LocalAssetStorage(root)
    raise RuntimeError(f"Unbekanntes REPORTING_ASSET_BACKEND: {backend!r}")


def _resolve_kind(name: str):
    kind = asset_kinds.BY_NAME.get(name)
    if kind is None:
        raise HTTPException(
            status_code=404,
            detail=f"Unbekannter Asset-Typ {name!r} (erlaubt: {sorted(asset_kinds.BY_NAME)})",
        )
    return kind


def _asset_error_response(exc: AssetStorageError) -> JSONResponse:
    return JSONResponse(status_code=exc.http_status, content={"error": str(exc)})


# ── /healthz ─────────────────────────────────────────────────────────────


@app.get("/healthz")
async def healthz() -> dict:
    # Zusätzlich: tenant-Ordner zählen — wenn das Volume gar nicht gemountet
    # ist, sieht man das hier.
    return {"ok": True, "tenants": storage.known_tenants()}


# ── /api/data ────────────────────────────────────────────────────────────


@app.get("/api/data")
async def get_data(x_tenant_id: str | None = Header(default=None)) -> dict:
    tid = _tenant(x_tenant_id)
    try:
        return storage.read_overrides(tid)
    except storage.StorageError as exc:
        log.warning("GET /api/data failed for %s: %s", tid, exc)
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc


@app.put("/api/data")
async def put_data(
    request: Request,
    x_tenant_id: str | None = Header(default=None),
    remote_user: str | None = Header(default=None),
) -> dict:
    tid = _tenant(x_tenant_id)
    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001 — FastAPI wirft hier generisch
        raise HTTPException(status_code=400, detail=f"JSON-Parse-Fehler: {exc}") from exc

    try:
        enriched = storage.write_overrides(tid, payload, actor=_actor(remote_user))
    except storage.StorageError as exc:
        log.warning("PUT /api/data failed for %s: %s", tid, exc)
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc

    meta = enriched.get("_meta", {})
    log.info("PUT /api/data ok — tenant=%s savedBy=%s", tid, meta.get("savedBy"))
    return {
        "ok": True,
        "savedBy": meta.get("savedBy"),
        "savedAt": meta.get("savedAt"),
        "tenant": tid,
    }


# ── /api/susa ────────────────────────────────────────────────────────────
#
# Multi-Entity-Routing: Admin-UI sendet `X-Entity-Id` mit, wenn der Tenant
# mehrere Entities hat; dann landen/liegen die CSVs unter
# ``<tenant>/susa/<entity>/`` statt flach in ``<tenant>/susa/``. Der Client
# kennt das tenant.json bereits und trifft die Entscheidung vor Ort.


def _entity(x_entity_id: str | None) -> str | None:
    if not x_entity_id:
        return None
    val = x_entity_id.strip()
    return val or None


@app.get("/api/susa")
async def get_susa(
    x_tenant_id: str | None = Header(default=None),
    x_entity_id: str | None = Header(default=None),
) -> list[dict]:
    tid = _tenant(x_tenant_id)
    eid = _entity(x_entity_id)
    try:
        return [s.to_dict() for s in storage.list_susa(tid, eid)]
    except storage.StorageError as exc:
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc


@app.post("/api/susa")
async def post_susa(
    files: list[UploadFile] = File(...),
    x_tenant_id: str | None = Header(default=None),
    x_entity_id: str | None = Header(default=None),
) -> dict:
    tid = _tenant(x_tenant_id)
    eid = _entity(x_entity_id)
    saved: list[dict] = []
    errors: list[dict] = []
    for up in files:
        try:
            data = await up.read()
            info, created = storage.write_susa(tid, up.filename, data, eid)
            saved.append(
                {
                    **info.to_dict(),
                    "status": "created" if created else "replaced",
                }
            )
        except storage.StorageError as exc:
            errors.append({"name": up.filename, "error": str(exc)})
        finally:
            await up.close()

    if errors and not saved:
        # Nichts ging durch — als Fehler-Response
        raise HTTPException(status_code=400, detail={"saved": saved, "errors": errors})
    return {"saved": saved, "errors": errors}


@app.delete("/api/susa/{name}")
async def delete_susa(
    name: str,
    x_tenant_id: str | None = Header(default=None),
    x_entity_id: str | None = Header(default=None),
) -> dict:
    tid = _tenant(x_tenant_id)
    eid = _entity(x_entity_id)
    try:
        removed = storage.delete_susa(tid, name, eid)
    except storage.StorageError as exc:
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc
    if not removed:
        raise HTTPException(status_code=404, detail=f"{name!r} nicht gefunden")
    return {"ok": True, "deleted": name}


# ── AT-Saldenliste Upload (XLSX → DATEV-CSV) ────────────────────────────────
#
# Für Gesellschaften mit ``"susa_format": "at_xlsx"`` in tenant.json: Sie liefern
# österreichische Saldenlisten im XLSX-Format mit RLG-Kontenrahmen. Statt ein zweites Pipeline-Schema zu
# pflegen, konvertiert der Endpoint inline ins DATEV-Format der Pipeline.
# Mapping-Datei liegt im Tenant-Volume unter ``/data/<tid>/at_to_skr03_mapping.json``
# (committed in ``Tenants/<tid>/config/at_to_skr03_mapping.json``, von
# (gehört zur Mandantenkonfiguration wie tenant.json).


def _at_xlsx_entities(tenant_id: str) -> set[str]:
    path = storage.config_file(tenant_id, "tenant.json")
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    return {
        e.get("id")
        for e in cfg.get("entities", [])
        if isinstance(e, dict) and e.get("susa_format") == "at_xlsx"
    }


@app.post("/api/susa/aut")
async def post_susa_aut(
    files: list[UploadFile] = File(...),
    x_tenant_id: str | None = Header(default=None),
    x_entity_id: str | None = Header(default=None),
) -> dict:
    """Konvertiert AT-Saldenliste (XLSX) ins DATEV-CSV-Format und speichert.

    Erwartet:
    - ``X-Entity-Id`` = eine Gesellschaft mit ``susa_format: "at_xlsx"``.
    - Dateiname ``Saldenliste MMYYYY.xlsx`` für automatische Periode-Erkennung.
      Sonst wird das XLSX-Datum aus dem Header-Feld extrahiert (Spalte 11:
      "Saldo Soll 1 - M/25").
    """
    import io

    import openpyxl

    from pipeline.at_susa_converter import (
        convert_workbook,
        load_mapping,
        parse_filename,
        susa_filename,
    )

    tid = _tenant(x_tenant_id)
    eid = _entity(x_entity_id)
    if eid not in _at_xlsx_entities(tid):
        raise HTTPException(
            status_code=400,
            detail=f"Gesellschaft {eid!r} ist in tenant.json nicht als susa_format at_xlsx markiert",
        )

    # Mapping pro Tenant — liegt im /data/<tid>-Volume.
    mapping_path = storage.config_file(tid, "at_to_skr03_mapping.json")
    if not mapping_path.is_file():
        raise HTTPException(
            status_code=500,
            detail=f"Mapping-Datei fehlt: {mapping_path.name} im Mandantenordner",
        )
    try:
        mapping = load_mapping(mapping_path)
    except Exception as exc:
        raise HTTPException(500, f"Mapping kann nicht gelesen werden: {exc}") from exc

    saved: list[dict] = []
    errors: list[dict] = []
    for up in files:
        try:
            if not (up.filename or "").lower().endswith((".xlsx", ".xls")):
                errors.append({"name": up.filename, "error": "Nur .xlsx/.xls erlaubt"})
                continue

            period = parse_filename(up.filename or "")
            if period is None:
                errors.append(
                    {
                        "name": up.filename,
                        "error": "Dateiname-Schema 'Saldenliste MMYYYY.xlsx' erwartet",
                    }
                )
                continue
            year, month = period

            content = await up.read()
            wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
            csv_text, stats = convert_workbook(wb, mapping)

            target_name = susa_filename(year, month)
            info, created = storage.write_susa(tid, target_name, csv_text.encode("utf-8"), eid)
            saved.append(
                {
                    **info.to_dict(),
                    "source": up.filename,
                    "rows_read": stats["rows_read"],
                    "skr03_konten": stats["skr03_konten"],
                    "unmapped_count": len(stats["unmapped"]),
                    "status": "created" if created else "replaced",
                }
            )
            # Falls Konten unmapped: als WARN in errors-Liste mitführen, aber
            # CSV trotzdem gespeichert (sonst verliert man die anderen Konten).
            if stats["unmapped"]:
                errors.append(
                    {
                        "name": up.filename,
                        "warning": (
                            f"{len(stats['unmapped'])} unmapped AT-Konten: "
                            f"{', '.join(k for k, _ in stats['unmapped'][:5])}"
                            + (" …" if len(stats["unmapped"]) > 5 else "")
                        ),
                    }
                )
        except storage.StorageError as exc:
            errors.append({"name": up.filename, "error": str(exc)})
        except Exception as exc:
            errors.append({"name": up.filename, "error": f"Konvertierung fehlgeschlagen: {exc}"})
        finally:
            await up.close()

    if errors and not saved:
        raise HTTPException(status_code=400, detail={"saved": saved, "errors": errors})
    return {"saved": saved, "errors": errors}


# ── Build-Status / Trigger ───────────────────────────────────────────────
#
# Beides geht an den Pipeline-Worker (siehe build_runner): er hat das
# Ausgabe-Volume, die Personaldaten und die einzige Build-Warteschlange.


@app.get("/api/build_status")
async def get_build_status(x_tenant_id: str | None = Header(default=None)) -> dict:
    tid = _tenant(x_tenant_id)
    try:
        return await run_in_threadpool(build_runner.status_for, tid)
    except build_runner.WorkerUnavailable as exc:
        log.warning("build_status: %s", exc)
        raise HTTPException(status_code=503, detail="Pipeline-Worker nicht erreichbar") from exc


@app.post("/api/build/trigger")
async def post_build_trigger(
    x_tenant_id: str | None = Header(default=None),
    remote_user: str | None = Header(default=None),
) -> JSONResponse:
    """Stößt einen Lauf nur für den aufrufenden Mandanten an (202). Den
    Fortschritt pollt die Oberfläche über GET /api/build_status."""
    tid = _tenant(x_tenant_id)
    try:
        result = await run_in_threadpool(build_runner.trigger, tid, _actor(remote_user))
    except build_runner.WorkerUnavailable as exc:
        log.warning("build/trigger: %s", exc)
        raise HTTPException(status_code=503, detail="Pipeline-Worker nicht erreichbar") from exc
    return JSONResponse(status_code=202, content=result)


# ── /api/dashboard/{entity} ──────────────────────────────────────────────
#
# Zahlen und Konfiguration eines Dashboards (dashboard.json), geschrieben vom
# Worker ins Ausgabe-Volume. Das statische Frontend (dashboard/app/) lädt sie
# hierüber; der Mandant kommt wie überall nur aus X-Tenant-Id.

PIPELINE_OUTPUT = Path(os.environ.get("REPORTING_API_PIPELINE_OUTPUT", "/pipeline-output"))


@app.get("/api/dashboard/{entity}")
async def get_dashboard(entity: str, x_tenant_id: str | None = Header(default=None)) -> Response:
    tid = _tenant(x_tenant_id)
    try:
        path = Output(PIPELINE_OUTPUT).dashboard_file(tid, entity)
    except InvalidId as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        body = path.read_bytes()
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=f"Kein Dashboard für {entity!r}") from exc
    return Response(
        content=body,
        media_type="application/json",
        headers={"Cache-Control": "no-cache"},
    )


# ── /api/assets/{kind} ───────────────────────────────────────────────────
#
# Asset-Storage läuft über das Paket `asset_storage`
# (tenant-isoliertes S3-/Local-Backend). Upload/List/Download/Delete
# sind pro Tenant isoliert; optionaler X-Entity-Id-Header schreibt/liest
# innerhalb eines Tenants in eine Entity-Unter-Partition (scope).
#
# `{kind}` wird gegen `asset_kinds.BY_NAME` aufgelöst — nur dort
# registrierte Typen sind zulässig; Content-Type, Magic-Bytes und
# Size-Limits liegen pro Kind in `asset_kinds.py`.


@app.get("/api/assets/{kind}")
async def list_assets(
    kind: str,
    x_tenant_id: str | None = Header(default=None),
    x_entity_id: str | None = Header(default=None),
) -> list[dict]:
    tid = _tenant(x_tenant_id)
    eid = _entity(x_entity_id)
    kind_spec = _resolve_kind(kind)
    try:
        refs = _asset_storage().list(tid, kind_spec, scope=eid)
    except AssetStorageError as exc:
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc
    return [r.to_dict() for r in refs]


@app.post("/api/assets/{kind}")
async def upload_asset(
    kind: str,
    file: UploadFile = File(...),
    x_tenant_id: str | None = Header(default=None),
    x_entity_id: str | None = Header(default=None),
) -> dict:
    tid = _tenant(x_tenant_id)
    eid = _entity(x_entity_id)
    kind_spec = _resolve_kind(kind)
    try:
        data = await file.read()
        ref = _asset_storage().put(
            tenant_id=tid,
            kind=kind_spec,
            filename=file.filename or "unnamed",
            data=data,
            content_type=file.content_type or "application/octet-stream",
            scope=eid,
        )
    except AssetStorageError as exc:
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc
    finally:
        await file.close()
    log.info(
        "POST /api/assets/%s ok — tenant=%s scope=%s key=%s",
        kind,
        tid,
        eid,
        ref.key,
    )
    return ref.to_dict()


@app.get("/api/assets/{kind}/object/{key:path}")
async def download_asset(
    kind: str,
    key: str,
    x_tenant_id: str | None = Header(default=None),
) -> Response:
    tid = _tenant(x_tenant_id)
    _resolve_kind(kind)  # validiert Kind — Storage checkt Tenant-Crossing
    try:
        data = _asset_storage().get(tid, AssetRef.from_key(key))
    except AssetStorageError as exc:
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc
    # Content-Type unbekannt (würde HEAD-Request kosten); octet-stream ist ehrlich.
    return Response(content=data, media_type="application/octet-stream")


@app.delete("/api/assets/{kind}/object/{key:path}")
async def delete_asset(
    kind: str,
    key: str,
    x_tenant_id: str | None = Header(default=None),
) -> dict:
    tid = _tenant(x_tenant_id)
    _resolve_kind(kind)
    try:
        _asset_storage().delete(tid, AssetRef.from_key(key))
    except AssetStorageError as exc:
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc
    log.info("DELETE /api/assets/%s ok — tenant=%s key=%s", kind, tid, key)
    return {"ok": True, "deleted": key}
