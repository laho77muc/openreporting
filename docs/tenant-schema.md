# tenant.json — Schema v1

Zentrale Konfiguration eines Mandanten. Lebt im Storage-Container unter `reporting-storage/<tenant>/tenant.json`. Pipeline und Dashboard lesen daraus; Admin-UI editiert sie.

Ziel: **alles was zwischen Mandanten variiert**, steht hier — Code bleibt generisch.

---

## Dateilayout

```
reporting-storage/<tenant>/
  tenant.json          # diese Datei
  drivers.json         # optional: Business-Driver-Zeitreihen (SVE, Seats, …) → drivers-schema.md
  plan.json            # optional: Budget/Plan auf Positions-Ebene → plan-schema.md
  staff.json           # synced von Pexcom (oder manuell)
  logo.png             # optional, Branding
  favicon.png          # optional
  susa/
    <entity_id>/
      YYYY-MM.csv      # DATEV-Export
      YYYY-MM_pf.csv   # optional: Proforma (nur wenn features.proforma)
  validation/
    latest.json        # Pipeline-Output: Konsistenz-Checks (GKV↔UKV, BS-Identität, CF↔Kasse)
```

Single-Entity-Mandanten haben genau einen Entity-Ordner, Multi-Entity-Mandanten mehrere. Die Ordnernamen matchen `entities[*].id`.

---

## Top-Level-Felder

| Feld | Typ | Pflicht | Beschreibung |
|---|---|---|---|
| `schema_version` | int | ✓ | Aktuell `1`. Bei Breaking Changes inkrementieren. |
| `tenant_id` | string | ✓ | Slug, matcht Subdomain und Ordnername (z. B. `demo-gmbh`). |
| `company_name` | string | ✓ | Anzeigename im Dashboard. |
| `locale` | string | – | Default `"de-DE"`. Für Zahlenformat und Datum. |
| `currency` | string | – | ISO-4217, Default `"EUR"`. Label-Anzeige im Dashboard. **Keine FX-Konvertierung** — SuSa-Werte müssen bereits in dieser Währung vorliegen. |
| `chart_of_accounts` | string | – | Informativ: `"SKR03"` / `"SKR04"` etc. Wird nicht interpretiert. |
| `fiscal_year_start_month` | int | – | Default `1`. Kalenderjahr = Geschäftsjahr. |
| `branding` | object | – | Farben, Logo. Siehe unten. |
| `features` | object | ✓ | Feature-Flags (Whitelist, alle required mit Default). Siehe unten. |
| `entities` | array | ✓ | Mindestens 1 Eintrag. Siehe unten. |
| `cost_centers` | array | ✓ | Abteilungen/Kostenstellen. Single Source of Truth — Pexcom liest diese, staff.json referenziert sie. |
| `parameters` | object | – | Allgemeine Konstanten (Steuersatz, Sozialabgaben, Zinssatz). |
| `guv_positions` | array | ✓ | GuV-Mapping (ersetzt `config/guv_mapping.yaml` positions). |
| `balance_sheet_positions` | array | ✓ | BS-Mapping (ersetzt `config/guv_mapping.yaml` balance_sheet_positions). |
| `revenue_types` | array | – | Sub-Breakdown der Umsatzerlöse (Umsatzarten). Leer = kein Breakdown. |
| `ukv_buckets` | object | – | Nur wenn `features.ukv_buckets`. Kostenstellen- und Positions-Mapping. |
| `ilv_rules` | array | – | Nur wenn `features.ilv`. Regeln für interne Leistungsverrechnung. |
| `consolidation` | object | – | Nur wenn `features.consolidation`. Root-Entity, Eliminierungen. |
| `opening_balances` | object | – | Eröffnungsbilanz-Override pro Entity/Jahr. Fallback auf DATEV-EB aus Januar-SuSa. |
| `personnel` | object | – | Staff-Datenquelle. |
| `variants` | object | – | Vorschau-Builds mit abweichenden Feature-Flags. Siehe unten. |

---

## `branding`

```json
{
  "primary_color": "#20B2AA",
  "secondary_color": "#37474F",
  "company_name_html": "<span>Brand</span>Name GmbH",
  "logo_url": "logo.png",
  "favicon_url": "favicon.png"
}
```

- `primary_color` → CSS `--orange` (Akzent: Tabs, Buttons, KPI-Border, Table-Title-Underline).
- `secondary_color` → CSS `--navy` (Header-Hintergrund, Table-Headerzellen). `--navy-light` wird per `color-mix()` abgeleitet.
- `company_name_html` *(optional)* — HTML-Snippet für die Header-H1 (z.B. Brand-Highlight via `<span>`). Wird ohne Escape eingesetzt, also nur aus der vertrauenswürdigen `tenant.json` gefüllt. Fehlt der Key, wird `company_name` plain (escaped) angezeigt.
- `logo_url` / `favicon_url` — relative Pfade zum Tenant-Root, werden clientseitig geladen (Favicon ist heute bereits als data-URI im Dashboard-HTML eingebettet).

