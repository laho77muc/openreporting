"""Smoke-Test: storage.tenant_dir nutzt den Helper aus asset_storage."""

from __future__ import annotations

import pytest

from reporting_api import storage


def test_tenant_dir_accepts_valid_id() -> None:
    path = storage.tenant_dir("core")
    assert path.name == "core"


def test_tenant_dir_rejects_traversal() -> None:
    with pytest.raises(storage.StorageError) as exc:
        storage.tenant_dir("../etc")
    assert exc.value.http_status == 400


def test_asset_kinds_registry_exports_expected_names() -> None:
    from reporting_api import asset_kinds

    assert set(asset_kinds.BY_NAME) == {"csv_raw", "pdf", "image"}
    assert asset_kinds.PDF.max_bytes == 20 * 1024 * 1024
