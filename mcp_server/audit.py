"""Append-only JSONL audit log.

One line per tool invocation. File rotates by calendar month
(`<YYYY-MM>.jsonl`). No external dependencies — stdlib only.

Each entry captures:
  ts             ISO-8601 UTC timestamp
  principal      "user:<name>" or "token:<label>" (from Scope)
  tenant         resolved tenant_id
  remote_user    raw Remote-User header (forward-auth only)
  groups         raw Remote-Groups (forward-auth only)
  auth_method    "bearer" | "forward_auth"
  tool           tool name invoked
  args           tool arguments (PII caveat: search/q-style strings may carry
                 booking texts; in v1 we accept this — see DESIGN.md, search_konten)
  status         HTTP-equivalent status (200, 403, 500, ...)
  reason         optional short reason string (e.g. "entity_not_in_scope")
  latency_ms     server-side latency

In Phase 1 we only log to disk. Phase 2 may add structured forwarding
(syslog, OpenSearch). The on-disk format is intentionally trivial.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any

from .auth import AuthContext


@dataclass
class AuditLogger:
    """Owns the audit log directory; thread-safe writes."""

    log_dir: Path
    _lock: Lock = Lock()

    def __post_init__(self) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)

    def _current_path(self, ts: datetime) -> Path:
        return self.log_dir / f"{ts.strftime('%Y-%m')}.jsonl"

    def record(
        self,
        *,
        auth: AuthContext | None,
        tool: str,
        args: dict[str, Any] | None,
        status: int,
        reason: str | None = None,
        latency_ms: float | None = None,
    ) -> None:
        ts = datetime.now(UTC)
        entry: dict[str, Any] = {
            "ts": ts.isoformat(),
            "tool": tool,
            "args": args or {},
            "status": status,
        }
        if auth is not None:
            entry["principal"] = auth.scope.principal
            entry["tenant"] = auth.scope.tenant_id
            entry["auth_method"] = auth.auth_method
            if auth.remote_user:
                entry["remote_user"] = auth.remote_user
            if auth.remote_groups:
                entry["groups"] = auth.remote_groups
        if reason:
            entry["reason"] = reason
        if latency_ms is not None:
            entry["latency_ms"] = round(latency_ms, 1)

        line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            with self._current_path(ts).open("a", encoding="utf-8") as f:
                f.write(line + "\n")