---

## `features`

Jede Flag muss gesetzt sein (kein implizites `false`). Das verhindert Schleichmigrationen und macht Config-Diffs auditierbar.

| Flag | Default | Bedeutung |
|---|---|---|
| `multi_entity` | `false` | Zeige Entity-Tabs im Dashboard. |
| `consolidation` | `false` | Zeige aggregierte Konsolidierungssicht. Setzt `multi_entity` voraus. |
| `ilv` | `false` | Aktiviere ILV-Allocator. Setzt `multi_entity` voraus. |
| `ukv` | `true` | Zeige UKV-Toggle neben GKV. |
| `ukv_buckets` | `false` | UKV nutzt Kostenstellen-Buckets. Setzt `ukv` voraus. |
| `proforma` | `false` | Akzeptiere `*_pf.csv` für Plan/Budget-Vergleich. |
| `plan_comparison` | `false` | Zeige Plan-vs-Ist in GuV. |
| `forecast` | `false` | Forecast-Toggle im Dashboard. |
| `forschungszulage` | `false` | Separate BS-Zeile + CF-Zeile für Forschungszulage. |
| `gesamtleistung` | `false` | GuV-Kopf nach § 275 Abs. 2 Nr. 1–3: eigener Block „GESAMTLEISTUNG" (Umsatzerlöse + Bestandsveränderung + aktivierte Eigenleistungen), sonstige betriebliche Erträge separat darunter. Aus = alles im bisherigen „ERLÖSE"-Block. Beeinflusst **nur die Darstellung**, nie das Ergebnis. Setzt Positionen der Kategorien `inventory_change`/`own_work_capitalized` voraus. |
| `ukv_hk_model` | `false` | Echte UKV: aktiviert den Aktivierungsabzug aus `ukv_buckets.inventory_offset`, sodass der COGS-Block die Herstellungskosten der *abgesetzten* Leistungen zeigt (§ 275 Abs. 3 Nr. 2) statt der Periodenkosten. Braucht `inventory_offset` in `ukv_buckets`; ohne beides bleibt die UKV eine Kostenstellen-Absorption. |
| `bs_running_result_in_ek` | `false` | SuSa-EK enthält bereits das laufende Jahresergebnis (z.B. durch monatliche Buchung des StB oder via Saldenvorträge 9000). Default `false` blendet eine zusätzliche Passiva-Zeile „Jahresergebnis (lfd.)" = Σ EBT YTD ein, damit die Bilanz unterjährig balanciert. Auf `true` setzen, falls Bilanz schon ohne diese Zeile ausgeglichen ist (sonst Doppelzählung). |

Abhängigkeiten werden bei Config-Load validiert. Inkonsistente Kombinationen (`ilv=true` ohne `multi_entity`) sind Fehler.

---

## `variants` (optional)

Vorschau-Builds: dieselben Daten, andere Feature-Flags, eigenes Ausgabeverzeichnis.
Gedacht für Umbauten, die live reviewt werden sollen, bevor sie das
Produktiv-Dashboard verändern.

```json
"variants": {
  "next": {
    "note": "Vorschau GKV/UKV-Umbau — siehe docs/GKV-UKV-PLAN.md",
    "features": { "gesamtleistung": true, "ukv_hk_model": true }
  }
}
```

```bash
python scripts/build_all_tenants.py --variant next
```

- Ausgabe nach `<srv>/reporting/<entity>/_<name>/` statt `<srv>/reporting/<entity>/`.
  Die Vorschau liegt damit direkt unter dem Dashboard, das sie ersetzen soll,
  innerhalb derselben statischen Caddy-Route — **keine Caddy-Änderung**,
  derselbe Authelia-Schutz.
- Das Prod-Verzeichnis bleibt unangetastet; `admin/` und der `tenant.json`-Spiegel
  werden bei Variant-Builds bewusst **nicht** geschrieben.
- Das Vorschau-Dashboard trägt einen nicht wegklickbaren Banner mit Link aufs
  Produktiv-Dashboard.
- Neben `features` kann ein Variant-Block auch `ukv_buckets` überschreiben —
  sektionsweise (`buckets`, `cost_center_mapping`, `position_mapping`,
  `position_splits`, `cost_center_splits`, `inventory_offset`). Wer eine
  Sektion angibt, ersetzt sie vollständig; nicht genannte bleiben stehen. So
  läuft eine neue Kostenzuordnung in der Vorschau, während Prod unverändert
  bleibt.
