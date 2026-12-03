"""
S3AssetStorage — Backend für Hetzner Object Storage (oder jedes
S3-kompatible System).

Key-Schema und Validierung sind identisch zu `LocalAssetStorage` (beide
erfüllen `AssetStorage`). Metadaten, die S3 nicht nativ trägt
(original_filename mit Unicode, sha256, scope, uploaded_at), werden als
User-Metadata am Object angehängt; S3 requires ASCII, Unicode-Filenames
landen deshalb base64url-kodiert.

Tests laufen gegen `moto[s3]`; Prod zeigt auf Hetzner
(`endpoint_url=https://fsn1.your-objectstorage.com` o. ä.).
"""

from __future__ import annotations

import base64
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .asset_storage import (
    AssetRef,
    AssetStorageError,
    _assert_key_belongs_to_tenant,
    _build_key,
    _sha256_hex,
    _validate_put_input,
)
from .kinds import KindSpec
from .tenant_id import validate_scope_id, validate_tenant_id

if TYPE_CHECKING:  # pragma: no cover
    pass  # type: ignore[import-not-found]


_META_KIND = "kind"
_META_SCOPE = "scope"
_META_ORIG_FILENAME_B64 = "orig-filename-b64"
_META_SHA256 = "sha256"
_META_UPLOADED_AT = "uploaded-at"


def _b64(s: str) -> str:
    return base64.urlsafe_b64encode(s.encode("utf-8")).decode("ascii")


def _b64d(s: str) -> str:
    return base64.urlsafe_b64decode(s.encode("ascii")).decode("utf-8")


@dataclass
class S3Config:
    """Config-Bundle, damit `from_env` übersichtlich bleibt."""

    bucket: str
    endpoint_url: str | None = None
    region_name: str = "us-east-1"
    access_key: str | None = None
    secret_key: str | None = None


