#!/usr/bin/env python3
"""Generate 12 pro-forma SuSa CSVs for a fiscal year from a Budget Excel.

Tenant-Specifics via env vars:

    PROFORMA_BUDGET_PATH   Pfad zur Budget-Excel (absolut oder relativ)
    PROFORMA_MANDANT       DATEV-Mandant-ID
    PROFORMA_ENTITY_ID     DATEV-Entity-ID (DATEV-Berater-Nr, numerisch)
    PROFORMA_FIRMA         Firmenname wie in der SuSa erscheint
    PROFORMA_FY_START      Fiscal-Year-Start YYYYMMDD
    PROFORMA_YEAR          int, Jahr
    PROFORMA_OUTPUT_DIR    Ausgabeverzeichnis (Default: <repo>/susa)
    PROFORMA_ENTITY        Tenant-Entity-ID (Dashboard-Slug, z.B. IND);
                           schreibt nach <OUTPUT_DIR>/<entity>/.
"""

import os
from datetime import datetime

import openpyxl


def _require_env(key: str) -> str:
    val = os.environ.get(key)
    if not val:
        raise SystemExit(f"❌ Env var {key} nicht gesetzt")
    return val


BUDGET_PATH = _require_env("PROFORMA_BUDGET_PATH")
MANDANT = _require_env("PROFORMA_MANDANT")
ENTITY_ID = _require_env("PROFORMA_ENTITY_ID")
FIRMA = _require_env("PROFORMA_FIRMA")
FY_START = _require_env("PROFORMA_FY_START")
YEAR = int(_require_env("PROFORMA_YEAR"))
ENTITY_SLUG = _require_env("PROFORMA_ENTITY")
OUTPUT_DIR = os.environ.get(
    "PROFORMA_OUTPUT_DIR",
    os.path.join(os.path.dirname(__file__), "..", "susa"),
)
OUTPUT_DIR = os.path.join(OUTPUT_DIR, ENTITY_SLUG)
os.makedirs(OUTPUT_DIR, exist_ok=True)

MONTH_NAMES = [
    "Januar",
    "Februar",
    "März",
    "April",
    "Mai",
    "Juni",
    "Juli",
    "August",
    "September",
    "Oktober",
    "November",
    "Dezember",
]

# Planung sheet: rows 5–31, columns P(16)–AA(27) = Jan–Dez
# Mapping: Budget-Zeile (row in Planung) → (Konto, Kontobezeichnung, type)
# type: "soll" = Aufwand (Soll-Buchung), "haben" = Erlös (Haben-Buchung)
PLANUNG_MAPPING = [
    (5, "4400", "Umsatzerlöse", "haben"),
    (6, "5000", "Materialaufwand / Wareneinsatz", "soll"),
    (9, "6020", "Gehälter", "soll"),
    (10, "6110", "Gesetzliche Sozialaufwendungen", "soll"),
    (12, "6220", "Abschreibungen auf Sachanlagen", "soll"),
    (14, "6837", "Aufwand Lizenzen/Konzessionen", "soll"),  # F&E → IT/Lizenzen
    (15, "6310", "Miete/Pacht (inkl. NK)", "soll"),
    (16, "6668", "Reisekosten Arbeitnehmer", "soll"),
    (17, "6740", "Ausgangsfrachten/Warenabgabe", "soll"),
    (18, "6600", "Werbekosten", "soll"),  # Marketing
    (19, "6400", "Versicherungen", "soll"),
    (20, "6825", "Rechts- und Beratungskosten", "soll"),
    (21, "6830", "Buchführungskosten", "soll"),
    (22, "5900", "Fremdleistungen", "soll"),
    (23, "6815", "Bürobedarf", "soll"),
    (24, "6335", "Instandhaltung betriebl. Räume", "soll"),
    (25, "6992", "Sonstige betriebliche Aufwendungen", "soll"),
    (30, "4830", "Sonstige betriebliche Erträge", "haben"),  # Zuschüsse
    (31, "7300", "Zinsaufwendungen", "soll"),
]


