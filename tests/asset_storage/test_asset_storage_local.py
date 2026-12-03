from __future__ import annotations

import time

import pytest

from asset_storage import AssetStorageError, LocalAssetStorage
from tests.asset_storage.conftest import CSV_BYTES, CSV_RAW, IMAGE, PDF, PDF_BYTES, PNG_BYTES

# ── Roundtrip ────────────────────────────────────────────────────────────


def test_put_get_roundtrip_pdf(store: LocalAssetStorage) -> None:
    ref = store.put("core", PDF, "Q1 Report.pdf", PDF_BYTES, "application/pdf")
    assert ref.key.startswith("core/pdf/")
    assert ref.scope is None
    assert ref.kind == "pdf"
    assert ref.original_filename == "Q1 Report.pdf"
    assert ref.size == len(PDF_BYTES)
    assert len(ref.etag) == 64
    assert store.get("core", ref) == PDF_BYTES


def test_put_sanitizes_filename(store: LocalAssetStorage) -> None:
    ref = store.put("core", PDF, "../../etc/passwd.pdf", PDF_BYTES, "application/pdf")
    parts = ref.key.split("/")
    assert parts[0] == "core"
    assert parts[1] == "pdf"
    assert ".." not in ref.key


def test_list_newest_first(store: LocalAssetStorage) -> None:
    r1 = store.put("core", PDF, "a.pdf", PDF_BYTES, "application/pdf")
    time.sleep(1.1)
    r2 = store.put("core", PDF, "b.pdf", PDF_BYTES, "application/pdf")
    refs = store.list("core", PDF)
    assert [r.key for r in refs] == [r2.key, r1.key]


def test_list_empty(store: LocalAssetStorage) -> None:
    assert store.list("core", PDF) == []


def test_delete_removes_asset_and_meta(store: LocalAssetStorage) -> None:
    ref = store.put("core", PDF, "x.pdf", PDF_BYTES, "application/pdf")
    store.delete("core", ref)
    assert store.list("core", PDF) == []
    with pytest.raises(AssetStorageError) as exc:
        store.get("core", ref)
    assert exc.value.http_status == 404


# ── Scope ────────────────────────────────────────────────────────────────


def test_put_with_scope_produces_scoped_key(store: LocalAssetStorage) -> None:
    ref = store.put(
        "grp",
        PDF,
        "a.pdf",
        PDF_BYTES,
        "application/pdf",
        scope="opg-dmc",
    )
    assert ref.key.startswith("grp/opg-dmc/pdf/")
    assert ref.scope == "opg-dmc"
    assert store.get("grp", ref) == PDF_BYTES


def test_list_scope_isolation(store: LocalAssetStorage) -> None:
    store.put("grp", PDF, "a.pdf", PDF_BYTES, "application/pdf", scope="opg-dmc")
    store.put("grp", PDF, "b.pdf", PDF_BYTES, "application/pdf", scope="opg-hhg")
    store.put("grp", PDF, "c.pdf", PDF_BYTES, "application/pdf")  # ohne scope

    dmc = store.list("grp", PDF, scope="opg-dmc")
    hhg = store.list("grp", PDF, scope="opg-hhg")
    root = store.list("grp", PDF)

    assert len(dmc) == 1 and dmc[0].scope == "opg-dmc"
    assert len(hhg) == 1 and hhg[0].scope == "opg-hhg"
    assert len(root) == 1 and root[0].scope is None


def test_invalid_scope_rejected(store: LocalAssetStorage) -> None:
    with pytest.raises(AssetStorageError) as exc:
        store.put("grp", PDF, "a.pdf", PDF_BYTES, "application/pdf", scope="../etc")
    assert exc.value.http_status == 400


# ── Validierung ──────────────────────────────────────────────────────────


def test_rejects_invalid_tenant(store: LocalAssetStorage) -> None:
    with pytest.raises(AssetStorageError) as exc:
        store.put("../etc", PDF, "a.pdf", PDF_BYTES, "application/pdf")
    assert exc.value.http_status == 400


def test_rejects_wrong_content_type(store: LocalAssetStorage) -> None:
    with pytest.raises(AssetStorageError) as exc:
        store.put("core", PDF, "a.pdf", PDF_BYTES, "image/png")
    assert exc.value.http_status == 400