class S3AssetStorage:
    """Implementiert `AssetStorage` gegen ein S3-Bucket.

    Erwartet, dass das Bucket existiert (Provisioning läuft außerhalb des
    Codes — via Terraform oder Hetzner-Console).
    """

    def __init__(
        self,
        config: S3Config,
        *,
        client: Any | None = None,
    ) -> None:
        self._bucket = config.bucket
        if client is not None:
            self._client = client
        else:
            import boto3  # lazy: nur nötig wenn S3-Backend wirklich gebraucht wird

            self._client = boto3.client(
                "s3",
                endpoint_url=config.endpoint_url,
                region_name=config.region_name,
                aws_access_key_id=config.access_key,
                aws_secret_access_key=config.secret_key,
            )

    # -- Factory -------------------------------------------------------

    @classmethod
    def from_env(cls, prefix: str) -> "S3AssetStorage":
        """Liest ENV-Variablen mit Prefix, z. B. `REPORTING_S3_BUCKET` etc.

        Erwartete Keys:
            <prefix>S3_BUCKET     (Pflicht)
            <prefix>S3_ENDPOINT   (optional, für Hetzner erforderlich)
            <prefix>S3_REGION     (optional, default "us-east-1")
            <prefix>S3_ACCESS_KEY (optional — boto3 fällt sonst auf AWS-Chain)
            <prefix>S3_SECRET_KEY
        """
        bucket = os.environ.get(f"{prefix}S3_BUCKET")
        if not bucket:
            raise AssetStorageError(
                f"ENV {prefix}S3_BUCKET fehlt — S3-Backend nicht konfiguriert", 500
            )
        cfg = S3Config(
            bucket=bucket,
            endpoint_url=os.environ.get(f"{prefix}S3_ENDPOINT"),
            region_name=os.environ.get(f"{prefix}S3_REGION", "us-east-1"),
            access_key=os.environ.get(f"{prefix}S3_ACCESS_KEY"),
            secret_key=os.environ.get(f"{prefix}S3_SECRET_KEY"),
        )
        return cls(cfg)

    # -- put -----------------------------------------------------------

    def put(
        self,
        tenant_id: str,
        kind: KindSpec,
        filename: str,
        data: bytes,
        content_type: str,
        *,
        scope: str | None = None,
    ) -> AssetRef:
        _validate_put_input(tenant_id, kind, data, content_type, scope)
        key = _build_key(tenant_id, kind, filename, scope)
        sha = _sha256_hex(data)
        now = _iso_utc_now()

        metadata = {
            _META_KIND: kind.name,
            _META_ORIG_FILENAME_B64: _b64(filename),
            _META_SHA256: sha,
            _META_UPLOADED_AT: now,
        }
        if scope is not None:
            metadata[_META_SCOPE] = scope

        self._client.put_object(
            Bucket=self._bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
            Metadata=metadata,
        )

        return AssetRef(
            key=key,
            kind=kind.name,
            scope=scope,
            original_filename=filename,
            content_type=content_type,
            size=len(data),
            etag=sha,
            uploaded_at=now,
        )

    # -- get -----------------------------------------------------------

    def get(self, tenant_id: str, ref: AssetRef) -> bytes:
        validate_tenant_id(tenant_id)
        _assert_key_belongs_to_tenant(tenant_id, ref.key)
        try:
            resp = self._client.get_object(Bucket=self._bucket, Key=ref.key)
        except self._client.exceptions.NoSuchKey as exc:
            raise AssetStorageError(f"Asset fehlt: {ref.key}", 404) from exc
        return resp["Body"].read()

    # -- presigned URL -------------------------------------------------

    def presigned_get_url(self, tenant_id: str, ref: AssetRef, expires_s: int = 300) -> str:
        validate_tenant_id(tenant_id)
        _assert_key_belongs_to_tenant(tenant_id, ref.key)
        return self._client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self._bucket, "Key": ref.key},
            ExpiresIn=int(expires_s),
        )

    # -- list ----------------------------------------------------------

    def list(
        self,
        tenant_id: str,
        kind: KindSpec,
        *,
        scope: str | None = None,
        prefix: str = "",
    ) -> list[AssetRef]:
        validate_tenant_id(tenant_id)
        if scope is not None:
            validate_scope_id(scope)
            key_prefix = f"{tenant_id}/{scope}/{kind.name}/"
        else:
            key_prefix = f"{tenant_id}/{kind.name}/"
        if prefix:
            key_prefix = f"{key_prefix}{prefix}"

        paginator = self._client.get_paginator("list_objects_v2")
        refs: list[AssetRef] = []
        for page in paginator.paginate(Bucket=self._bucket, Prefix=key_prefix):
            for obj in page.get("Contents", []):
                key = obj["Key"]
                # `scope`-lose Listings duerfen keine scoped Keys einsammeln.
                if scope is None:
                    # Struktur <tenant>/<kind>/YYYY/MM/<file> → 5 Segmente.
                    # Scoped Keys haben 6. Filter robust gegen Edge-Cases.
                    relative = key[len(f"{tenant_id}/") :]
                    if not relative.startswith(f"{kind.name}/"):
                        continue
                head = self._client.head_object(Bucket=self._bucket, Key=key)
                ref = _ref_from_head(key, obj, head)
                if ref is not None:
                    refs.append(ref)

        return sorted(refs, key=lambda r: r.uploaded_at, reverse=True)

    # -- delete --------------------------------------------------------

    def delete(self, tenant_id: str, ref: AssetRef) -> None:
        validate_tenant_id(tenant_id)
        _assert_key_belongs_to_tenant(tenant_id, ref.key)
        self._client.delete_object(Bucket=self._bucket, Key=ref.key)


# ── Helpers ──────────────────────────────────────────────────────────────


def _iso_utc_now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ref_from_head(key: str, listing_entry: dict, head_resp: dict) -> AssetRef | None:
    meta = {k.lower(): v for k, v in head_resp.get("Metadata", {}).items()}
    kind_name = meta.get(_META_KIND)
    if not kind_name:
        # Object wurde nicht von uns erzeugt — ignorieren.
        return None
    try:
        original_filename = _b64d(meta[_META_ORIG_FILENAME_B64])
    except (KeyError, ValueError):
        original_filename = key.rsplit("/", 1)[-1]
    return AssetRef(
        key=key,
        kind=kind_name,
        scope=meta.get(_META_SCOPE) or None,
        original_filename=original_filename,
        content_type=head_resp.get("ContentType", "application/octet-stream"),
        size=int(listing_entry.get("Size", head_resp.get("ContentLength", 0))),
        etag=meta.get(_META_SHA256, ""),
        uploaded_at=meta.get(_META_UPLOADED_AT, ""),
    )
