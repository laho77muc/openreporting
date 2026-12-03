# plan.json — Schema v1

Budget-/Plan-Werte auf Positions-Ebene. Admin-editierbar.

Lebt in `reporting-storage/<tenant>/plan.json`, optional.

---

## Struktur

```json
{
  "schema_version": 1,
  "plan": {
    "IND": {
      "2026-01": {
        "umsatzerloese":       450000,
        "sonstBetrieblich":     12000,
        "fremdleistungen":       8000,
        "personalkosten":      180000,
        "raumkosten":           12000
      },
      "2026-02": { "...": "..." }
    }
  }
}
```

| Ebene | Key | Value |
|---|---|---|
| 1 | Entity-ID (aus `tenant.entities[*].id`) | Object |
| 2 | Monat (`YYYY-MM`) | Object |
| 3 | Position-ID (aus `tenant.guv_positions[*].id`) | EUR (float/int, Vorzeichen wie im Ist-Report) |

Keys die in `guv_positions` nicht existieren → Pipeline-Warning, ignoriert.
Months/Entities die nicht existieren → Warning.
Positionen nicht enthalten → implizit 0.

---

## Bilanzplanung

Analog `plan_bs`:

```json
{
  "plan_bs": {
    "IND": {
      "2026-01": { "kasse": 850000, "anlage": 1200000, "eigenkapital": 2000000 }
    }
  }
}
```

Optional. Wenn absent: Plan-Bilanz wird nicht dargestellt. Plan-BS ist typischerweise nicht monatlich, nur Jahres-End-Snapshots — leere Monate sind ok.

---

## Sparse?

Nein — Plan ist pro-Monat explizit. Forward-Fill würde bei Budget verwirren (ein Januar-Wert gilt nicht automatisch für Februar).

Ungesetzte Positionen in einem gesetzten Monat: implizit 0 (nicht "unbekannt"). Das ist der übliche Plan-Fall: was nicht budgetiert ist, ist mit 0 geplant.

---

## Pro-Forma-SuSas aus einer Monatsplanung

`pipeline/generate_proforma_from_plan.py` erzeugt die zwölf `*_pf.csv` aus einer
Planungs-CSV (Zeile × Jan–Dez + Abschluss, EUR) und einer Zuordnung Zeile → Konto(en)
je Mandant (JSON, Kontenrahmen frei). Format und Aufruf im Docstring. Monate ohne
Ist-SuSa liest die Pipeline als Forecast, Monate mit Ist als Plan-Vergleich.

## Import aus Proforma-SuSas (Legacy)

Mandanten mit bestehendem Excel-Budget-Workflow:

1. `pipeline/generate_plan_from_proforma.py <tenant>` (Refactor von `generate_proforma_susas.py`):
   - Liest Excel-Budget-Sheet
   - Schreibt `plan.json` (statt 12 CSV-Dateien)
   - `*_pf.csv` werden nicht mehr benötigt
2. Legacy-Fallback: wenn `plan.json` fehlt **und** `features.proforma=true`, liest Pipeline `susa/<entity>/*_pf.csv` und konvertiert on-the-fly zu Plan-Werten. Deprecated, aber nicht-breaking für bestehende Mandanten.

---

## Validierung

1. Alle Entity-IDs in `plan` existieren in `tenant.entities`.
2. Alle Position-IDs in `plan.<entity>.<month>` existieren in `tenant.guv_positions`.
3. Months sind valide `YYYY-MM`.
4. `plan_bs` analog gegen `balance_sheet_positions`.

Keine Summen-Constraints (Admin-UI kann warnen, wenn Aufwand > Erlös — aber das ist legitim).

---

## v2-Ausbau

- `plan.<entity>.<month>.<position>` kann statt Skalar auch Formel sein: `{ "formula": "drivers.seats.plan × 120" }` → automatisch berechnet aus Drivers
- Revenue-Type-Ebene: `plan_revenue.<entity>.<month>.<revenue_type_id>` für P×Q-Breakdown
- Szenarien: `plan` wird zu `plan.base`, dazu `plan.optimistic`, `plan.pessimistic`
