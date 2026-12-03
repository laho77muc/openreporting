# Betrieb

OpenReporting besteht aus drei Diensten und einem Webserver. Alle lesen
dieselben Mandantendaten; gebaut wird nur an einer Stelle, im Worker.

```
Browser ──► Reverse-Proxy (Anmeldung, setzt X-Tenant-Id)
              ├─ /reporting/<E>/     statisches Frontend (index.html, app.js)
              ├─ /reporting/api/…    reporting-api ── POST /trigger ──► Worker
              │     └─ /api/dashboard/<E>  Zahlen fürs Frontend   ◄── Worker schreibt
              └─ MCP-Host /mcp       reporting-mcp (liest nur)
```

| Dienst | Image | Port | schreibt | liest |
|---|---|---|---|---|
| Worker | `deploy/Dockerfile` | 8001 (intern) | Dashboards (`/srv`), Ausgabe (`/app/data`), Status | Mandanten (`/data`) |
| reporting-api | `deploy/api.Dockerfile` | 8000 | Mandanten (`/data`: Overrides, SuSa, Assets) | Ausgabe (`/pipeline-output`: Dashboards) |
| reporting-mcp | `deploy/mcp.Dockerfile` | 8000 | scope.db, Audit-Log | Mandanten, Ausgabe |

Für einen einzelnen Mandanten ohne Anmeldung reicht
`deploy/docker-compose.yml` (siehe README). Dieses Dokument beschreibt den
Betrieb für mehrere Mandanten.

## Volumes

| Volume | Inhalt | Wer |
|---|---|---|
| Mandanten `/data/<tid>/` | `tenant.json`, `susa/`, `reporting_overrides.json`, `drivers.json`, `staff.json`, optional `pexcom/current.json` | API schreibt, Worker und MCP lesen |
| Ausgabe `/app/data` (in API und MCP nur lesend eingehängt) | `guv/<tid>/<entity>/<YYYY>_<MM>.json`, `dashboard/<tid>/<entity>.json`, `validation/<tid>/<entity>.json`, `last_run/<tid>.json`, `personnel/` | Worker schreibt, API und MCP lesen |
| Web `/srv/<srv_name>/reporting/` | je Gesellschaft `index.html`, `app.js`, `favicon.png` und `dashboard.json` (Rückfall ohne API, Vorschau-Builds), Admin-Oberfläche, Landing-Page | Worker schreibt, Webserver liest |

Das Web-Verzeichnis gehört dem Webserver. Abnehmer wie der MCP-Server lesen
nur das Ausgabe-Volume.

## Worker

| Variable | Standard | Bedeutung |
|---|---|---|
| `REPORTING_OUT` | `/srv` | Ziel der Dashboards |
| `REPORTING_STATUS_PATH` | `/data/reporting/build_status.json` | Status des letzten Laufs |
| `REPORTING_DEBOUNCE_SECONDS` | `10` | Trigger innerhalb dieser Zeit werden zu einem Lauf |
| `REPORTING_INITIAL_BUILD` | `1` | beim Start einmal bauen |
| `REPORTING_PIPELINE_TIMEOUT` | `600` | Sekunden je Lauf |

`POST /trigger` mit `{"tenant": "<tid>"}` baut einen Mandanten, ohne Body
alle. Ein Lauf zur Zeit; Trigger während eines Laufs werden nachgeholt.
Regelmäßige Läufe stößt ein Timer an (`deploy/systemd/`, alle 15 Minuten).
Den Worker nie öffentlich erreichbar machen: `/trigger` hat keine Anmeldung.

## reporting-api

| Variable | Standard | Bedeutung |
|---|---|---|
| `REPORTING_API_DATA` | `/data` | Mandantenwurzel |
| `REPORTING_WORKER_URL` | `http://reporting-pipeline-worker:8001` | Worker für Build-Button und Status |
| `REPORTING_API_PIPELINE_OUTPUT` | `/pipeline-output` | Ausgabe-Volume des Workers, Quelle von `/api/dashboard/<entity>` |
| `REPORTING_API_BACKUPS_KEEP` | `20` | Sicherungen der Overrides je Mandant |
| `REPORTING_API_MAX_SUSA_BYTES` | 20 MB | Obergrenze je SuSa-Upload |
| `REPORTING_ASSET_BACKEND` | `local` | `local` oder `s3` |
| `REPORTING_ASSET_LOCAL_ROOT` | `/data/_assets` | Ablage bei `local` |
| `REPORTING_S3_BUCKET`, `_ENDPOINT`, `_REGION`, `_ACCESS_KEY`, `_SECRET_KEY` | — | Ablage bei `s3` |

**Mandantentrennung:** Die API kennt den Mandanten ausschließlich aus dem
Header `X-Tenant-Id`. Der Reverse-Proxy muss ihn setzen und einen vom Browser
mitgeschickten Wert überschreiben, z. B. aus der Subdomain. Kein Endpunkt
nimmt einen Mandanten aus Pfad, Query oder Body. `Remote-User` (vom Proxy nach
der Anmeldung) landet nur im Protokoll.

