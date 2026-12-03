"""get_tenant_context — the bootstrap tool every CFO session calls first.

Returns the projected TenantContext (schema v1) plus a `_context` envelope
that mirrors what every other tool will also emit. The LLM reads this once
per session and uses it to scope downstream queries.
"""

from __future__ import annotations

from typing import Any

from ..adapter.tenant_context import TENANT_CONTEXT_SCHEMA_VERSION, build_tenant_context
from ..auth import AuthContext
from ..config import Settings


def get_tenant_context(settings: Settings, auth: AuthContext) -> dict[str, Any]:
    """Return the full TenantContext + universal response envelope.

    Raises adapter-level exceptions (TenantContextError) on missing/corrupt
    config — the main loop translates these to MCP errors.
    """
    data = build_tenant_context(settings, auth.scope)
    envelope = {
        "_context": {
            "tenant_id": data["tenant_id"],
            "context_schema_version": TENANT_CONTEXT_SCHEMA_VERSION,
            "principal": auth.scope.principal,
            "last_pipeline_run_ts": data["last_pipeline_run_ts"],
            "warnings": data["warnings"],
        },
        "data": data,
    }
    return envelope
