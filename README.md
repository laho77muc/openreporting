# OpenReporting

Aus einer DATEV-Summen- und Saldenliste (SuSa) ein vollständiges
Management-Reporting: GuV/BWA, Bilanz, Cashflow, Plan/Ist und Konsolidierung,
lesbar im Dashboard und abfragbar per KI über MCP. Der Code ist offen, die
Daten bleiben beim Mandanten.

> Status: im Aufbau, privat. Pipeline, Dashboard, Reporting-API und MCP-Server
> sind hier und laufen produktiv.

## Schnellstart

```bash
docker compose -f deploy/docker-compose.yml up -d --build
# → http://localhost:8080/reporting/        Dashboard der Demo GmbH
# → http://localhost:8080/reporting/admin/  Admin: Mapping, SuSa-Upload, Build
```

Ohne Docker:

```bash
pip install -r requirements.txt
REPORTING_TENANTS_ROOT=examples REPORTING_TENANTS_LAYOUT=flat REPORTING_OUT=_out \
  python -m scripts.build_all_tenants
# → _out/demo/reporting/DEMO/index.html
```

## Aufbau

| Pfad | Inhalt |
|---|---|
| `pipeline/` | SuSa einlesen, Konten auf Positionen mappen, GuV/Bilanz/Cashflow je Monat, ILV und Konsolidierung, Datei `dashboard.json` je Gesellschaft |
| `scripts/` | Orchestrator für alle Mandanten, SuSa-Import und -Diagnose |
| `dashboard/app/` | Statisches Dashboard-Frontend, lädt die Zahlen über die API |
| `dashboard/admin/` | Admin-Oberfläche für Mapping und SuSa-Upload |
| `worker.py`, `deploy/` | HTTP-Worker, der auf Trigger neu baut; Dockerfiles, Compose, systemd-Timer |
| `reporting_api/` | Admin-Backend (FastAPI): Overrides, SuSa- und Asset-Upload, Build-Trigger über den Worker |
| `mcp_server/` | MCP-Server: BWA, Bilanz, Cashflow, Konten, ILV, Plan/Ist für KI-Clients |
| `asset_storage/` | Mandantengetrennte Dateiablage, lokal oder S3-kompatibel |
| `examples/demo-gmbh/` | Beispiel-Mandant mit zwölf synthetischen SuSa-Dateien |
| `docs/` | Schema von `tenant.json`, Plan, Treibern; Onboarding |
| `tools/` | Golden Master, Demo-Generator und -Prüfung, Begriffsprüfung |

Ein Mandant ist ein Verzeichnis `<tid>/` mit `tenant.json` und `susa/`.
Wie man einen neuen aufsetzt, steht in [`docs/onboarding.md`](docs/onboarding.md),
alle Felder in [`docs/tenant-schema.md`](docs/tenant-schema.md), den Betrieb
mit mehreren Mandanten, Anmeldung und MCP in [`docs/betrieb.md`](docs/betrieb.md).
Wie man beiträgt: [`CONTRIBUTING.md`](CONTRIBUTING.md).

## Reporting-API

Die API kennt den Mandanten nur aus dem Header `X-Tenant-Id`, den der
vorgelagerte Reverse-Proxy setzt (nie aus Pfad, Query oder Body). Anmeldung
macht ebenfalls der Proxy, die API protokolliert `Remote-User`. Builds baut
sie nicht selbst, sondern reicht sie an den Worker weiter
(`REPORTING_WORKER_URL`); so gibt es genau eine Warteschlange.

```bash
docker build -f deploy/api.Dockerfile -t openreporting-api .
```

## Demo GmbH

Die Demo ist doppelt gebucht und deshalb ein echter Test der ganzen Kette:
[`tools/make_demo_tenant.py`](tools/make_demo_tenant.py) erzeugt die SuSa,
[`tools/check_demo.py`](tools/check_demo.py) baut und rendert das Dashboard
und verlangt, dass Bilanz-Differenz und Abweichung zur Kasse in jedem Monat
null sind. Beides läuft in der CI.

## Leitsätze

1. Ein Mandant ist Konfiguration, kein Code. Jede Besonderheit lebt in
   `tenant.json`, nie als `if tenant == …`.
2. Jede Zahl ist bis zum Konto nachvollziehbar (SuSa-Zeile → Position → Bericht).
3. Bilanz und Cashflow gehen auf den Cent auf; Abweichungen werden angezeigt,
   nicht versteckt.
4. Selbst hostbar mit einem `docker compose up`.

## Was nie in dieses Repo gehört

- Namen echter Mandanten, ihre Kontonummern, SuSa-Dateien oder Personaldaten
- Tokens, Passwörter, `scope.db`, OIDC-Secrets
- Ausgaben des Golden Masters

Die CI prüft das bei jedem Push: eine Liste verbotener Begriffe (als
Actions-Secret `FORBIDDEN_TERMS`, damit die Liste selbst nichts verrät) und
ein Secret-Scan mit gitleaks.

## Golden Master

Jeder Umbau muss dieselben Zahlen liefern wie die Produktion, auf den Cent.
[`tools/golden_master.py`](tools/golden_master.py) friert die Eingangsdaten
ein, baut einen Code-Stand darauf und vergleicht zwei Läufe:

```bash
# Eingangsdaten vom Server einfrieren (liest nur)
python tools/golden_master.py snapshot --ssh user@host --container reporting-api

# Referenz mit dem Produktionscode, Kandidat mit dem neuen Stand
python tools/golden_master.py run --label ref --code /pfad/zum/bisherigen/code
python tools/golden_master.py run --label kandidat

# Exit-Code 1 bei jeder Abweichung
python tools/golden_master.py compare ref kandidat
```

Verglichen werden zwei Ebenen:

- **JSON:** alle Pipeline-Ausgaben, Zahlen mit Toleranz 0,005 €.
- **Rendering:** jedes Dashboard headless in Chrome, jedes Jahr, GKV und UKV,
  jede Tabellenzelle. Bilanz und Cashflow entstehen erst im Browser; ohne
  diese Ebene blieben Fehler dort unsichtbar.

Die Ablage liegt außerhalb des Repos unter
`~/.local/share/openreporting/golden/` (Rechte 0700), weil sie echte
Finanzdaten enthält.

## Lizenz

Copyright © 2026 Lars Hoffmann (laho.tech)

[GNU Affero General Public License v3.0](LICENSE). Wer OpenReporting
verändert und als Dienst über ein Netzwerk anbietet, muss den Nutzern dieses
Dienstes den Quellcode seiner Fassung zugänglich machen.

Beiträge laufen über ein Developer Certificate of Origin: jeder Commit trägt
`Signed-off-by:` (`git commit -s`).
