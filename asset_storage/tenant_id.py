"""
Zentrale Validierung der Tenant-ID und der (optionalen) Scope-ID.

Tenant-ID taucht als Key/Prefix an vielen Stellen auf — Filesystem-Pfad,
S3-Object-Key, Log-Labels. Deshalb gehört die Regex an **eine** Stelle.

Format: 1..64 Zeichen aus `[A-Za-z0-9_-]`. Das schließt Path-Traversal
(`..`, `/`, `\\`) und S3-unfreundliche Zeichen (Whitespace, `:`, `*`) aus.
Scope-IDs folgen derselben Regel.
"""

from __future__ import annotations

import re

TENANT_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
SCOPE_ID_RE = TENANT_ID_RE  # identische Regel, aber semantisch eigenständig


class InvalidTenantId(ValueError):
    """Wird geworfen, wenn `validate_tenant_id` fehlschlägt."""


class InvalidScopeId(ValueError):
    """Wird geworfen, wenn `validate_scope_id` fehlschlägt."""


def validate_tenant_id(tenant_id: str) -> str:
    if not tenant_id or not TENANT_ID_RE.fullmatch(tenant_id):
        raise InvalidTenantId(f"Ungültige tenant_id: {tenant_id!r}")
    return tenant_id


def validate_scope_id(scope: str) -> str:
    if not scope or not SCOPE_ID_RE.fullmatch(scope):
        raise InvalidScopeId(f"Ungültige scope: {scope!r}")
    return scope
