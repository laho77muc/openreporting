"""Build-Trigger über den Worker, Mandantentrennung im Status, SuSa-Uploads."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from reporting_api import build_runner, storage


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(storage, "DATA_ROOT", tmp_path)
    from reporting_api.main import app

    return TestClient(app)


def _fake_worker(monkeypatch, status: dict, calls: list):
    def fake(method, path, body=None):
        calls.append((method, path, body))
        return status if path == "/status" else {"accepted": True, "current_status": "idle"}

    monkeypatch.setattr(build_runner, "_request", fake)


def test_trigger_goes_to_worker_for_own_tenant(client, monkeypatch):
    calls: list = []
    _fake_worker(monkeypatch, {}, calls)
    r = client.post("/api/build/trigger", headers={"X-Tenant-Id": "acme", "Remote-User": "anna"})
    assert r.status_code == 202
    assert calls == [("POST", "/trigger", {"tenant": "acme", "source": "admin:acme:anna"})]


def test_status_hides_other_tenants_actor_and_error(client, monkeypatch):
    status = {
        "status": "error",
        "started_at": "a",
        "finished_at": "b",
        "duration_s": 1.0,
        "last_trigger": "admin:other:bob",
        "last_tenant": "other",
        "last_error": "Datei /data/other/susa kaputt",
    }
    _fake_worker(monkeypatch, status, [])
    mine = client.get("/api/build_status", headers={"X-Tenant-Id": "acme"}).json()
    assert mine["status"] == "error"
    assert mine["last_trigger"] is None
    assert "other" not in mine["last_error"]
    theirs = client.get("/api/build_status", headers={"X-Tenant-Id": "other"}).json()
    assert theirs["last_trigger"] == {"by": "bob", "tenant": "other"}
    assert "kaputt" in theirs["last_error"]


def test_status_shows_timer_run(client, monkeypatch):
    _fake_worker(
        monkeypatch, {"status": "ok", "last_trigger": "systemd-timer", "last_tenant": None}, []
    )
    body = client.get("/api/build_status", headers={"X-Tenant-Id": "acme"}).json()
    assert body["last_trigger"] == "systemd-timer"
    assert body["last_error"] is None


def test_worker_down_gives_503(client, monkeypatch):
    def down(*a, **k):
        raise build_runner.WorkerUnavailable("weg")

    monkeypatch.setattr(build_runner, "_request", down)
    assert client.get("/api/build_status", headers={"X-Tenant-Id": "acme"}).status_code == 503


def test_susa_too_large_is_rejected(client, monkeypatch):
    monkeypatch.setattr(storage, "MAX_SUSA_BYTES", 10)
    r = client.post(
        "/api/susa",
        headers={"X-Tenant-Id": "acme"},
        files={"files": ("SUSA_1_1_20250101_1.csv", b"x" * 11, "text/csv")},
    )
    assert r.status_code == 400
    assert "MB" in r.json()["detail"]["errors"][0]["error"]


def test_at_xlsx_requires_marked_entity(client, tmp_path):
    (tmp_path / "acme").mkdir()
    (tmp_path / "acme" / "tenant.json").write_text(
        json.dumps({"entities": [{"id": "AT1", "susa_format": "at_xlsx"}, {"id": "DE1"}]})
    )
    files = {"files": ("Saldenliste 012025.xlsx", b"x", "application/octet-stream")}
    r = client.post(
        "/api/susa/aut", headers={"X-Tenant-Id": "acme", "X-Entity-Id": "DE1"}, files=files
    )
    assert r.status_code == 400
    r = client.post(
        "/api/susa/aut", headers={"X-Tenant-Id": "acme", "X-Entity-Id": "AT1"}, files=files
    )
    assert r.status_code == 500  # Gesellschaft ok, Mapping-Datei fehlt
    assert "Mapping" in r.json()["detail"]


def test_dashboard_served_per_tenant(client, tmp_path, monkeypatch):
    from reporting_api import main

    out = tmp_path / "out"
    monkeypatch.setattr(main, "PIPELINE_OUTPUT", out)
    f = out / "dashboard" / "acme" / "HOL.json"
    f.parent.mkdir(parents=True)
    f.write_text('{"schema":1}')
    r = client.get("/api/dashboard/HOL", headers={"X-Tenant-Id": "acme"})
    assert r.status_code == 200 and r.json() == {"schema": 1}
    assert r.headers["cache-control"] == "no-cache"
    # anderer Mandant sieht die Datei nicht, Pfad-Tricks werden abgewiesen
    assert client.get("/api/dashboard/HOL", headers={"X-Tenant-Id": "other"}).status_code == 404
    assert client.get("/api/dashboard/..%2FHOL", headers={"X-Tenant-Id": "acme"}).status_code in (
        400,
        404,
    )
    assert client.get("/api/dashboard/HOL").status_code == 400
