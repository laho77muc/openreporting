from __future__ import annotations

import pytest

from asset_storage import (
    InvalidScopeId,
    InvalidTenantId,
    validate_scope_id,
    validate_tenant_id,
)


@pytest.mark.parametrize("tid", ["core", "core-prod", "core_prod_1", "A", "a" * 64])
def test_validate_tenant_accepts(tid: str) -> None:
    assert validate_tenant_id(tid) == tid


@pytest.mark.parametrize(
    "tid",
    [
        "",
        "..",
        "../etc",
        "a/b",
        "tenant with space",
        "a" * 65,
        "foo.bar",
        "foo:bar",
        "foo/",
    ],
)
def test_validate_tenant_rejects(tid: str) -> None:
    with pytest.raises(InvalidTenantId):
        validate_tenant_id(tid)


def test_validate_scope_accepts() -> None:
    assert validate_scope_id("opg-dmc") == "opg-dmc"
    assert validate_scope_id("objekt_42") == "objekt_42"


@pytest.mark.parametrize("bad", ["", "../", "foo/bar", "a" * 65])
def test_validate_scope_rejects(bad: str) -> None:
    with pytest.raises(InvalidScopeId):
        validate_scope_id(bad)
