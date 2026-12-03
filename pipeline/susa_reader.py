"""
susa_reader.py
--------------
Liest Summen- und Saldenlisten (SuSa) im DATEV-CSV-Format ein.

Dateinamenskonvention:
  SUSA_{mandant}_{entity_id}_{geschaeftsjahr_start}_{monat}.csv
  Beispiel: SUSA_10000_2_20250101_3.csv  → März 2025, OPA

Relevante Spalten (0-indexed):
  0  Konto
  1  Kontobezeichnung
  2  EB-Wert Soll   (Eröffnungssaldo)
  3  EB-Wert Haben
  4  [Monat] Soll   → monatliche Bewegungen Soll  (für P&L)
  5  [Monat] Haben  → monatliche Bewegungen Haben (für P&L)
  6  [Monat] - [Monat] Soll   → kumuliert (YTD)
  7  [Monat] - [Monat] Haben  → kumuliert (YTD)
  8  Saldo per [Monat] Soll
  9  Saldo per [Monat] Haben
"""

import re
from pathlib import Path
from typing import Optional

GERMAN_MONTHS = {
    "januar": 1,
    "februar": 2,
    "märz": 3,
    "april": 4,
    "mai": 5,
    "juni": 6,
    "juli": 7,
    "august": 8,
    "september": 9,
    "oktober": 10,
    "november": 11,
    "dezember": 12,
}


def _parse_number(s: str) -> float:
    """Wandelt deutsche Zahlen ('1.234,56' oder '\"1.234,56\"') in float um."""
    if not s or s.strip() == "":
        return 0.0
    s = s.strip().strip('"').strip().replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return 0.0


def _month_from_filename(path: Path) -> Optional[int]:
    """Extrahiert Monatsnummer aus Dateiname (_1 bis _12)."""
    m = re.search(r"_(\d{1,2})\.csv$", path.name, re.IGNORECASE)
    if m:
        month = int(m.group(1))
        if 1 <= month <= 12:
            return month
    return None


def _year_from_filename(path: Path) -> Optional[int]:
    """Extrahiert Jahr aus Dateiname (z.B. 20250101 → 2025)."""
    m = re.search(r"_(\d{4})\d{4}_", path.name)
    if m:
        return int(m.group(1))
    return None


def _detect_period_from_header(zeitraum_line: str):
    """
    Liest Periode aus der Zeitraum-Zeile der CSV.
    Beispiel: 'Sachkonten, Debitoren, Kreditoren;01.01.2025;Oktober 2025;EUR;Alle Konten'
    → year=2025, month=10
    """
    parts = zeitraum_line.split(";")
    for part in parts:
        part = part.strip().strip('"')
        low = part.lower()
        for name, num in GERMAN_MONTHS.items():
            if name in low:
                # Jahr extrahieren
                year_m = re.search(r"\b(20\d{2})\b", part)
                year = int(year_m.group(1)) if year_m else None
                return year, num
    return None, None


def _detect_format(lines: list[str]) -> str:
    """
    Erkennt das DATEV-SuSa-Export-Format.

    • ``"datev10"`` — Standard 10-Spalten-Layout:
      EB-Soll, EB-Haben, Monat-Soll, Monat-Haben, YTD-Soll, YTD-Haben,
      Saldo-Soll, Saldo-Haben. 6 Kopfzeilen, Daten ab Zeile 7.

    • ``"datev8"`` — kompaktes 8-Spalten-Layout: Anfangsbestand
      (signiert), Monatsumsatz Soll/Haben, Jahresumsatz Soll/Haben, Saldo
      (signiert), USt. 2 Kopfzeilen, Daten ab Zeile 3.
    """
    if lines and "Anfangsbestand" in lines[0] and "Monatsumsatz" in lines[0]:
        return "datev8"
    return "datev10"