- Anders als `reporting_overrides.json` (Admin-UI, darf nur *bestehende*
  Feature-Keys umschalten) darf ein Variant-Block **neue** Keys einführen — für
  Sektionen, die es in `features` noch gar nicht gibt. Das Overlay wird nach den
  Admin-Overrides angewandt.
- Der Name landet als Verzeichnisname im Web-Root und ist deshalb auf
  `[a-z0-9-]{1,32}` beschränkt.
- Mandanten ohne den angeforderten Block werden übersprungen. Ein Variant-Name,
  den kein Mandant deklariert, ist ein harter Fehler (Exit-Code 1) — sonst
  schriebe ein Vertipper still ein Prod-identisches Dashboard ins
  Vorschau-Verzeichnis.
- Rollout = Flag in `features` umlegen; der Variant-Block kann danach weg.

---

## `entities`

```json
[
  { "id": "HOL", "name": "Beispiel Holding GmbH", "role": "holding",   "parent_id": null },
  { "id": "OPA", "name": "Beispiel Betrieb GmbH",  "role": "operating", "parent_id": "HOL" },
  { "id": "ATX", "name": "Beispiel Austria GmbH",  "role": "operating", "parent_id": "HOL",
    "susa_format": "at_xlsx" }
]
```

| Feld | Typ | Pflicht | Beschreibung |
|---|---|---|---|
| `id` | string | ✓ | Max 5 Zeichen empfohlen. Matcht SuSa-Ordnername. Unique pro Tenant. |
| `name` | string | ✓ | Anzeigename. |
| `role` | `"holding"`/`"operating"` | – | Default `"operating"`. |
| `parent_id` | string/null | – | Nur für Konsolidierung. |
| `susa_format` | string | – | `"at_xlsx"`: Gesellschaft liefert eine österreichische Saldenliste als XLSX; die Admin-Oberfläche zeigt dafür ein eigenes Ablagefeld. Ohne Angabe: DATEV-CSV. |

Single-Entity: genau 1 Eintrag, `parent_id: null`, `role: "operating"`.

---

## `cost_centers`

```json
[
  { "id": "ADM", "label": "Administration" },
  { "id": "IT",  "label": "Information Technology" },
  { "id": "SAL", "label": "Sales" },
  { "id": "OPS", "label": "Operations" }
]
```

**Single Source of Truth** für Abteilungen/Kostenstellen. Referenziert von:
- `staff.json` (Pexcom-Output) in `allocation`-Keys
- `ukv_buckets.cost_center_mapping`-Keys
- Pexcom-UI liest sie aus diesem Tenant-Storage und zeigt sie als Dropdown in den Allocation-Feldern (Pexcom hat kein eigenes Cost-Center-Schema mehr)

| Feld | Typ | Pflicht | Beschreibung |
|---|---|---|---|
| `id` | string | ✓ | Max 5 Zeichen empfohlen. Unique pro Tenant. |
| `label` | string | ✓ | Anzeigename in Pexcom, Staff-Editor, Dashboard-KPIs. |

Pipeline validiert beim Lesen:
- Jeder `entity` in `staff.json` existiert in `tenant.entities`
- Jeder `allocation`-Key in `staff.json` existiert in `tenant.cost_centers`
- Jeder `cost_center_mapping`-Key in `ukv_buckets` existiert in `tenant.cost_centers`

---

## `parameters`

```json
{
  "tax_rate": 0.30,
  "ag_sozialabgaben": 0.20,
  "zinssatz": 0.08,
  "abschreibung_default": 0.167
}
```

Freies Dictionary. Pipeline zieht sich relevante Keys via `config.parameters.get("tax_rate", default)`. Keine Schema-Validierung auf Keys — das wäre zu restriktiv für tenant-spezifische Kennzahlen.

---

## `guv_positions`

```json
[
  {
    "id": "umsatzerloese",
    "name": "Umsatzerlöse",
    "category": "revenue",
    "accounts": ["4000-4799"],
    "sign": "credit"
  },
  {
    "id": "personalkosten",
    "name": "Personalkosten",
    "category": "opex",
    "accounts": ["6000-6199"],
    "sign": "debit"
  }
]
```

| Feld | Typ | Pflicht | Beschreibung |
|---|---|---|---|
| `id` | string | ✓ | Stabiler Key, von anderen Sections referenziert (z.B. `ukv_buckets.position_mapping`). |
| `name` | string | ✓ | Anzeigename, frei wählbar. Kennzahlen und Cashflow greifen über die `id` zu; nur wer abweichend zuordnen oder aufteilen will, braucht `dashboard_mapping`. |
| `category` | enum | ✓ | Siehe Tabelle unten. Fehlt der Wert (oder ist er nicht aus der feinen Domäne), wird er aus `id`/`name`/`sign` erschlossen. |
| `accounts` | array<string> | ✓ | Konten oder Ranges (`"4000-4799"`). First-match-wins (Reihenfolge der Positionen wichtig). |
| `sign` | `"credit"`/`"debit"` | ✓ | Vorzeichen-Konvention aus SuSa. |