def test_rejects_pdf_without_magic(store: LocalAssetStorage) -> None:
    with pytest.raises(AssetStorageError):
        store.put("core", PDF, "fake.pdf", b"not pdf", "application/pdf")


def test_rejects_image_without_magic(store: LocalAssetStorage) -> None:
    with pytest.raises(AssetStorageError):
        store.put("core", IMAGE, "fake.png", b"nope", "image/png")


def test_accepts_png(store: LocalAssetStorage) -> None:
    ref = store.put("core", IMAGE, "ok.png", PNG_BYTES, "image/png")
    assert ref.kind == "image"


def test_csv_has_no_magic_check(store: LocalAssetStorage) -> None:
    ref = store.put("core", CSV_RAW, "ok.csv", CSV_BYTES, "text/csv")
    assert ref.kind == "csv_raw"


def test_rejects_empty(store: LocalAssetStorage) -> None:
    with pytest.raises(AssetStorageError):
        store.put("core", CSV_RAW, "e.csv", b"", "text/csv")


def test_rejects_oversize(store: LocalAssetStorage) -> None:
    tiny = CSV_RAW.__class__(
        name="tiny_csv",
        allowed_content_types=frozenset({"text/csv"}),
        magic_check=None,
        max_bytes=1,
    )
    with pytest.raises(AssetStorageError) as exc:
        store.put("core", tiny, "big.csv", CSV_BYTES, "text/csv")
    assert exc.value.http_status == 413


# ── Tenant-Crossing ──────────────────────────────────────────────────────


def test_get_rejects_foreign_tenant(store: LocalAssetStorage) -> None:
    ref = store.put("alpha", PDF, "a.pdf", PDF_BYTES, "application/pdf")
    with pytest.raises(AssetStorageError) as exc:
        store.get("beta", ref)
    assert exc.value.http_status == 403


def test_list_tenant_isolation(store: LocalAssetStorage) -> None:
    store.put("alpha", PDF, "a.pdf", PDF_BYTES, "application/pdf")
    store.put("beta", PDF, "b.pdf", PDF_BYTES, "application/pdf")
    a = store.list("alpha", PDF)
    b = store.list("beta", PDF)
    assert len(a) == 1 and a[0].key.startswith("alpha/")
    assert len(b) == 1 and b[0].key.startswith("beta/")


# ── Presigned URL ────────────────────────────────────────────────────────


def test_presigned_roundtrip(store: LocalAssetStorage) -> None:
    ref = store.put("core", PDF, "a.pdf", PDF_BYTES, "application/pdf")
    url = store.presigned_get_url("core", ref, expires_s=60)
    assert url.startswith("local:///core/pdf/")
    key = store.verify_local_url(url)
    assert key == ref.key


def test_presigned_expired(store: LocalAssetStorage) -> None:
    ref = store.put("core", PDF, "a.pdf", PDF_BYTES, "application/pdf")
    url = store.presigned_get_url("core", ref, expires_s=-1)
    with pytest.raises(AssetStorageError) as exc:
        store.verify_local_url(url)
    assert exc.value.http_status == 403


def test_presigned_tampered(store: LocalAssetStorage) -> None:
    ref = store.put("core", PDF, "a.pdf", PDF_BYTES, "application/pdf")
    url = store.presigned_get_url("core", ref, expires_s=60)
    with pytest.raises(AssetStorageError) as exc:
        store.verify_local_url(url.replace("sig=", "sig=deadbeef"))
    assert exc.value.http_status == 403


# ── AssetRef serialization ──────────────────────────────────────────────


def test_assetref_roundtrip_with_scope(store: LocalAssetStorage) -> None:
    from asset_storage import AssetRef

    ref = store.put("grp", PDF, "a.pdf", PDF_BYTES, "application/pdf", scope="e1")
    payload = ref.to_dict()
    assert payload["scope"] == "e1"
    back = AssetRef.from_dict(payload)
    assert back == ref


def test_assetref_from_legacy_dict_without_scope(store: LocalAssetStorage) -> None:
    """Refs aus dem alten Schema (ohne scope-Feld) lesen — Backwärts-Robustheit."""
    from asset_storage import AssetRef

    ref = store.put("core", PDF, "a.pdf", PDF_BYTES, "application/pdf")
    payload = ref.to_dict()
    payload.pop("scope")  # simuliert altes Schema
    back = AssetRef.from_dict(payload)
    assert back.scope is None
