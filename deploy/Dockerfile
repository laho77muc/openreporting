FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Pipeline-Code direkt ins Image (kein git-clone-at-runtime mehr).
# Der Vorgänger-Worker hat ein separates Single-Tenant-
# Repo geklont; seit Session E ist die Pipeline gebündelt — Multi-Tenant-Build
# über scripts/build_all_tenants.py.
COPY pipeline/ ./pipeline/
COPY reporting_store/ ./reporting_store/
COPY scripts/ ./scripts/
COPY docs/ ./docs/
COPY dashboard/ ./dashboard/
COPY worker.py ./
COPY entrypoint.sh ./
RUN chmod +x entrypoint.sh

# Tenant-Daten (tenant.json + SuSa) liegen im Volume `/data/<tid>/`.
# Build-Output landet im Volume `/srv/<srv>/reporting/<entity>/`.
# pipeline._paths erkennt /data automatisch (flat-Layout).
VOLUME ["/data", "/srv"]

ENV REPORTING_LOCAL_MODE=1 \
    REPORTING_OUT=/srv \
    PIPELINE_ROOT=/app \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

EXPOSE 8001

ENTRYPOINT ["/app/entrypoint.sh"]
