"""AssetRef.from_key — Helper für key-basierte API-Endpoints."""

from __future__ import annotations

import pytest

from asset_storage import AssetRef, AssetStorageError, LocalAssetStorage
from tests.asset_storage.conftest import PDF, PDF_BYTES


def test_from_key_roundtrip_via_get(store: LocalAssetStorage) -> None:
    ref = store.put("core", PDF, "a.pdf", PDF_BYTES, "application/pdf")
    bare = AssetRef.from_key(ref.key)
    assert store.get("core", bare) == PDF_BYTES


def test_from_key_enforces_tenant_check(store: LocalAssetStorage) -> None:
    ref = store.put("alpha", PDF, "a.pdf", PDF_BYTES, "application/pdf")
    bare = AssetRef.from_key(ref.key)
    with pytest.raises(AssetStorageError) as exc:
        store.get("beta", bare)
    assert exc.value.http_status == 403


def test_from_key_works_for_delete_and_presigned(store: LocalAssetStorage) -> None:
    ref = store.put("core", PDF, "a.pdf", PDF_BYTES, "application/pdf")
    bare = AssetRef.from_key(ref.key)
    url = store.presigned_get_url("core", bare, expires_s=60)
    assert store.verify_local_url(url) == ref.key
    store.delete("core", bare)
    assert store.list("core", PDF) == []