def fmt_eur(val):
    """Format a float as German number: 1234.56 → '1.234,56'"""
    if val == 0:
        return "0,00"
    negative = val < 0
    val = abs(val)
    int_part = int(val)
    dec_part = round((val - int_part) * 100)
    if dec_part >= 100:
        int_part += 1
        dec_part -= 100
    int_str = f"{int_part:,}".replace(",", ".")
    result = f"{int_str},{dec_part:02d}"
    return f"-{result}" if negative else result


def read_planung(wb):
    """Read monthly values from Planung sheet. Returns dict[month_idx] → list of (konto, bezeichnung, value, type)."""
    ws = wb["Planung"]
    months = {}
    for m in range(12):
        col = 16 + m  # P=16 → Jan, AA=27 → Dez
        accounts = []
        for row_num, konto, bezeichnung, typ in PLANUNG_MAPPING:
            val = ws.cell(row=row_num, column=col).value
            if val is None or val == 0:
                continue
            val = float(val)
            # Values in Excel are already in Euro (not T€)
            accounts.append((konto, bezeichnung, val, typ))
        months[m] = accounts
    return months


def generate_susa_csv(month_idx, accounts, timestamp):
    """Generate one DATEV-compatible pro-forma SuSa CSV."""
    m = month_idx + 1
    month_name = MONTH_NAMES[month_idx]

    # Cumulative period label
    if m == 1:
        cum_label = f"{month_name} - {month_name}"
    else:
        cum_label = f"{MONTH_NAMES[0]} - {month_name}"

    lines = []
    # Header line 1: Pro-Forma marker
    lines.append(f"Pro-Forma SuSa | Summen- und Saldenliste für {month_name} {YEAR}")
    # Header line 2: entity info
    lines.append(f'"{FIRMA}";{MANDANT};{ENTITY_ID};{timestamp}')
    lines.append("")
    # Header line 4-5: metadata
    lines.append("Konten:;Wirtschaftsjahr:;Zeitraum:;Währung:;Nullsalden:")
    lines.append(f"Sachkonten;01.01.{YEAR};{month_name} {YEAR};EUR;Alle Konten")
    lines.append("")
    # Column header
    lines.append(
        f"Konto;Kontobezeichnung;EB-Wert Soll;EB-Wert Haben;"
        f"{month_name} Soll;{month_name} Haben;"
        f"{cum_label} Soll;{cum_label} Haben;"
        f"Saldo per {month_name} Soll;Saldo per {month_name} Haben"
    )

    # Aggregate cumulative values per account across months 0..month_idx
    for konto, bezeichnung, period_val, typ in accounts:
        bezeichnung_padded = f"{bezeichnung:<40}"

        if typ == "soll":
            p_soll = fmt_eur(period_val)
            p_haben = '""'
            cum_soll = fmt_eur(period_val)
            cum_haben = '""'
            saldo_soll = fmt_eur(period_val)
            saldo_haben = '""'
        else:  # haben
            p_soll = '""'
            p_haben = fmt_eur(period_val)
            cum_soll = '""'
            cum_haben = fmt_eur(period_val)
            saldo_soll = '""'
            saldo_haben = fmt_eur(period_val)

        lines.append(
            f'"{konto}";"{bezeichnung_padded}";"";"";'
            f"{p_soll};{p_haben};"
            f"{cum_soll};{cum_haben};"
            f"{saldo_soll};{saldo_haben}"
        )

    return "\n".join(lines) + "\n"