## Dashboard-Frontend

`dashboard/app/` ist für alle Mandanten gleich: `index.html` und `app.js`
rendern GuV, Bilanz und Cashflow im Browser. Die Zahlen und alles
Mandantenspezifische (Firmenname, Farben, Positionen, UKV-Zuordnung) stehen
in einem `dashboard.json` je Gesellschaft, das `pipeline/build_dashboard.py`
schreibt. Der Lader in `index.html` holt es in dieser Reihenfolge:

1. `window.__OPENREPORTING_PAYLOAD__`, falls schon gesetzt (Export, Tests),
2. `GET …/reporting/api/dashboard/<entity>` über die API,
3. `dashboard.json` im selben Verzeichnis (Vorschau-Builds `_<variant>/`,
   Hosting ohne API).

Schema `schema: 1`: `{tenant_id, entity, data: {months, annual, years}, config}`.
Ein neues Feld in `config` ist abwärtskompatibel; Umbenennen oder Entfernen
erhöht `schema`.

## reporting-mcp

| Variable | Standard | Bedeutung |
|---|---|---|
| `REPORTING_DATA_ROOT` | `/data` | Mandantenwurzel (nur lesen) |
| `REPORTING_PIPELINE_OUTPUT` | `/srv/pipeline-output` | Ausgabe-Volume des Workers (nur lesen) |
| `SCOPE_DB_PATH` | `./scope.db` | Zugänge (eigenes Volume) |
| `AUDIT_LOG_DIR` | `./audit` | ein JSONL je Monat (eigenes Volume) |
| `OIDC_ISSUER` | leer = aus | Aussteller der Zugriffstoken |
| `OIDC_INTERNAL_BASE` | = Issuer | derselbe Dienst im internen Netz |
| `MCP_PUBLIC_URL` | — | öffentliche URL, zeichengenau wie im Connector (Pflicht mit OIDC) |
| `STATIC_TOKENS_ALLOWED` | `1` | Service-Tokens zulassen |
| `FORWARD_AUTH_TRUSTED` | `0` | `Remote-User` vom Proxy glauben |
| `MCP_ALLOWED_HOSTS` | localhost | erlaubte Host-Header (DNS-Rebinding-Schutz) |

**Anmeldung**, in dieser Reihenfolge geprüft:

1. **OIDC** (Normalfall): Claude holt sich über den Connector ein
   Zugriffstoken beim Aussteller. Der Server prüft es über dessen
   `userinfo`-Endpunkt und sucht den Benutzernamen in `user_scope`.
   Getestet mit Authelia; der Aussteller muss die MCP-URL als `audience`
   des Clients kennen.
2. **Service-Token**: für Dienste ohne Browser. Nur der SHA-256 liegt in
   `service_tokens`. Mit `STATIC_TOKENS_ALLOWED=0` abschalten, sobald keiner
   mehr gebraucht wird.
3. **Forward-Auth**: `Remote-User` vom Proxy, nur mit `FORWARD_AUTH_TRUSTED=1`
   und nur, wenn der Proxy den Header immer selbst setzt.

Wer was sieht, steht allein in der scope.db: Mandant, Gesellschaften,
Konzernsicht, Tools. Eine Person kann mehrere Mandanten haben (eine Zeile je
Mandant, Rechte je Mandant); dann wählt Claude per Parameter `tenant`, und
der Server prüft die Wahl gegen die Freigaben. Ohne `tenant` liefert
`get_tenant_context` die Liste der Mandanten. Service-Tokens gelten für genau
einen Mandanten. `*` bei Tools schließt Einzelgehälter
(`get_personalplanung`) nicht ein, die müssen namentlich dazu. Pflege:

```bash
docker exec -it reporting-mcp python tools/mcp_scope.py list
docker exec -it reporting-mcp python tools/mcp_scope.py user anna.muster --tenant acme
docker exec -it reporting-mcp python tools/mcp_scope.py user gf.tochter --tenant acme --entities OPA --no-consolidated
docker exec -it reporting-mcp python tools/mcp_scope.py user anna.muster --tenant zweitfirma
docker exec -it reporting-mcp python tools/mcp_scope.py remove-user anna.muster --tenant zweitfirma
```

`/healthz` antwortet ohne Abhängigkeiten, `/readyz` prüft zusätzlich, ob der
OIDC-Aussteller Tokens noch prüfen kann. Für den Container-Healthcheck
`/readyz` nehmen.

## Sicherungen

Zu sichern sind das Mandanten-Volume (SuSa, Overrides) und die scope.db.
Ausgabe und Dashboards entstehen bei jedem Lauf neu. Die API legt vor jedem
Speichern der Overrides eine Kopie unter `/data/<tid>/backups/` ab.
