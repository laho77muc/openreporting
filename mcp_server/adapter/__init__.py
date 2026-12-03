"""Adapter layer — projects raw config/pipeline files into stable Tool schemas.

Each module here owns the parsing of one data source. The MCP tool layer
calls these and never touches raw files directly. If the upstream schema
breaks (e.g. tenant.json gets a new field shape), the patch lands here.

Versioning: the projected output carries `context_schema_version` (or
analogous field). Increment when a breaking change is made.
"""