def main():
    wb = openpyxl.load_workbook(BUDGET_PATH, data_only=True)
    months_data = read_planung(wb)
    timestamp = datetime.now().strftime("%d.%m.%Y %H:%M Uhr")

    # For cumulative SuSa: accumulate values across months
    cumulative = {}  # konto → {bezeichnung, cum_val, typ}

    for m_idx in range(12):
        period_accounts = months_data[m_idx]

        # Update cumulative
        for konto, bezeichnung, val, typ in period_accounts:
            if konto not in cumulative:
                cumulative[konto] = {"bezeichnung": bezeichnung, "cum_val": 0.0, "typ": typ}
            cumulative[konto]["cum_val"] += val

        # Build account list for this month with both period and cumulative values
        accounts_for_csv = []
        for konto, bezeichnung, val, typ in period_accounts:
            accounts_for_csv.append((konto, bezeichnung, val, typ))

        # Also include accounts that had values in previous months but not this month
        period_konten = {k for k, _, _, _ in period_accounts}
        for konto, info in cumulative.items():
            if konto not in period_konten and info["cum_val"] != 0:
                accounts_for_csv.append((konto, info["bezeichnung"], 0.0, info["typ"]))

        # Sort by Konto number
        accounts_for_csv.sort(key=lambda x: int(x[0]))

        # Now generate CSV with proper cumulative values
        csv_content = generate_susa_csv_with_cumulative(
            m_idx, accounts_for_csv, cumulative, timestamp
        )

        filename = f"SUSA_{MANDANT}_{ENTITY_ID}_{FY_START}_{m_idx + 1}_pf.csv"
        filepath = os.path.join(OUTPUT_DIR, filename)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(csv_content)
        print(f"  {filename}")

    print(f"\n12 Pro-Forma SuSas generated in {os.path.abspath(OUTPUT_DIR)}")


def generate_susa_csv_with_cumulative(month_idx, accounts, cumulative, timestamp):
    """Generate CSV with both period values and cumulative values."""
    m = month_idx + 1
    month_name = MONTH_NAMES[month_idx]

    if m == 1:
        cum_label = f"{month_name} - {month_name}"
    else:
        cum_label = f"{MONTH_NAMES[0]} - {month_name}"

    lines = []
    lines.append(f"Pro-Forma SuSa | Summen- und Saldenliste für {month_name} {YEAR}")
    lines.append(f'"{FIRMA}";{MANDANT};{ENTITY_ID};{timestamp}')
    lines.append("")
    lines.append("Konten:;Wirtschaftsjahr:;Zeitraum:;Währung:;Nullsalden:")
    lines.append(f"Sachkonten;01.01.{YEAR};{month_name} {YEAR};EUR;Alle Konten")
    lines.append("")
    lines.append(
        f"Konto;Kontobezeichnung;EB-Wert Soll;EB-Wert Haben;"
        f"{month_name} Soll;{month_name} Haben;"
        f"{cum_label} Soll;{cum_label} Haben;"
        f"Saldo per {month_name} Soll;Saldo per {month_name} Haben"
    )

    for konto, bezeichnung, period_val, typ in accounts:
        bezeichnung_padded = f"{bezeichnung:<40}"
        cum_val = cumulative[konto]["cum_val"]

        if typ == "soll":
            p_soll = fmt_eur(period_val) if period_val != 0 else '""'
            p_haben = '""'
            c_soll = fmt_eur(cum_val) if cum_val != 0 else '""'
            c_haben = '""'
            s_soll = fmt_eur(cum_val) if cum_val != 0 else '""'
            s_haben = '""'
        else:
            p_soll = '""'
            p_haben = fmt_eur(period_val) if period_val != 0 else '""'
            c_soll = '""'
            c_haben = fmt_eur(cum_val) if cum_val != 0 else '""'
            s_soll = '""'
            s_haben = fmt_eur(cum_val) if cum_val != 0 else '""'

        lines.append(
            f'"{konto}";"{bezeichnung_padded}";"";"";'
            f"{p_soll};{p_haben};"
            f"{c_soll};{c_haben};"
            f"{s_soll};{s_haben}"
        )

    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    main()
