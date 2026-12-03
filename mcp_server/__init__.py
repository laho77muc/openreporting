"""reporting-mcp — MCP server for tenant Financial Reporting.

Shared server, multi-tenant via auth-routing:
- Forward-Auth via Caddy + Authelia (Remote-User + Remote-Groups headers) for browser CFOs
- Static Bearer tokens for service accounts (Authorization: Bearer <token>)

Tenant scope is resolved server-side from validated identity headers/tokens; the
X-Tenant-Id header sent to upstream reporting-api (when applicable) is set by this
server, never by client arguments.
"""

__version__ = "0.1.0"
