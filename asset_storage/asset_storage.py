"""
Tenant-isoliertes Asset-Storage-Interface.

Key-Schema:

    <tenant_id>/<kind>/<YYYY>/<MM>/<uuid>_<file>             # scope=None
    <tenant_id>/<scope>/<kind>/<YYYY>/<MM>/<uuid>_<file>     # scope gesetzt

Nur `put()` baut Keys. `get()/delete()` akzeptieren bestehende Refs und
validieren, dass der Key zum angefragten Tenant gehört (Tenant-Crossing-
Schutz).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from .kinds import KindSpec
from .tenant_id import (
    InvalidScopeId,
    InvalidTenantId,
    validate_scope_id,
    validate_tenant_id,
)

# ── Fehler ───────────────────────────────────────────────────────────────


class AssetStorageError(Exception):
    """Wrapper mit HTTP-Status. Konsumenten mappen auf HTTPException."""

    def __init__(self, message: str, http_status: int = 500):
        super().__init__(message)
        self.http_status = http_status


# ── AssetRef ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class AssetRef:
    """Persistierbarer Zeiger auf ein Asset."""

    key: str  # voller Storage-Key inkl. Tenant-(+Scope-)Prefix
    kind: str  # KindSpec.name
    scope: str | None  # Unter-Gliederung (Entity, Objekt, …)
    original_filename: str
    content_type: str
    size: int
    etag: str  # sha256 hex, backend-unabhängig
    uploaded_at: str  # ISO-8601

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "kind": self.kind,
            "scope": self.scope,
            "original_filename": self.original_filename,
            "content_type": self.content_type,
            "size": self.size,
            "etag": self.etag,
            "uploaded_at": self.uploaded_at,
        }

    @classmethod
    def from_dict(cls, payload: dict) -> "AssetRef":
        return cls(
            key=payload["key"],
            kind=payload["kind"],
            scope=payload.get("scope"),
            original_filename=payload["original_filename"],
            content_type=payload["content_type"],
            size=int(payload["size"]),
            etag=payload["etag"],
            uploaded_at=payload["uploaded_at"],
        )

    @classmethod
    def from_key(cls, key: str) -> "AssetRef":
        """Minimal-Ref, der nur `.key` trägt. Für API-Endpoints, die einen
        Key aus der URL rekonstruieren und `get`/`delete`/`presigned_get_url`
        aufrufen wollen — diese Methoden greifen nur auf `.key` zu. Fuer
        Listings o.ä. ist dieser Ref nicht ausreichend.
        """
        return cls(
            key=key,
            kind="",
            scope=None,
            original_filename="",
            content_type="",
            size=0,
            etag="",
            uploaded_at="",
        )


# ── Helpers ──────────────────────────────────────────────────────────────

_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _sanitize_filename(name: str) -> str:
    base = os.path.basename(name or "")
    cleaned = _SAFE_FILENAME_RE.sub("_", base).strip("._") or "file"
    cleaned = re.sub(r"_+", "_", cleaned)
    return cleaned[:120]


def _build_key(tenant_id: str, kind: KindSpec, filename: str, scope: str | None) -> str:
    now = datetime.now(timezone.utc)
    safe = _sanitize_filename(filename)
    uid = uuid.uuid4().hex[:12]
    if scope is None:
        return f"{tenant_id}/{kind.name}/{now:%Y}/{now:%m}/{uid}_{safe}"
    return f"{tenant_id}/{scope}/{kind.name}/{now:%Y}/{now:%m}/{uid}_{safe}"


def _assert_key_belongs_to_tenant(tenant_id: str, key: str) -> None:
    if not key.startswith(f"{tenant_id}/"):
        raise AssetStorageError("Asset-Key gehört nicht zum Tenant", 403)


def _validate_put_input(
    tenant_id: str,
    kind: KindSpec,
    data: bytes,
    content_type: str,
    scope: str | None,
) -> None:
    try:
        validate_tenant_id(tenant_id)
    except InvalidTenantId as exc:
        raise AssetStorageError(str(exc), 400) from exc

    if scope is not None:
        try:
            validate_scope_id(scope)
        except InvalidScopeId as exc:
            raise AssetStorageError(str(exc), 400) from exc

    if content_type not in kind.allowed_content_types:
        raise AssetStorageError(
            f"Content-Type {content_type!r} für {kind.name!r} nicht erlaubt "
            f"(erlaubt: {sorted(kind.allowed_content_types)})",
            400,
        )

    if len(data) == 0:
        raise AssetStorageError("Leerer Upload", 400)
    if len(data) > kind.max_bytes:
        raise AssetStorageError(
            f"Upload zu groß: {len(data)} > {kind.max_bytes} Bytes für {kind.name!r}",
            413,
        )

    if kind.magic_check is not None:
        try:
            kind.magic_check(data)
        except ValueError as exc:
            raise AssetStorageError(str(exc), 400) from exc


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ── Protocol ─────────────────────────────────────────────────────────────


class AssetStorage(Protocol):
    """Tenant-scoped Object Storage. Sync API.

    `scope` ist optional und landet als zusätzliche Ebene im Key-Schema
    (z.B. `<tenant>/<entity_id>/<kind>/...` für Multi-Entity-Tenants).
    """

    def put(
        self,
        tenant_id: str,
        kind: KindSpec,
        filename: str,
        data: bytes,
        content_type: str,
        *,
        scope: str | None = None,
    ) -> AssetRef: ...

    def get(self, tenant_id: str, ref: AssetRef) -> bytes: ...

    def presigned_get_url(self, tenant_id: str, ref: AssetRef, expires_s: int = 300) -> str: ...

    def list(
        self,
        tenant_id: str,
        kind: KindSpec,
        *,
        scope: str | None = None,
        prefix: str = "",
    ) -> list[AssetRef]: ...

    def delete(self, tenant_id: str, ref: AssetRef) -> None: ...


# ── LocalAssetStorage ────────────────────────────────────────────────────


class LocalAssetStorage:
    """Filesystem-Backend für Dev + Tests.

    Layout:

        <root>/<key>                              # Asset-Bytes
        <root>/<tenant_id>/.meta/<sha1(key)>.json # AssetRef-Felder (für list())
    """

    def __init__(
        self,
        root: Path,
        *,
        url_signing_secret: bytes | None = None,
    ) -> None:
        self._root = Path(root)
        # Ohne Secret ein zufälliges pro Instanz: signierte URLs gelten dann nur
        # bis zum Neustart, aber kein fest eingebautes Secret ist fälschbar.
        self._secret = url_signing_secret or secrets.token_bytes(32)

    # -- paths ---------------------------------------------------------

    def _abs_path(self, key: str) -> Path:
        return self._root / key

    def _meta_path(self, tenant_id: str, key: str) -> Path:
        h = hashlib.sha1(key.encode("utf-8")).hexdigest()
        return self._root / tenant_id / ".meta" / f"{h}.json"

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
        target = self._abs_path(key)
        target.parent.mkdir(parents=True, exist_ok=True)

        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(target)

        ref = AssetRef(
            key=key,
            kind=kind.name,
            scope=scope,
            original_filename=filename,
            content_type=content_type,
            size=len(data),
            etag=_sha256_hex(data),
            uploaded_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        self._write_meta(tenant_id, ref)
        return ref

    def _write_meta(self, tenant_id: str, ref: AssetRef) -> None:
        path = self._meta_path(tenant_id, ref.key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(ref.to_dict(), ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)

    def _read_meta(self, tenant_id: str, key: str) -> AssetRef | None:
        path = self._meta_path(tenant_id, key)
        if not path.exists():
            return None
        return AssetRef.from_dict(json.loads(path.read_text(encoding="utf-8")))

    # -- get -----------------------------------------------------------

    def get(self, tenant_id: str, ref: AssetRef) -> bytes:
        validate_tenant_id(tenant_id)
        _assert_key_belongs_to_tenant(tenant_id, ref.key)
        path = self._abs_path(ref.key)
        if not path.is_file():
            raise AssetStorageError(f"Asset fehlt: {ref.key}", 404)
        return path.read_bytes()

    # -- presigned URL -------------------------------------------------

    def presigned_get_url(self, tenant_id: str, ref: AssetRef, expires_s: int = 300) -> str:
        validate_tenant_id(tenant_id)
        _assert_key_belongs_to_tenant(tenant_id, ref.key)
        exp = int(time.time()) + int(expires_s)
        mac = hmac.new(
            self._secret,
            f"{ref.key}|{exp}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return f"local:///{ref.key}?exp={exp}&sig={mac}"

    def verify_local_url(self, url: str) -> str:
        """Umkehrung zu `presigned_get_url`. Gibt `key` zurück oder wirft
        `AssetStorageError`. Wird vom Download-Endpoint der App genutzt.
        """
        if not url.startswith("local:///"):
            raise AssetStorageError("Kein Local-Signed-URL", 400)
        rest = url[len("local:///") :]
        if "?" not in rest:
            raise AssetStorageError("URL unvollständig", 400)
        key, query = rest.split("?", 1)
        params = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
        try:
            exp = int(params["exp"])
            sig = params["sig"]
        except (KeyError, ValueError) as exc:
            raise AssetStorageError("URL-Parameter ungültig", 400) from exc
        if exp < int(time.time()):
            raise AssetStorageError("Signed URL abgelaufen", 403)
        expected = hmac.new(
            self._secret,
            f"{key}|{exp}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected, sig):
            raise AssetStorageError("Signatur passt nicht", 403)
        return key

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
            base = self._root / tenant_id / scope / kind.name
            rel_prefix = f"{tenant_id}/{scope}/{kind.name}/"
        else:
            base = self._root / tenant_id / kind.name
            rel_prefix = f"{tenant_id}/{kind.name}/"

        if not base.is_dir():
            return []
        out: list[AssetRef] = []
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(self._root).as_posix()
            if prefix and not rel.startswith(f"{rel_prefix}{prefix}"):
                continue
            ref = self._read_meta(tenant_id, rel)
            if ref is not None:
                out.append(ref)
        return sorted(out, key=lambda r: r.uploaded_at, reverse=True)

    # -- delete --------------------------------------------------------

    def delete(self, tenant_id: str, ref: AssetRef) -> None:
        validate_tenant_id(tenant_id)
        _assert_key_belongs_to_tenant(tenant_id, ref.key)
        path = self._abs_path(ref.key)
        if path.exists():
            path.unlink()
        meta = self._meta_path(tenant_id, ref.key)
        if meta.exists():
            meta.unlink()