Reihenfolge der Liste = UI-Reihenfolge im Dashboard.

### `category`-Domäne

| Wert | GuV-Block | Bemerkung |
|---|---|---|
| `revenue` | Umsatzerlöse | Nenner für Gross Margin und EBITDA-Marge. |
| `inventory_change` | Gesamtleistung | § 275 Abs. 2 Nr. 2. `sign: credit`, **darf negativ werden** (Bestandsabbau). |
| `own_work_capitalized` | Gesamtleistung | § 275 Abs. 2 Nr. 3. `sign: credit`. |
| `other_income` | Sonstige betriebliche Erträge | § 275 Abs. 2 Nr. 4. |
| `ilv_revenue` | Erlöse | Intercompany-Erlöse. |
| `cogs` / `personnel` / `opex` / `ilv_expense` | Aufwendungen | Alle im EBITDA. |
| `depreciation` | Abschreibungen | Zwischen EBITDA und EBIT. |
| `financial` | Finanz- & neutrales Ergebnis | Gemischte Vorzeichen erlaubt (per Position `sign`). |

`inventory_change` und `own_work_capitalized` zählen **immer** ins EBITDA, auch
wenn `features.gesamtleistung` aus ist — das Flag steuert nur, ob sie in einem
eigenen Block „GESAMTLEISTUNG" stehen oder als Detailzeilen unter „ERLÖSE".
Andernfalls verschwänden gebuchte Beträge lautlos aus dem Ergebnis.

Wichtig beim Mapping: die beiden Positionen müssen in `guv_positions` **vor** der
Auffang-Position für sonstige Erträge stehen, sonst schluckt deren Range die
Konten (First-Match-Wins). SKR03: `8960-8989` Bestandsveränderung, `8990-8999`
aktivierte Eigenleistungen.

---

## `balance_sheet_positions`

```json
[
  {
    "id": "kasse",
    "name": "Kassenbestand / Bankguthaben",
    "side": "aktiva",
    "group": "liquid",
    "accounts": ["1000-1099", "1800-1899"],
    "sign": "debit"
  }
]
```

| Feld | Typ | Pflicht | Beschreibung |
|---|---|---|---|
| `id` | string | ✓ | Bestimmt die Zeile im Bilanz-Dashboard (siehe unten). |
| `name` | string | ✓ | Anzeigename, frei wählbar. |
| `side` | `"aktiva"`/`"passiva"` | ✓ | Bilanzseite. |
| `group` | string | – | Informativ für Sortierung: `liquid`, `receivables`, `inventory`, `fixed`, `equity`, `provisions`, `liabilities`, `other`. |
| `accounts` | array<string> | ✓ | Konten/Ranges. |
| `sign` | `"credit"`/`"debit"` | ✓ | Bilanzseite-Konvention. |

### Zeilen im Bilanz-Dashboard

Das Bilanz-Dashboard hat eine feste Gliederung. Welche Position in welche
Zeile fällt, bestimmt ausschließlich ihre `id`; der `name` ist frei. Erlaubte
IDs:

| `id` | Zeile |
|---|---|
| `kasse` | Kassenbestand / Bank |
| `fordLL` | Forderungen aus Lieferungen und Leistungen |
| `ilvForderungen` | Forderungen aus konzerninternen Leistungen |
| `vorraete` | Vorräte |
| `unfertigeLstg` | Unfertige Leistungen |
| `anlage` | Anlagevermögen |
| `finanzanlagen` | Finanzanlagen |
| `darlehenAnVU` | Darlehen an verbundene Unternehmen |
| `vorsteuer` | Vorsteuer |
| `forschungszulage` | Forschungszulage |
| `sonstUV` | Sonstiges Umlaufvermögen |
| `eigenkapital` | Eigenkapital |
| `rueckst` | Rückstellungen |
| `verbLL` | Verbindlichkeiten aus Lieferungen und Leistungen |
| `darlehen` | Darlehensverbindlichkeiten |
| `verbVerbUnt` | Verbindlichkeiten gegenüber verbundenen Unternehmen |
| `ust` | Umsatzsteuer |
| `lohnVerb` | Lohn- und Gehaltsverbindlichkeiten |
| `passRAP` | Passive Rechnungsabgrenzung |
| `sonstVerb` | Sonstige Verbindlichkeiten |
| `konsDiffIc` | Konsolidierungsdifferenz (nur Gruppe) |

Eine Position mit anderer `id` erscheint nicht im Dashboard; der Build warnt
dann („Bilanzpositionen ohne Dashboard-Platz“). Heißt dieselbe Position in
`legacy_overrides` anders, summiert das Dashboard alle Namen dieser ID.

