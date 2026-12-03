"""
personnel_allocator.py
----------------------
Berechnet die Personalkostenverteilung je Entity und Kostenstelle pro Monat.

Logik:
  1. Für jeden Monat: aktive Mitarbeiter aus staff.json ermitteln
     (start_date <= Monatsende, end_date ist None ODER >= Monatsbeginn)
  2. Modell-Monatskosten je Mitarbeiter: (base_salary_k + bonus_k) * fte * 1000 / 12
  3. Kostenstellen-Gewichte: sum(monthly_cost * allocation[dept]) über alle aktiven MA
  4. Ist-Personalkosten aus dem GuV-JSON der Periode (actual_total)
  5. Actual je Kostenstelle = actual_total * (dept_weight / sum_weights)
  6. Modell-Summe = sum aller MA-Monatswerte (unabhängig von Ist-Kosten)

Verschmelzung (``merged_from``): Mitarbeiter einer in diese Entity
verschmolzenen Gesellschaft zählen ab dem Verschmelzungsstichtag hier mit
(tenant.json: ``entities[].merged_into`` + ``merged_on``). Pexcom führt die
Leute weiter unter der alten Gesellschaft, die Historie bleibt so unberührt.

Sicherheitsnetz: Hat eine Entity Personalkosten, aber keine aktiven
Mitarbeiter, wird mit dem Kostenstellen-Mix aller aktiven Mitarbeiter des
Mandanten verteilt (``note`` sagt das). Vorher fielen die Kosten aus der
UKV-Sicht heraus, und das UKV-EBITDA lag um genau diesen Betrag zu hoch.

Ausgabe: data/personnel/{ENTITY}.json
  Eine Datei je Entity, wächst mit jedem Monat.
  Struktur: { entity, "2025": { "01": { actual_total_eur, modeled_total_eur,
              "GAD": {eur, pct}, "OBJ": {eur, pct}, ... }, ... } }
"""

import json
from calendar import monthrange
from datetime import date
from pathlib import Path

# ─── Hilfsfunktionen ────────────────────────────────────────────────────────


def _month_bounds(year: int, month: int) -> tuple[date, date]:
    """Gibt ersten und letzten Tag des Monats zurück."""
    first = date(year, month, 1)
    last = date(year, month, monthrange(year, month)[1])
    return first, last


# Dedup-Set für Bad-Date-Warnings: wir iterieren 12× pro Jahr über denselben
# Mitarbeiter und wollen nicht 12 identische Logs rauswerfen. Schlüssel:
# (id_oder_name, feldname, raw_string) — so sieht man jeden Typo genau einmal
# pro Prozess-Lifetime, auch über mehrere Entities hinweg.
_WARNED_BAD_DATES: set[tuple[str, str, str]] = set()


def _parse_date_safe(employee: dict, field: str) -> date | None:
    """date.fromisoformat mit defensiver Fehlerbehandlung.

    Gibt None zurück (statt `ValueError` zu raisen), wenn der String fehlt
    oder malformed ist (z. B. '2025-11-31' — November hat 30 Tage). Loggt
    jeden Typo unique pro (id, feld, value), damit ein einzelner Datenfehler
    nicht den gesamten Tenant-Build killt.

    Motivation: vorher hat ein Typo `end_date: '2025-11-31'` in einem einzigen
    staff-Eintrag `date.fromisoformat` zum Crash gebracht → `personnel_allocator`
    warf `ValueError: day is out of range for month` → `pipeline/run.py` fing
    nichts ab → kompletter Tenant-Build schlug fehl. Jetzt: skip + warn.
    """
    v = employee.get(field)
    if not v:
        return None
    try:
        return date.fromisoformat(v)
    except (ValueError, TypeError):
        ident = employee.get("id") or employee.get("name") or "<unknown>"
        key = (str(ident), field, str(v))
        if key not in _WARNED_BAD_DATES:
            _WARNED_BAD_DATES.add(key)
            print(
                f"⚠  personnel_allocator: ungültiges {field}={v!r} bei "
                f"staff-Eintrag {ident!r} — Feld wird ignoriert (behandelt als None)."
            )
        return None


def _is_active(employee: dict, first: date, last: date) -> bool:
    """
    Ist ein staff.json-Eintrag im gegebenen Monat aktiv?
      - start_date <= letzter Monatstag
      - end_date ist None  ODER  end_date >= erster Monatstag

    Ungültige Datumsstrings (z. B. '2025-11-31') werden via `_parse_date_safe`
    geloggt und als `None` behandelt: fehlendes start_date → inaktiv, fehlendes
    end_date → unbefristet. Dh. ein Typo im end_date macht den MA fälschlich
    "dauerhaft aktiv" statt den Build zu killen — konservativ + laut.
    """
    start = _parse_date_safe(employee, "start_date")
    if start is None or start > last:
        return False

    end = _parse_date_safe(employee, "end_date")
    if end is not None and end < first:
        return False

    return True


def _monthly_cost(employee: dict) -> float:
    """Modell-Monatskosten eines Mitarbeiters (Gehalt + Bonus, jährlich ÷ 12)."""
    base = (employee.get("base_salary_k") or 0.0) * 1000
    bonus = (employee.get("bonus_k") or 0.0) * 1000
    # Pexcom führt Vollzeitgehälter; Kosten = Gehalt × FTE (wie Pexcom und
    # mcp_server/tools/personalplanung.py). Ohne FTE zählte ein Minijob mit
    # 0,125 FTE achtfach in den Kostenstellen-Gewichten.
    fte = employee.get("fte")
    fte = 1.0 if fte is None else float(fte)
    return round((base + bonus) * fte / 12, 2)