def read_susa_file(path: Path) -> dict:
    """
    Liest eine einzelne SuSa-CSV-Datei.

    Rückgabe:
        {
            "year": int,
            "month": int,
            "source": str,
            "accounts": {
                "4400": {"name": "Erlöse 19% USt", "period_soll": 0.0, "period_haben": 28232.77},
                ...
            }
        }
    """
    year = _year_from_filename(path)
    month = _month_from_filename(path)
    accounts = {}

    try:
        with open(path, encoding="utf-8-sig") as f:
            lines = f.readlines()
    except UnicodeDecodeError:
        # Der kompakte DATEV-Export kommt oft in cp1252/latin1
        with open(path, encoding="cp1252") as f:
            lines = f.readlines()

    fmt = _detect_format(lines)

    if fmt == "datev10":
        # Periode aus Zeitraum-Zeile bestätigen/ergänzen (Zeile 4, 0-indexed)
        if len(lines) > 4:
            csv_year, csv_month = _detect_period_from_header(lines[4])
            if csv_year:
                year = csv_year
            if csv_month:
                month = csv_month  # CSV-Header hat Vorrang über Dateiname
        data_start = 6
    else:
        # datev8: Dateiname ist einzige Periodenquelle; Daten direkt nach 2 Header-Zeilen
        data_start = 2

    # Datenzeilen parsen
    for line in lines[data_start:]:
        line = line.strip()
        if not line:
            continue

        parts = line.split(";")
        if len(parts) < 6:
            continue

        konto_raw = parts[0].strip().strip('"')
        # Konto-Key: Hauptkonto + ggf. Sub-Konto-Suffix.
        # Format "1200 00" → Key "1200 00" (mit Sub erhalten).
        # Hintergrund: Manche Kontenpläne nutzen Sub-Konten zur
        # Untergliederung gleicher Hauptnummer (z. B. 4400 00 Hausverwaltung,
        # 4400 01 Software, 4400 02 Sonderleistung). Vorher wurde der Sub
        # gestrippt → alle Subs landeten im selben Eimer und waren nicht mehr
        # unterscheidbar. Range-Mappings (z. B. "4000-4799") und Einzelkonto-
        # Matches ohne Sub greifen weiterhin (siehe position_mapper).
        parts_konto = konto_raw.split()
        if not parts_konto:
            continue
        konto_main = parts_konto[0]
        if not re.match(r"^\d+$", konto_main):
            continue  # Keine Kontonummer → Überschrift oder Summe

        konto_sub = (
            parts_konto[1] if len(parts_konto) > 1 and re.match(r"^\d+$", parts_konto[1]) else None
        )
        konto = f"{konto_main} {konto_sub}" if konto_sub else konto_main
        name = parts[1].strip().strip('"').strip() if len(parts) > 1 else ""

        if fmt == "datev10":
            # Spalten 2+3: EB-Wert Soll/Haben (Eröffnungsbilanz = 31.12. Vorjahr)
            eb_soll = _parse_number(parts[2]) if len(parts) > 2 else 0.0
            eb_haben = _parse_number(parts[3]) if len(parts) > 3 else 0.0
            period_soll = _parse_number(parts[4]) if len(parts) > 4 else 0.0
            period_haben = _parse_number(parts[5]) if len(parts) > 5 else 0.0
            # Spalten 8+9: Saldo per Monat (Endbestand – für Bilanzpositionen)
            saldo_soll = _parse_number(parts[8]) if len(parts) > 8 else 0.0
            saldo_haben = _parse_number(parts[9]) if len(parts) > 9 else 0.0
        else:
            # datev8: signed Anfangsbestand + Saldo, Haben-Spalten negativ.
            eb_raw = _parse_number(parts[2]) if len(parts) > 2 else 0.0
            eb_soll = eb_raw if eb_raw > 0 else 0.0
            eb_haben = -eb_raw if eb_raw < 0 else 0.0
            period_soll = _parse_number(parts[3]) if len(parts) > 3 else 0.0
            period_haben = -_parse_number(parts[4]) if len(parts) > 4 else 0.0
            saldo_raw = _parse_number(parts[7]) if len(parts) > 7 else 0.0
            saldo_soll = saldo_raw if saldo_raw > 0 else 0.0
            saldo_haben = -saldo_raw if saldo_raw < 0 else 0.0

        if konto in accounts:
            # Gleiche Kontonummer in mehreren Teildateien → addieren
            accounts[konto]["eb_soll"] += eb_soll
            accounts[konto]["eb_haben"] += eb_haben
            accounts[konto]["period_soll"] += period_soll
            accounts[konto]["period_haben"] += period_haben
            # Saldo-Spalten: bei mehreren Teildateien ebenfalls addieren
            accounts[konto]["saldo_soll"] += saldo_soll
            accounts[konto]["saldo_haben"] += saldo_haben
        else:
            accounts[konto] = {
                "name": name,
                "eb_soll": round(eb_soll, 2),
                "eb_haben": round(eb_haben, 2),
                "period_soll": round(period_soll, 2),
                "period_haben": round(period_haben, 2),
                "saldo_soll": round(saldo_soll, 2),
                "saldo_haben": round(saldo_haben, 2),
            }

    return {
        "year": year,
        "month": month,
        "source": path.name,
        "accounts": accounts,
    }