---

## `revenue_types` (optional)

```json
[
  { "id": "hw",  "label": "Hardware",     "accounts": ["4000-4099"], "driver_id": null },
  { "id": "sub", "label": "Subscription", "accounts": ["4100-4199"], "driver_id": "seats" },
  { "id": "srv", "label": "Services",     "accounts": ["4200-4299"], "driver_id": "hours" }
]
```

Sub-Breakdown innerhalb der GuV-Position `Umsatzerlöse`. Dashboard zeigt Aufteilung (Tabelle oder Stackbar). Summe muss sich in der Umsatzerlöse-Position wiederfinden (Admin-UI validiert).

`driver_id` (optional) verlinkt auf `drivers.json`. Wenn gesetzt: Dashboard zeigt Unit Economics (Revenue / Q). In v2 Basis für P×Q-Planung.

Leer/absent → kein Breakdown.

---

## `ukv_buckets` (nur wenn `features.ukv_buckets`)

```json
{
  "buckets": [
    { "id": "pexCOGS",    "label": "Variable Herstellung",  "kind": "cogs" },
    { "id": "pexGAD",     "label": "Allgemeine Verwaltung", "kind": "gad" },
    { "id": "pexSAL",     "label": "Go-To-Market",          "kind": "sal" },
    { "id": "pexOps",  "label": "Operations Fixkosten",  "kind": "ops" },
    { "id": "pexDev", "label": "Product & Engineering", "kind": "dev" }
  ],
  "cost_center_mapping": {
    "PRD": "pexCOGS",
    "ADM": "pexGAD",
    "SAL": "pexSAL",
    "OPS": "pexOps",
    "RND": "pexDev",
    "ENG": "pexDev"
  },
  "position_mapping": {
    "materialSerie":       "pexCOGS",
    "materialPrototyping": "pexDev",
    "fremdleistungen":     "pexDev",
    "raumkosten":          "pexGAD",
    "werbekosten":         "pexSAL",
    "reisekosten":         "pexSAL",
    "itLizenzen":          "pexDev",
    "beratungskosten":     "pexGAD",
    "buchfuehrungskosten": "pexGAD",
    "sonstigeAufwand":     "pexGAD"
  }
}
```

- `buckets`: Liste. `kind` ist ein fester enum (`cogs`/`gad`/`sal`/`ops`/`dev`) — Buckets mit `kind: "cogs"` werden zuerst gerendert, gefolgt von Rohertrag und Gross Margin. Alle übrigen folgen in Array-Reihenfolge. Labels sind frei.
- `buckets[].subtotal` *(optional)*: zieht nach diesem Block eine Zwischensumme
  (Σ Erlöse minus alle bis dahin gerenderten Kosten). `subtotal_margin` ergänzt
  die Prozentzeile dazu — Nenner ist immer Σ Erlöse, damit die Stufen
  vergleichbar bleiben. Damit lässt sich eine **gestaffelte
  Deckungsbeitragsrechnung** rein über die Konfiguration bauen:

  ```json
  { "id": "dbVar",  "label": "Variable Kosten", "kind": "ops",
    "subtotal": "Deckungsbeitrag I", "subtotal_margin": "DB I in % vom Umsatz" },
  { "id": "dbProd", "label": "Fixkosten Produktion", "kind": "ops",
    "subtotal": "Deckungsbeitrag II", "subtotal_margin": "DB II in % vom Umsatz" }
  ```

  Ohne `kind: "cogs"`-Bucket entfällt der Rohertrag-Block; die Gliederung
  besteht dann nur aus den konfigurierten Stufen, z. B. als `variants.db`
  neben der Vollkosten-Sicht.
- `cost_center_mapping`: Personalkosten je Kostenstelle → Bucket (1:1).
- `position_mapping`: GuV-Position (via `id`) → Bucket (1:1). Keys matchen `guv_positions[*].id`.

### Anteilige Zuordnung: `position_splits` und `cost_center_splits`

Wenn eine Position oder eine Kostenstelle nicht in *einen* Funktionsbereich
gehört, wird sie gewichtet aufgeteilt. Beide Varianten teilen dieselbe
Arithmetik ([`ukv_splits.py`](../pipeline/ukv_splits.py)): `Σ shares` muss 1,0
ergeben, und der größte Anteil absorbiert den Rundungsrest — nur so bleibt
`Σ Buckets == Σ GuV` centgenau.

```json
"position_splits": [
  { "position": "raumkosten", "shares": { "pexCOGS": 0.416, "pexPRD": 0.393,
                                          "pexGAD": 0.153, "pexSAL": 0.038 },
    "fixed_eur": { "pexGAD": 475.0 } }
],
"cost_center_splits": [
  { "cost_center": "PRD", "shares": { "pexCOGS": 0.257, "pexPRD": 0.743 },
    "note": "Anteil produktbezogener Fertigung lt. Personal-Split" }
]
```

