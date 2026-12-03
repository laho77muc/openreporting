# reporting-api — Admin-Backend (FastAPI)
#
# Bedient /reporting/api/{data,susa,assets,build_status,build/trigger}.
# Mandantendaten im Volume /data (dasselbe wie beim Worker). Builds stößt
# die API beim Pipeline-Worker an (REPORTING_WORKER_URL), sie baut nicht
# selbst. Die Pipeline liegt nur für den XLSX-Konverter im Image.
#
#     docker build -f deploy/api.Dockerfile -t openreporting-api .

FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt "boto3>=1.34"

COPY asset_storage/ ./asset_storage/
COPY pipeline/ ./pipeline/
COPY reporting_store/ ./reporting_store/
COPY reporting_api/ ./reporting_api/

ENV REPORTING_API_DATA=/data \
    REPORTING_WORKER_URL=http://reporting-pipeline-worker:8001 \
    REPORTING_API_PIPELINE_OUTPUT=/pipeline-output \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

VOLUME ["/data"]
EXPOSE 8000

# --proxy-headers: X-Forwarded-* vom vorgelagerten Reverse-Proxy annehmen.
CMD ["uvicorn", "reporting_api.main:app", \
     "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