def _is_proforma(path: Path) -> bool:
    """Erkennt Pro-Forma-Dateien am _pf-Suffix im Dateinamen."""
    return path.stem.endswith("_pf")


def _month_from_filename_pf(path: Path) -> Optional[int]:
    """Extrahiert Monatsnummer aus Pro-Forma-Dateiname (_1_pf.csv bis _12_pf.csv)."""
    m = re.search(r"_(\d{1,2})_pf\.csv$", path.name, re.IGNORECASE)
    if m:
        month = int(m.group(1))
        if 1 <= month <= 12:
            return month
    return None


def _merge_accounts(target: dict, source: dict):
    """Führt Konten aus source in target zusammen (addiert bei Duplikaten)."""
    for konto, data in source.items():
        if konto in target:
            target[konto]["eb_soll"] += data.get("eb_soll", 0.0)
            target[konto]["eb_haben"] += data.get("eb_haben", 0.0)
            target[konto]["period_soll"] += data["period_soll"]
            target[konto]["period_haben"] += data["period_haben"]
            target[konto]["saldo_soll"] += data.get("saldo_soll", 0.0)
            target[konto]["saldo_haben"] += data.get("saldo_haben", 0.0)
        else:
            target[konto] = dict(data)


def read_susa_folder(folder: Path, entity: str) -> dict[str, dict]:
    """
    Liest alle SuSa-CSV-Dateien in einem Ordner.
    Gruppiert nach Periode (YYYY-MM).

    IST-Dateien haben Vorrang vor Pro-Forma (_pf):
    - Nur _pf vorhanden → wird als Hauptdatenquelle genutzt
    - IST + _pf vorhanden → IST = accounts, PF = plan_accounts, has_plan_delta=True
    - Nur IST vorhanden → Normalbetrieb

    Rückgabe:
        {
            "2025-01": {
                "entity": "OPA",
                "year": 2025,
                "month": 1,
                "source_files": ["SUSA_..._1.csv"],
                "accounts": { "4400": {...}, ... },
                "has_plan_delta": True,          # nur wenn IST+PF
                "plan_accounts": { "4400": ... },# nur wenn IST+PF
                "plan_source_files": ["..._pf.csv"],
            },
            ...
        }
    """
    csv_files = sorted(folder.glob("*.csv"))
    if not csv_files:
        raise FileNotFoundError(f"Keine CSV-Dateien in {folder}")

    ist_files = [f for f in csv_files if not _is_proforma(f)]
    pf_files = [f for f in csv_files if _is_proforma(f)]

    periods: dict[str, dict] = {}

    # ── IST-Dateien laden ──
    for fpath in ist_files:
        result = read_susa_file(fpath)
        year, month = result["year"], result["month"]
        if not year or not month:
            print(f"  ⚠ Periode nicht erkannt: {fpath.name} – wird übersprungen")
            continue

        period_key = f"{year}-{month:02d}"
        if period_key not in periods:
            periods[period_key] = {
                "entity": entity,
                "year": year,
                "month": month,
                "source_files": [],
                "accounts": {},
                "is_forecast": False,
            }

        periods[period_key]["source_files"].append(result["source"])
        _merge_accounts(periods[period_key]["accounts"], result["accounts"])

    # ── Pro-Forma-Dateien laden ──
    for fpath in pf_files:
        result = read_susa_file(fpath)
        year, month = result["year"], result["month"]
        if not year or not month:
            # Fallback: Monat aus PF-Dateiname
            month = _month_from_filename_pf(fpath)
            year = _year_from_filename(fpath)
        if not year or not month:
            print(f"  ⚠ Periode nicht erkannt: {fpath.name} – wird übersprungen")
            continue

        period_key = f"{year}-{month:02d}"

        if period_key in periods:
            # IST existiert bereits → PF als plan_accounts speichern
            periods[period_key]["has_plan_delta"] = True
            if "plan_accounts" not in periods[period_key]:
                periods[period_key]["plan_accounts"] = {}
                periods[period_key]["plan_source_files"] = []
            periods[period_key]["plan_source_files"].append(result["source"])
            _merge_accounts(periods[period_key]["plan_accounts"], result["accounts"])
        else:
            # Kein IST → PF als Hauptdatenquelle (= Forecast-Monat)
            periods[period_key] = {
                "entity": entity,
                "year": year,
                "month": month,
                "source_files": [result["source"]],
                "accounts": result["accounts"],
                "is_forecast": True,
            }

    return periods