- `fixed_eur` (nur `position_splits`): feste Beträge, die vor der Quotierung
  abgezogen und danach dem jeweiligen Bucket wieder zugeschlagen werden
  (z. B. Parkplatzmiete).
- **Eine Position bzw. Kostenstelle steht entweder im `*_mapping` oder im
  `*_splits` — nie in beidem.** Der Validator bricht sonst ab; die Zuordnung
  würde doppelt zählen.
- `cost_center_splits` ist nötig, weil die Kostenstelle (= Personio-Abteilung)
  nicht deckungsgleich ist mit der Funktion nach § 255 Abs. 2 HGB: ein
  Entwickler kann anteilig in der Fertigung arbeiten. Das Dashboard weist den
  Anteil in der Zeilenbeschriftung aus.

### `inventory_offset` (echte UKV)

```json
"inventory_offset": {
  "bucket": "pexCOGS",
  "positions": ["bestandsveraenderung", "aktivierteEigenleistungen"]
}
```

Mit `"hidden": true` geht der Betrag in die Bucket-Summe ein, die Detailzeile
wird aber nicht gerendert — für Tenants, die die Bestandsveränderung nur in der
GKV ausweisen wollen, deren COGS sich aber trotzdem an der verkauften Ware
bemessen soll.

Zieht die genannten Ertragspositionen als **Aktivierungsabzug** in den Bucket:
`HK der abgesetzten Leistungen = HK der Periode − aktivierte HK`. Sie stehen
dann nicht mehr oben bei den Erträgen, sondern als `./.`-Zeilen im
Kostenblock. Nur wirksam mit `features.ukv_hk_model`.

Die Zwischensummen ändern sich dadurch **nicht** (die Position wechselt nur die
Seite mitsamt Vorzeichen) — was sich ändert, ist die Bedeutung: die Gross
Margin misst danach `Umsatz − HK der abgesetzten Leistungen` statt
`Umsatz − Periodenkosten`. Eine Position, die zusätzlich im `position_mapping`
oder in `position_splits` steht, wird abgewiesen (Doppelzählung).

### `standard_costing` (Normalzuschläge)

Statt Ist-Kosten einer Kostenstelle in die Herstellungskosten zu legen, werden
feste Zuschlagssätze auf die Materialeinzelkosten verrechnet. Der Ist-Pool
wandert in den `variance_bucket` und wird um die verrechneten Gemeinkosten
entlastet — die Differenz ist die Über-/Unterdeckung.

```json
"standard_costing": {
  "bucket": "pexCOGSP",
  "variance_bucket": "pexOPSVAR",
  "base_position": "materialaufwand",
  "base_share": 0.9,
  "relief_label": "./. verrechnete Herstellungsgemeinkosten",
  "surcharges": [
    { "id": "mgk", "label": "Materialgemeinkosten (14,1 %)", "rate": 0.141 },
    { "id": "fek", "label": "Fertigungseinzelkosten (106,9 %)", "rate": 1.0694 },
    { "id": "fgk", "label": "Fertigungsgemeinkosten (91,6 %)", "rate": 0.9163 }
  ]
}
```

- Row-Keys: `sc_<id>` je Satz, `sc_base` (Bemessungsgrundlage), `sc_relief` (Σ).
- **Ergebnisneutral**: die Verrechnung steht mit +1 im `bucket` und mit −1 im
  `variance_bucket`. Beide müssen verschieden sein.
- Sätze jährlich aus dem Jahresabschluss kalibrieren. Zu hoch → Überdeckung
  (Ertrag im Abweichungs-Block), zu niedrig → Unterdeckung.
- Sinnvoll nur zusammen mit `inventory_offset`: ohne Bestandskorrektur bemisst
  sich COGS am Material**verbrauch** statt an der **verkauften** Ware — und die
  Marge schwankt dann stärker als bei Ist-Kosten.

---

## `ilv_rules` (nur wenn `features.ilv`)

```json
[
  {
    "id": "personnel_umlage",
    "type": "personnel_proportional",
    "holder": "HOL",
    "cost_centers": ["OBJ", "ACC", "HLP"],
    "receivers": "ALL",
    "basis_driver": "sve"
  },
  {
    "id": "software_license",
    "type": "flat_fee_per_unit",
    "holder": "HOL",
    "receivers": ["OPA", "OPB", "OPC"],
    "basis_driver": "sve",
    "eur_per_unit": 4.90
  }
]
```

Regel-Typen (initial; erweiterbar):

