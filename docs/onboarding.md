# Neuen Mandanten in 5 Schritten aufsetzen

Dieser Guide beschreibt den End-to-End-Weg für einen neuen Tenant — vom
leeren `reporting-storage/<tid>/` bis zum ersten grünen Dashboard.

## Schritt 1 — `tenant.json` erstellen

Vorlage ist der Beispiel-Mandant
[`examples/demo-gmbh/tenant.json`](../examples/demo-gmbh/tenant.json):
eine Gesellschaft, SKR03, GKV im generischen Dashboard-Modus. Holding-
Strukturen, ILV, Konsolidierung und UKV beschreibt
[`docs/tenant-schema.md`](tenant-schema.md).

Kopieren und anpassen:

```bash
mkdir -p reporting-storage/<tid>
cp examples/demo-gmbh/tenant.json reporting-storage/<tid>/tenant.json
```

Pflichtfelder durchgehen (siehe [`docs/tenant-schema.md`](tenant-schema.md)):
`tenant_id`, `company_name`, `branding`, `entities`, `cost_centers`,
`guv_positions`, `balance_sheet_positions`. Feature-Flags auf die reale
Mandantenbedürftigkeit zuschneiden.

## Schritt 2 — SuSa-Rohdaten einspielen

DATEV-SuSa-CSV-Export pro Monat und Entity ablegen unter:

```
reporting-storage/<tid>/susa/<entity_id>/SUSA_<xxx>_<xxx>_<YYYYMMDD>_<MM>.csv
```

Im lokalen Repo parallel unter `susa/<entity_id>/` (wird vom Pipeline-Sync
aus dem Storage gespiegelt; im Dev-Modus ohne SSH genügt ein direktes
`cp`). Lose abgelegte CSVs eines Multi-Entity-Mandanten sortiert
[`scripts/ingest_susa.py`](../scripts/ingest_susa.py) anhand der
Mandantennummer im Dateinamen in die Entity-Ordner.

## Schritt 3 — Pipeline laufen lassen

```bash
TENANT_ID=<tid> REPORTING_LOCAL_MODE=1 python3 pipeline/run.py \
    --tenant <tid> --entity <eid> \
    --skip-staff-live --skip-susa-sync --no-susa-commit
```

Was passiert:
- `tenant.json` wird via `load_tenant()` geladen und validiert
- SuSa-CSVs in `susa/<eid>/` werden pro Periode aggregiert
- GuV-JSONs landen unter `data/guv/<eid>/YYYY_MM.json`
- Multi-Entity-Hooks ([apply_ilv_allocations, apply_consolidation](../pipeline/multi_entity_hooks.py))
  sind no-op bei Single-Entity

## Schritt 4 — Dashboard bauen

Einzelner Tenant:

```bash
python3 pipeline/build_dashboard.py --tenant <tid> --entity <eid> \
    --out dashboard/<tid>/<eid>/index.html
```

Alle Tenants auf einmal (Worker-Pattern):

```bash
python3 scripts/build_all_tenants.py
```

Resultat: `dashboard/<tid>/<eid>/index.html` + `reporting_validation.json`.

## Schritt 5 — Integration-Check

```bash
python3 scripts/integration_test.py --tenant <tid> --entity <eid>
```

Prüft:
- Pipeline läuft durch
- Keine unmapped P&L-Konten
- GKV↔UKV-Δ < 1 €
- GuV-Summen sind endlich

Grün = Mandant ist produktionsreif. Rot = meist `guv_positions[].accounts`
unvollständig oder `legacy_overrides` falsch gesetzt.

## Deployment

Siehe [`deploy/Dockerfile`](../deploy/Dockerfile),
[`deploy/docker-compose.yml`](../deploy/docker-compose.yml) und
[`deploy/Caddyfile`](../deploy/Caddyfile) für das Container-Scaffold.
Reverse-Proxy-Routing läuft über Subdomain (`<tid>.reporting.<domain>`),
Wildcard-TLS via Let's Encrypt. Ein Worker-Run pro Build-Zyklus:

```bash
docker compose -f deploy/docker-compose.yml run --rm reporting-worker
```

## Typische Stolperfallen

- **SKR-Variante**: Manche Kontenpläne buchen Erlöse auf 8xxx statt 4xxx. Beim
  Import von neuen Mandanten immer kurz mit einer Beispiel-Periode
  gegenprüfen, ob alle Umsatz-Konten tatsächlich im `umsatzerloese`-Bucket
  landen.
- **Multi-Entity**: `TENANT_ENTITY` env oder `--entity`-Flag ist Pflicht,
  sonst Abbruch. Pro Entity ein eigener Pipeline-Run.
- **`legacy_overrides`**: nur benutzen, wenn einzelne Konten nicht dem
  Default-Range folgen (z.B. historische Abweichungen). Nicht für
  System-Anpassungen — dort lieber `guv_positions[].accounts` anpassen.
- **Feature-Flags**: `ilv=true` ohne `ilv_rules` oder `consolidation=true`
  ohne `consolidation`-Block wirft `NotImplementedError` zur Pipeline-
  Laufzeit. Erst die Regeln pflegen, dann Flag setzen.
