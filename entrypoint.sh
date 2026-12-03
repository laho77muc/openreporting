#!/bin/sh
# entrypoint.sh — reporting-pipeline-worker
#
# Seit Session E (Repo-Restrukturierung) ist die Pipeline direkt im Image —
# kein git-clone, kein SSH-Deploy-Key, kein separates Repo mehr. Wir starten
# einfach den FastAPI-Worker.
#
# Der Vorgänger-Worker hatte hier git clone + SSH-Setup
# Logik — siehe Git-History.

set -e

echo "[entrypoint] Pipeline-Root: ${PIPELINE_ROOT:-/app}"
echo "[entrypoint] Tenants-Root:  ${REPORTING_TENANTS_ROOT:-/data (default)}"
echo "[entrypoint] Output-Root:   ${REPORTING_OUT:-/srv (default)}"
echo "[entrypoint] Starting worker on :8001"
exec uvicorn worker:app --host 0.0.0.0 --port 8001 --log-level info