| type | Felder | Logik |
|---|---|---|
| `personnel_proportional` | `holder`, `cost_centers`, `receivers`, `basis_driver` | Ist-Personalkosten des Holders je Kostenstelle werden proportional zum Driver-Anteil auf receivers umgelegt. |
| `flat_fee_per_unit` | `holder`, `receivers`, `basis_driver`, `eur_per_unit` | Pauschal-Fee pro Driver-Einheit pro Monat. |

`receivers: "ALL"` = alle Entities inkl. Holder. Explizite Liste = nur diese. `basis_driver` referenziert `drivers.<id>` aus [drivers.json](drivers-schema.md).

---

## `consolidation` (nur wenn `features.consolidation`)

```json
{
  "root_entity": "HOL",
  "eliminate_intercompany": true
}
```

- `root_entity`: Ziel-Entity für konsolidierte Sicht.
- `eliminate_intercompany`: bei `true` werden ILV-Buchungen automatisch in der Konsolidierungssicht eliminiert (da sie sich gegenseitig aufheben).

v1 bewusst einfach. Manuelle Eliminierungen (spezielle Accounts) kommen ggf. in v2.

---

## `opening_balances` (optional)

```json
{
  "opening_balances": {
    "IND": {
      "2024": { "kasse": 149793.87, "fordLL": 3596.38, "anlage": 280000 },
      "2025": { "kasse": 420500.00, "fordLL":  8210.50, "anlage": 340000 }
    }
  }
}
```

Überschreibt die Pipeline-berechnete Eröffnungsbilanz für eine bestimmte Entity und ein bestimmtes Jahr.

Keys: Entity-ID → Jahr (`"YYYY"`) → Position-ID (aus `balance_sheet_positions[*].id`) → EUR.

**Logik beim Pipeline-Start**:
1. Falls `opening_balances.<entity>.<year>` existiert: nutzen
2. Sonst: aus DATEV-EB-Werten des Januar-SuSa ableiten (heutiges Verhalten)
3. Wenn beides fehlt (z.B. Mid-Year-Onboarding ohne Januar-SuSa): **Error** mit klarer Meldung, welche Entity/Jahr betroffen ist

Nur Positionen angeben, die überschrieben werden sollen — fehlende Positionen fallen auf DATEV-EB zurück (Teil-Override möglich).

Typische Anwendungsfälle:
- Erstes Reporting-Jahr mit Abweichung zwischen DATEV-EB und Steuerbilanz-Opening
- Mid-Year-Onboarding (keine Januar-SuSa vorhanden)
- Opening wurde im Admin-UI aus DATEV-EB vorbelegt und manuell korrigiert

---

## `legacy_overrides` (optional, selten)

Einige Mandanten haben einen Kontenrahmenwechsel (z.B. SKR04 → SKR03) zu einem bestimmten Zeitpunkt durchgeführt. Für diese Fälle können pro Entity + Enddatum abweichende `guv_positions` oder `balance_sheet_positions` definiert werden.

```json
{
  "legacy_overrides": [
    {
      "entity_id": "OPB",
      "valid_until": "2025-12-31",
      "scope": "both",
      "guv_positions": [ ... ],
      "balance_sheet_positions": [ ... ]
    }
  ]
}
```

| Feld | Typ | Beschreibung |
|---|---|---|
| `entity_id` | string | Muss in `entities` existieren. |
| `valid_until` | ISO-Datum | Bis inklusive dieses Datums Override aktiv, danach Standard. |
| `scope` | `"guv"`/`"bs"`/`"both"` | Welche Abschnitte überschrieben werden. |
| `guv_positions` | array | Nur wenn `scope` ∈ {guv, both}. Format wie Top-Level `guv_positions`. |
| `balance_sheet_positions` | array | Nur wenn `scope` ∈ {bs, both}. Format wie Top-Level. |

Pipeline wendet Override an, wenn (Entity, Periode) matched.

---

## `personnel`

```json
{
  "source": "pexcom",
  "sync_url": "https://pexcom.example.org/export/<tid>"
}
```

| `source` | Bedeutung |
|---|---|
| `"pexcom"` | Live-Sync via `pipeline/staff_fetch.py` von `sync_url`. |
| `"file"` | `staff.json` wird manuell gepflegt (im Tenant-Storage). |
| `"none"` | Keine Staff-Integration; Personalkosten rein aus GuV. |

---

## Vollständige Beispiele

Siehe [examples/](../examples/):

- [demo-gmbh](../examples/demo-gmbh/tenant.json) — eine Gesellschaft, SKR03, GKV,
  zwölf synthetische SuSa-Dateien (erzeugt mit `tools/make_demo_tenant.py`)

---

## Validierung

Pipeline `pipeline/tenant_config.py::load_and_validate()` prüft beim Laden:

