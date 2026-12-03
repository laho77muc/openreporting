"""asset_storage — tenant-isoliertes Object-Storage-Interface."""

from . import magic
from .asset_storage import (
    AssetRef,
    AssetStorage,
    AssetStorageError,
    LocalAssetStorage,
)
from .kinds import KindSpec
from .tenant_id import (
    InvalidScopeId,
    InvalidTenantId,
    validate_scope_id,
    validate_tenant_id,
)

# S3-Backend ist optional: nur importieren, wenn boto3 installiert ist.
try:
    from .s3 import S3AssetStorage, S3Config  # noqa: F401
except ImportError:  # pragma: no cover
    S3AssetStorage = None  # type: ignore[assignment,misc]
    S3Config = None  # type: ignore[assignment,misc]

__all__ = [
    "AssetRef",
    "AssetStorage",
    "AssetStorageError",
    "InvalidScopeId",
    "InvalidTenantId",
    "KindSpec",
    "LocalAssetStorage",
    "S3AssetStorage",
    "S3Config",
    "magic",
    "validate_scope_id",
    "validate_tenant_id",
]