# ─── Kern-Berechnung ────────────────────────────────────────────────────────


def compute_month(
    entity: str,
    year: int,
    month: int,
    staff: list[dict],
    actual_personalkosten: float,
    departments: list[str],
    merged_from: dict[str, str] | None = None,
) -> dict:
    """
    Berechnet die Personalkostenverteilung für einen Monat.

    Rückgabe-Dict (wird direkt als Monatseintrag gespeichert):
    {
        "actual_total_eur": float,
        "modeled_total_eur": float,
        "active_headcount": int,
        "active_fte": float,
        "GAD": {"eur": float, "pct": float},
        ...
    }
    """
    first, last = _month_bounds(year, month)

    eigene = {entity} | {
        quelle for quelle, stichtag in (merged_from or {}).items() if first.isoformat() >= stichtag
    }
    active = [e for e in staff if e.get("entity") in eigene and _is_active(e, first, last)]
    note = None
    if not active and abs(actual_personalkosten) >= 0.005:
        active = [e for e in staff if _is_active(e, first, last)]
        if active:
            note = "Keine eigenen Mitarbeiter – verteilt nach Kostenstellen-Mix des Mandanten"

    if not active:
        # Keine Mitarbeiterdaten → Kosten können nicht verteilt werden
        result = {
            "actual_total_eur": round(actual_personalkosten, 2),
            "modeled_total_eur": 0.0,
            "active_headcount": 0,
            "active_fte": 0.0,
            "note": "Keine aktiven Mitarbeiter in staff.json für diesen Monat",
        }
        for dept in departments:
            result[dept] = {"eur": 0.0, "pct": 0.0}
        return result

    # Modell-Gewichte je Kostenstelle
    dept_weights: dict[str, float] = {d: 0.0 for d in departments}
    modeled_total = 0.0
    headcount = len(active)
    total_fte = sum(e.get("fte") or 1.0 for e in active)

    for emp in active:
        monthly = _monthly_cost(emp)
        modeled_total += monthly
        allocation = emp.get("allocation") or {}
        for dept, share in allocation.items():
            if dept in dept_weights:
                dept_weights[dept] += monthly * share

    sum_weights = sum(dept_weights.values())

    # Actual-Kosten auf Kostenstellen verteilen (proportional zu Modell-Gewichten)
    result = {
        "actual_total_eur": round(actual_personalkosten, 2),
        "modeled_total_eur": round(modeled_total, 2),
        "active_headcount": headcount,
        "active_fte": round(total_fte, 2),
    }
    if note:
        result["note"] = note

    for dept in departments:
        weight = dept_weights.get(dept, 0.0)
        if sum_weights > 0:
            actual_dept = actual_personalkosten * (weight / sum_weights)
            pct = weight / sum_weights * 100
        else:
            actual_dept = 0.0
            pct = 0.0
        result[dept] = {
            "eur": round(actual_dept, 2),
            "pct": round(pct, 1),
        }

    return result


# ─── Haupt-Funktion ─────────────────────────────────────────────────────────


def run_entity(
    entity: str,
    guv_dir: Path,
    staff_path: Path,
    output_dir: Path,
    merged_from: dict[str, str] | None = None,
) -> Path:
    """
    Verarbeitet alle verfügbaren GuV-JSONs einer Entity und schreibt
    data/personnel/{ENTITY}.json.

    Rückgabe: Pfad zur geschriebenen Datei.
    """
    # staff.json laden
    with open(staff_path, encoding="utf-8") as f:
        staff_data = json.load(f)

    staff = staff_data["staff"]
    departments = list(staff_data["meta"]["departments"].keys())

    # Bestehende Output-Datei laden (falls vorhanden) → neue Monate ergänzen
    output_path = output_dir / f"{entity}.json"
    if output_path.exists():
        with open(output_path, encoding="utf-8") as f:
            output = json.load(f)
    else:
        output = {"entity": entity}

    # Alle GuV-JSONs für diese Entity verarbeiten
    guv_files = sorted(guv_dir.glob("*.json"))
    processed = 0

    for guv_file in guv_files:
        # Dateiname: 2025_09.json
        stem = guv_file.stem
        try:
            year_str, month_str = stem.split("_")
            year = int(year_str)
            month = int(month_str)
        except ValueError:
            continue

        with open(guv_file, encoding="utf-8") as f:
            guv = json.load(f)

        # Ist-Personalkosten aus GuV
        actual_pk = guv["positions"].get("Personalkosten", {}).get("value_eur", 0.0)

        # Monat berechnen
        month_data = compute_month(
            entity=entity,
            year=year,
            month=month,
            staff=staff,
            actual_personalkosten=actual_pk,
            departments=departments,
            merged_from=merged_from,
        )

        # In Output-Struktur einbauen: output["2025"]["09"] = {...}
        year_key = str(year)
        month_key = f"{month:02d}"

        if year_key not in output:
            output[year_key] = {}
        output[year_key][month_key] = month_data
        processed += 1

    # Monate innerhalb jedes Jahres sortieren
    for year_key in output:
        if isinstance(output[year_key], dict) and year_key.isdigit():
            output[year_key] = dict(sorted(output[year_key].items()))

    # Schreiben
    output_dir.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    return output_path, processed
