# reporting-mcp — MCP-Server für Fragen an das Reporting (streamable HTTP)
#
# Liest nur: Mandantendaten (/data) und die Ausgabe der Pipeline
# (/srv/pipeline-output, das data/-Volume des Workers). Eigener Zustand:
# scope.db und Audit-Log in eigenen Volumes.
#
#     docker build -f deploy/mcp.Dockerfile -t openreporting-mcp .

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
RUN pip install "mcp[cli]>=1.2.0,<2" "httpx>=0.27" "pydantic>=2.5" "uvicorn[standard]>=0.27"

COPY mcp_server/ ./mcp_server/
COPY reporting_store/ ./reporting_store/
COPY tools/mcp_scope.py ./tools/

ENV SCOPE_DB_PATH=/var/lib/reporting-mcp/scope.db \
    AUDIT_LOG_DIR=/var/log/reporting-mcp \
    REPORTING_DATA_ROOT=/data \
    REPORTING_PIPELINE_OUTPUT=/srv/pipeline-output

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/healthz').read()" || exit 1

CMD ["uvicorn", "mcp_server.main:app", "--host", "0.0.0.0", "--port", "8000"]
