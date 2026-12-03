# reporting-dashboard (Admin-UI)

Statische Admin-UI für die Reporting-Pipeline (tenant.json editieren,
SuSa-CSVs hochladen, Builds triggern). Wird unter
`<tenant>.<domain>/reporting/admin/` deployed.

## Source-of-Truth

Dieses Verzeichnis ist die einzige Quelle für `index.html`. Das Favicon
liegt eine Ebene höher (`../favicon.png`) und wird vom Dashboard-Build
als globaler Default herangezogen.

Bis 2026-04 gab es zusätzlich `Apps/reporting-dashboard/` als parallele
Source-of-Truth + ein `sync-pipeline-vendor.sh`. Beides ist entfernt —
hier editieren reicht.

## Deployment

Zwei Konsumenten holen sich `index.html` aus diesem Verzeichnis ins
Image:

* **reporting-pipeline-worker** — `Dockerfile` macht `COPY dashboard/`
  (Build-Context = `Backend/reporting-pipeline/`).
* **reporting-api** — `Dockerfile` macht
  `COPY Backend/reporting-pipeline/dashboard/admin/index.html …`
  (Build-Context = Outer-Monorepo-Root).

Der Pipeline-Orchestrator (`scripts/build_all_tenants.py`) bündelt das
Admin-UI bei jedem Build pro Tenant nach
`<REPORTING_OUT>/<srv_name>/reporting/admin/`. Auf Prod ist das direkt
`/srv/<srv>/reporting/admin/` (Bind-Mount), lokal `_out/`.
