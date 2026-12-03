# drivers.json — Schema v1

Zeitreihen der Business-Driver (Mengengerüste Q) pro Entity. Lebt neben `tenant.json` im Tenant-Storage.

Zweck:
- **v1**: ein Primary-Driver pro Entity (Ist-Werte) für ILV-Schlüssel und Unit-Economics-KPIs im Dashboard
- **v2**: pro Umsatzart eigener Driver, Plan-Preise → volle P×Q-Budgetierung

---

## Dateilayout

```
reporting-storage/<tenant>/
  tenant.json
  drivers.json        # diese Datei, optional
  ...
```

Fehlt die Datei: Features die Driver voraussetzen (ILV mit SVE-Schlüssel, Unit Economics) sind deaktiviert. Pipeline bricht nicht ab.

---

## Top-Level-Felder

| Feld | Typ | Pflicht | Beschreibung |
|---|---|---|---|
| `schema_version` | int | ✓ | Aktuell `1`. |
| `primary_driver` | string/null | – | ID aus `drivers`. Wird als Default-Q referenziert (z.B. für Dashboard-KPIs). |
| `drivers` | object | ✓ | Map: driver_id → Driver-Definition. |

---

## Driver-Definition

```json
{
  "sve": {
    "label": "Standardverwaltungseinheiten",
    "unit": "Einheiten",
    "source": { "system": "manual", "ref": null, "last_sync": null },
    "actual": {
      "HOL": { "2025-01": 400, "2025-09": 520 },
      "OPA": { "2025-01": 300 },
      "OPB": { "2025-01": 150, "2026-07": 0 },
      "OPC": { "2025-01": 0, "2026-07": 250 }
    },
    "plan": {
      "HOL": { "2026-01": 520 },
      "OPA": { "2026-01": 340 }
    }
  }
}
```

| Feld | Typ | Pflicht | Beschreibung |
|---|---|---|---|
| `label` | string | ✓ | Anzeigename im Dashboard/Admin. |
| `unit` | string | ✓ | Einheit (Einheiten, Seats, Sensors, Stunden). Kosmetisch für Dashboard-Label. |
| `source` | object | – | Metadaten zur Quelle; siehe unten. |
| `actual` | object | ✓ | Ist-Werte, sparse (siehe unten). |
| `plan` | object | – | Plan-Werte, gleiches Format. Optional. |

### `source`

```json
{ "system": "erp", "ref": "https://erp.example.com/api/units", "last_sync": "2026-04-15T08:00:00Z" }
```

| `system` | Bedeutung |
|---|---|
| `"manual"` | Wird via Admin-UI gepflegt. |
| `"erp"` / `"crm"` / `"api"` | Sync-Mechanismus (v2 — Pipeline kennt die Systeme nicht in v1). |
| `"file"` | Upload einer CSV im Admin. |

v1 liest `source` informativ; automatischer Sync ist v2.

### Sparse-Format mit Forward-Fill

`actual`/`plan` speichern **nur Change-Punkte**, nicht jeden Monat.

- Key: `"YYYY-MM"`.
- Value: numerisch (int/float).
- Pipeline-Logik: Forward-Fill. Ein Wert gilt ab diesem Monat bis zum nächsten Change-Punkt oder bis zum aktuellen Zeitpunkt.

**Beispiel**: `HOL: { "2025-01": 400, "2025-09": 520 }` bedeutet:
- Jan–Aug 2025: je 400
- Sep 2025 und danach: 520 (bis zum nächsten Change)

Vorher muss ein Start-Wert gesetzt sein. Monate vor dem ersten Change-Punkt werden als "unbekannt" behandelt (nicht 0) → Pipeline-Warnung beim Forschen auf diese Periode.

**Vorteil**: Eine Treiber-Reihe schrumpft typischerweise von ~200 Einträgen auf ~20.

---

## Verknüpfung mit `tenant.json`

### ILV-Regeln

```json
"ilv_rules": [
  {
    "id": "personnel_umlage",
    "type": "personnel_proportional",
    "holder": "HOL",
    "cost_centers": ["OBJ", "ACC", "HLP"],
    "receivers": "ALL",
    "basis_driver": "sve"
  }
]
```

`basis_driver` referenziert `drivers.<id>`. Pipeline zieht die SVE-Werte je Monat je Entity, bildet Pool, verteilt proportional.

### Umsatzarten (v2)

```json
"revenue_types": [
  { "id": "sub", "label": "Subscription", "accounts": ["..."], "driver_id": "seats" }
]
```

`driver_id` ist optional. Wenn gesetzt: Dashboard zeigt zusätzlich Revenue / Driver (Unit Economics). In v2 Basis für P×Q-Planung.

---

## Validierung (beim Pipeline-Start)

1. Jeder Driver hat `actual` für alle Entities aus `tenant.entities`. Fehlende Entities → Warning, nicht Error (Entity existiert vielleicht erst ab Gründungsjahr).
2. Wenn `primary_driver` gesetzt: muss in `drivers` existieren.
3. Jeder `basis_driver` in ILV-Regeln existiert in `drivers`.
4. Jeder `driver_id` in `revenue_types` existiert in `drivers`.
5. Für jede Entity: mindestens ein Change-Punkt in `actual` vorhanden, sonst Warning "keine Driver-Daten für Entity X".

---

## v2-Ausbau (nicht jetzt)

- Pro Umsatzart eigener Driver + Plan-Preis-Zeitreihe
- `drivers.<id>.plan_price`: `{entity: {"YYYY-MM": eur_per_unit}}`
- Forecast-Engine: `Plan-Umsatz[type][month] = Q_plan × P_plan`
- Sync-Konnektoren für ERP/CRM (erster: wahrscheinlich CSV-Upload)
- Driver-Abhängigkeiten: "seats = fte × 1.2" als Formel