1. `schema_version` ist bekannt.
2. Alle `features`-Flags gesetzt.
3. Feature-Abhängigkeiten konsistent (`ilv` ⇒ `multi_entity`; `consolidation` ⇒ `multi_entity`).
4. Entity-IDs in `ilv_rules`, `consolidation`, `cost_center_mapping` existieren in `entities`.
5. Position-IDs in `ukv_buckets.position_mapping` existieren in `guv_positions`.
6. Bucket-IDs in `cost_center_mapping`/`position_mapping` existieren in `ukv_buckets.buckets`.
7. `susa/<entity_id>/` Ordner existiert für jede Entity.
8. Account-Ranges überlappen nicht zwischen `guv_positions` (first-match-wins-Warning).
9. `revenue_types` accounts sind Teilmenge der `Umsatzerlöse`-accounts.

Fehler → Pipeline bricht ab mit klarer Meldung. Warnings → Log, aber Build läuft weiter.

---

## Versionierung & Migration

- `schema_version: 1` ist v1. Breaking Changes bumpen auf 2.
- `pipeline/tenant_migrate.py` enthält Migrationen: `def migrate_1_to_2(config: dict) -> dict`.
- Beim Laden: wenn `schema_version < CURRENT_VERSION`, Migration automatisch anwenden und warnen.
- Admin-UI speichert immer in aktueller Version.
- Alte `tenant.json`-Versionen bleiben im Git (Audit).

---

## Offene Fragen

1. ~~SVE-Daten-Lokation~~ → **entschieden**: separate [drivers.json](drivers-schema.md) mit Sparse-Forward-Fill-Format. Primary-Driver pro Tenant optional. Plan-Preise erst in v2.
2. ~~Plan-/Forecast-Daten-Lokation~~ → **entschieden**: eigene [plan.json](plan-schema.md) (Admin-editierbar). Legacy-Fallback auf `*_pf.csv` bleibt wenn `features.proforma=true`. P×Q-Planung ist v2.
3. ~~Opening Balance Sheet~~ → **entschieden**: `tenant.opening_balances` als optionaler Override pro Entity/Jahr. Fallback auf DATEV-EB-Werte aus Januar-SuSa. Siehe Section oben.
4. ~~Ordering~~ → **entschieden**: reine Array-Reihenfolge (JSON preserviert Order). Admin-UI schreibt Array bei Drag-and-Drop neu. Kein `order`-Feld.
5. ~~Dashboard-Sektionen konfigurierbar~~ → **entschieden**: hartcodiert. Sektionen (GuV: revenue/cogs/opex/finance/other; BS: aktiva/passiva mit group-Sub-Sortierung liquid/receivables/inventory/fixed/equity/provisions/liabilities/other; CF: op/fin/invest) sind geschlossene Enums. Positions landen via `category`/`side`/`group` in den festen Sektionen.
6. ~~Multi-Currency~~ → **entschieden**: `tenant.currency` (ISO-4217, Default `"EUR"`) als Single-Currency-Feld. Keine FX-Konvertierung — SuSa muss bereits in Ziel-Währung vorliegen (DATEV rechnet Fremdwährungskonten bereits um). Multi-Currency-Konsolidierung explizit nicht unterstützt.
7. ~~Audit-Trail~~ → **entschieden**: Git im Storage-Container. Jeder Admin-Save wird zu `git commit -m "Admin [<user-email>]: <change>"`. Getrackt: `tenant.json`, `drivers.json`, `plan.json`, `staff.json`, Branding-Assets. Nicht getrackt: `susa/*.csv` (zu groß), generierte Files. Admin-UI bekommt History-Tab mit `git log`/`git show`-Anbindung. Remote-Backup via `git push` optional.
8. ~~UKV-Bucket-`kind`-Enum~~ → **entschieden**: fester Enum `cogs` / `gad` / `sal` / `ops` / `dev` / `other`. Label ist frei. Neue Kinds erfordern Schema-Bump + Pipeline-/Dashboard-Update (v2).
9. ~~Validierungs-Snapshot~~ → **entschieden**: reiner Pipeline-Output, **kein** Config-Feld in `tenant.json`. Lokation: `reporting-storage/<tenant>/validation/latest.json`. Wird vom Storage-Git mit-versioniert (Audit automatisch). Toleranzen & Check-Typen hartcodiert — falls später Tenant-Tuning nötig: Feld `tenant.validation_tolerance_eur` rückwirkend addierbar.
10. ~~Personalkosten-Aufteilung/Staff-Integration~~ → **entschieden**: Pexcom bleibt separate App. `tenant.cost_centers` wird Single Source of Truth (Top-Level-Feld); Pexcom liest sie aus dem Tenant-Storage. `staff.json` bleibt im heutigen Format, wird gegen `tenant.cost_centers` und `tenant.entities` validiert.
