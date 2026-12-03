"""Tool implementations — one module per MCP tool.

Each tool is registered with the FastMCP server in `main.py`. Tools should:
  1. Read the current auth context from the ContextVar set by middleware.
  2. Enforce tool allow-listing via Scope.tool_allowed (defensive, in addition
     to FastMCP-level filtering if present).
  3. Delegate parsing to an adapter module; never touch raw files directly.
  4. Wrap responses in the standard envelope `{_context, data}`.
"""
