"""Asset-Endpoints gegen LocalAssetStorage (default in Tests).

Nutzt FastAPI TestClient. Setzt REPORTING_ASSET_LOCAL_ROOT auf tmp_path,
damit der Storage-Root pro Test isoliert ist.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

PDF_BYTES = b"%PDF-1.4\n" + b"%fake\n" * 10
CSV_BYTES = b"a;b;c\n1;2;3\n"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("REPORTING_ASSET_BACKEND", "local")
    monkeypatch.setenv("REPORTING_ASSET_LOCAL_ROOT", str(tmp_path))
    # Cache leeren, damit vorheriger Test nicht die Fixture aushebelt
    from reporting_api.main import _asset_storage

    _asset_storage.cache_clear()

    from reporting_api.main import app

    return TestClient(app)


def test_upload_pdf(client: TestClient) -> None:
    resp = client.post(
        "/api/assets/pdf",
        headers={"X-Tenant-Id": "core"},
        files={"file": ("q1.pdf", PDF_BYTES, "application/pdf")},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["kind"] == "pdf"
    assert body["scope"] is None
    assert body["key"].startswith("core/pdf/")
    assert body["size"] == len(PDF_BYTES)


def test_upload_with_entity_scope(client: TestClient) -> None:
    resp = client.post(
        "/api/assets/csv_raw",
        headers={"X-Tenant-Id": "grp", "X-Entity-Id": "opg-dmc"},
        files={"file": ("data.csv", CSV_BYTES, "text/csv")},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["scope"] == "opg-dmc"
    assert body["key"].startswith("grp/opg-dmc/csv_raw/")


def test_list_returns_uploaded(client: TestClient) -> None:
    client.post(
        "/api/assets/pdf",
        headers={"X-Tenant-Id": "core"},
        files={"file": ("a.pdf", PDF_BYTES, "application/pdf")},
    )
    client.post(
        "/api/assets/pdf",
        headers={"X-Tenant-Id": "core"},
        files={"file": ("b.pdf", PDF_BYTES, "application/pdf")},
    )
    resp = client.get("/api/assets/pdf", headers={"X-Tenant-Id": "core"})
    assert resp.status_code == 200
    assert len(resp.json()) == 2


def test_list_entity_isolation(client: TestClient) -> None:
    client.post(
        "/api/assets/csv_raw",
        headers={"X-Tenant-Id": "grp", "X-Entity-Id": "opg-dmc"},
        files={"file": ("a.csv", CSV_BYTES, "text/csv")},
    )
    client.post(
        "/api/assets/csv_raw",
        headers={"X-Tenant-Id": "grp", "X-Entity-Id": "opg-hhg"},
        files={"file": ("b.csv", CSV_BYTES, "text/csv")},
    )
    dmc = client.get(
        "/api/assets/csv_raw",
        headers={"X-Tenant-Id": "grp", "X-Entity-Id": "opg-dmc"},
    ).json()
    hhg = client.get(
        "/api/assets/csv_raw",
        headers={"X-Tenant-Id": "grp", "X-Entity-Id": "opg-hhg"},
    ).json()
    assert len(dmc) == 1 and dmc[0]["scope"] == "opg-dmc"
    assert len(hhg) == 1 and hhg[0]["scope"] == "opg-hhg"


def test_download_roundtrip(client: TestClient) -> None:
    upload = client.post(
        "/api/assets/pdf",
        headers={"X-Tenant-Id": "core"},
        files={"file": ("a.pdf", PDF_BYTES, "application/pdf")},
    ).json()
    resp = client.get(
        f"/api/assets/pdf/object/{upload['key']}",
        headers={"X-Tenant-Id": "core"},
    )
    assert resp.status_code == 200
    assert resp.content == PDF_BYTES


def test_download_tenant_crossing_forbidden(client: TestClient) -> None:
    upload = client.post(
        "/api/assets/pdf",
        headers={"X-Tenant-Id": "alpha"},
        files={"file": ("a.pdf", PDF_BYTES, "application/pdf")},
    ).json()
    resp = client.get(
        f"/api/assets/pdf/object/{upload['key']}",
        headers={"X-Tenant-Id": "beta"},
    )
    assert resp.status_code == 403


def test_delete_removes_asset(client: TestClient) -> None:
    upload = client.post(
        "/api/assets/pdf",
        headers={"X-Tenant-Id": "core"},
        files={"file": ("a.pdf", PDF_BYTES, "application/pdf")},
    ).json()
    resp = client.delete(
        f"/api/assets/pdf/object/{upload['key']}",
        headers={"X-Tenant-Id": "core"},
    )
    assert resp.status_code == 200
    # Listing leer
    assert client.get("/api/assets/pdf", headers={"X-Tenant-Id": "core"}).json() == []


def test_unknown_kind_returns_404(client: TestClient) -> None:
    resp = client.post(
        "/api/assets/unknown",
        headers={"X-Tenant-Id": "core"},
        files={"file": ("x.bin", b"x", "application/octet-stream")},
    )
    assert resp.status_code == 404


def test_wrong_content_type_rejected(client: TestClient) -> None:
    resp = client.post(
        "/api/assets/pdf",
        headers={"X-Tenant-Id": "core"},
        files={"file": ("fake.pdf", PDF_BYTES, "image/png")},
    )
    assert resp.status_code == 400


def test_missing_tenant_header_rejected(client: TestClient) -> None:
    resp = client.post(
        "/api/assets/pdf",
        files={"file": ("a.pdf", PDF_BYTES, "application/pdf")},
    )
    assert resp.status_code == 400


def test_invalid_tenant_id_rejected(client: TestClient) -> None:
    resp = client.post(
        "/api/assets/pdf",
        headers={"X-Tenant-Id": "../etc"},
        files={"file": ("a.pdf", PDF_BYTES, "application/pdf")},
    )
    assert resp.status_code == 400
