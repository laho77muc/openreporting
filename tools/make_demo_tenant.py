#!/usr/bin/env python3
"""
make_demo_tenant.py
-------------------
Erzeugt den Beispiel-Mandanten „Demo GmbH“ unter ``examples/demo-gmbh/``:
eine ``tenant.json`` und zwölf DATEV-SuSa-Dateien (10-Spalten-Format) für 2025.

Die Zahlen sind erfunden, aber buchhalterisch stimmig: Der Generator bucht
doppelte Buchungssätze (Umsatz auf Forderungen mit Umsatzsteuer, Einkauf auf
Verbindlichkeiten mit Vorsteuer, Zahlungen im Folgemonat, Löhne, Miete,
Abschreibung, Tilgung, eine Investition im Juni, monatliche USt-Zahllast).
Dadurch gehen Bilanz und Cashflow im Dashboard auf den Cent auf, und die
Demo taugt als Test für die ganze Kette.

Deterministisch: gleicher Code ⇒ byte-gleiche Dateien.

    python tools/make_demo_tenant.py            # schreibt examples/demo-gmbh/
    python tools/make_demo_tenant.py --check    # Exit 1, wenn die Dateien veraltet sind
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "examples" / "demo-gmbh"
YEAR = 2025
COMPANY = "Demo GmbH"
BERATER, MANDANT = "10000", "1"

MONTHS = [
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

ACCOUNTS = {
    "420": "Technische Anlagen und Maschinen",
    "700": "Verbindlichkeiten gegenüber Kreditinstituten",
    "800": "Gezeichnetes Kapital",
    "1200": "Bank",
    "1400": "Forderungen aus Lieferungen und Leistungen",
    "1576": "Abziehbare Vorsteuer 19 %",
    "1600": "Verbindlichkeiten aus Lieferungen und Leistungen",
    "1776": "Umsatzsteuer 19 %",
    "2110": "Zinsaufwendungen für kurzfristige Verbindlichkeiten",
    "3400": "Wareneingang 19 % Vorsteuer",
    "4120": "Gehälter",
    "4130": "Gesetzliche soziale Aufwendungen",
    "4210": "Miete",
    "4600": "Werbekosten",
    "4670": "Reisekosten Unternehmer",
    "4830": "Abschreibungen auf Sachanlagen",
    "4950": "Rechts- und Beratungskosten",
    "4955": "Buchführungskosten",
    "4964": "Aufwendungen für Software und Lizenzen",
    "8400": "Erlöse 19 % USt",
}

OPENING = {"1200": 250_000.00, "420": 60_000.00, "800": -200_000.00, "700": -110_000.00}

VAT = 0.19


def _r(x: float) -> float:
    return round(x + 0.0, 2)


def ledger() -> dict[int, list[tuple[str, str, float]]]:
    """Buchungen je Monat: (Soll-Konto, Haben-Konto, Betrag)."""
    out: dict[int, list[tuple[str, str, float]]] = {}
    prev_rev_gross = prev_mat_gross = prev_ust = prev_vst = 0.0
    for m in range(1, 13):
        b: list[tuple[str, str, float]] = []
        season = (0, 2, 5, 3, 1, -2, -6, -4, 2, 5, 7, 9)[m - 1] * 1000
        revenue = _r(80_000 + 4_000 * m + season)
        material = _r(revenue * 0.22)
        salaries = _r(45_000 + (3_500 if m >= 7 else 0))
        social = _r(salaries * 0.2)
        ads = _r(2_500 + 500 * (m % 3))
        ust = _r(revenue * VAT)
        vst = _r(material * VAT + ads * VAT)

        # Umsatz und Zahlungseingang aus dem Vormonat
        b += [("1400", "8400", revenue), ("1400", "1776", ust)]
        if prev_rev_gross:
            b.append(("1200", "1400", prev_rev_gross))
        # Einkauf und Bezahlung des Vormonats
        b += [("3400", "1600", material), ("1576", "1600", _r(material * VAT))]
        if prev_mat_gross:
            b.append(("1600", "1200", prev_mat_gross))
        # Laufende Kosten (bar bzw. per Bank)
        b += [
            ("4120", "1200", salaries),
            ("4130", "1200", social),
            ("4210", "1200", 6_000.00),
            ("4600", "1200", ads),
            ("1576", "1200", _r(ads * VAT)),
            ("4670", "1200", 1_200.00),
            ("4964", "1200", 1_800.00),
            ("4955", "1200", 900.00),
            ("4830", "420", 1_000.00),
            ("2110", "1200", 450.00),
            ("700", "1200", 2_000.00),
        ]
        if m % 3 == 0:
            b.append(("4950", "1200", 1_500.00))
        if m == 6:
            b += [("420", "1200", 24_000.00), ("1576", "1200", _r(24_000 * VAT))]
            vst = _r(vst + 24_000 * VAT)
        # USt-Zahllast des Vormonats
        if prev_ust:
            b += [("1776", "1200", prev_ust), ("1200", "1576", prev_vst)]

        out[m] = b
        prev_rev_gross = _r(revenue + ust)
        prev_mat_gross = _r(material * (1 + VAT))
        prev_ust, prev_vst = ust, vst
    return out


def _fmt(x: float) -> str:
    if abs(x) < 0.005:
        return ""
    s = f"{x:,.2f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def susa_files() -> dict[str, str]:
    books = ledger()
    ytd_s: dict[str, float] = defaultdict(float)
    ytd_h: dict[str, float] = defaultdict(float)
    files: dict[str, str] = {}
    for m in range(1, 13):
        per_s: dict[str, float] = defaultdict(float)
        per_h: dict[str, float] = defaultdict(float)
        for soll, haben, amount in books[m]:
            per_s[soll] += amount
            per_h[haben] += amount
        for k in set(per_s) | set(per_h):
            ytd_s[k] += per_s[k]
            ytd_h[k] += per_h[k]

        month = MONTHS[m - 1]
        span = month if m == 1 else f"Januar - {month}"
        lines = [
            f"Summen- und Saldenliste für {month} {YEAR}",
            f'"{COMPANY}";{BERATER};{MANDANT};31.01.{YEAR + 1} 09:00 Uhr',
            "",
            "Konten:;Wirtschaftsjahr:;Zeitraum:;Währung:;Nullsalden:",
            f"Sachkonten, Debitoren, Kreditoren;01.01.{YEAR};{month} {YEAR};EUR;Alle Konten",
            "",
            f"Konto;Kontobezeichnung;EB-Wert Soll;EB-Wert Haben;{month} Soll;{month} Haben;"
            f"{span} Soll;{span} Haben;Saldo per {month} Soll;Saldo per {month} Haben",
        ]
        total = 0.0
        for k in sorted(ACCOUNTS, key=int):
            eb = OPENING.get(k, 0.0)
            saldo = _r(eb + ytd_s[k] - ytd_h[k])
            total += saldo
            row = [
                f'"{k}"',
                f'"{ACCOUNTS[k]}"',
                _fmt(max(eb, 0)),
                _fmt(max(-eb, 0)),
                _fmt(per_s[k]),
                _fmt(per_h[k]),
                _fmt(ytd_s[k]),
                _fmt(ytd_h[k]),
                _fmt(max(saldo, 0)),
                _fmt(max(-saldo, 0)),
            ]
            lines.append(";".join(row))
        if abs(total) > 0.005:
            raise SystemExit(f"Buchhaltung geht nicht auf: {month} Summe Salden {total:.2f}")
        name = f"SUSA_{BERATER}_{MANDANT}_{YEAR}0101_{m}.csv"
        files[name] = "\r\n".join(lines) + "\r\n"
    return files


def tenant_json() -> dict:
    guv = [
        ("umsatzerloese", "Umsatzerlöse", "revenue", ["8000-8599"], "credit"),
        (
            "sonstBetrieblich",
            "Sonstige betriebliche Erträge",
            "other_income",
            ["8600-8999"],
            "credit",
        ),
        ("materialaufwand", "Materialaufwand", "cogs", ["3000-3899"], "debit"),
        ("personalkosten", "Personalkosten", "personnel", ["4100-4199"], "debit"),
        ("abschreibungen", "Abschreibungen", "opex", ["4820-4870"], "debit"),
        ("raumkosten", "Raumkosten", "opex", ["4200-4299"], "debit"),
        ("werbekosten", "Werbekosten", "opex", ["4600-4659"], "debit"),
        ("reisekosten", "Reisekosten", "opex", ["4660-4699"], "debit"),
        ("itLizenzen", "IT & Lizenzen", "opex", ["4964"], "debit"),
        ("beratungskosten", "Beratungskosten", "opex", ["4950-4953"], "debit"),
        ("buchfuehrungskosten", "Buchführungskosten", "opex", ["4955-4959"], "debit"),
        (
            "sonstigeAufwand",
            "Sonstige betriebliche Aufwendungen",
            "opex",
            ["4300-4599", "4700-4819", "4871-4949", "4954", "4960-4963", "4965-4999"],
            "debit",
        ),
        ("finanzergebnis", "Finanzergebnis", "financial", ["2100-2199", "7000-7999"], "debit"),
    ]
    bs = [
        ("kasse", "Bankguthaben", "aktiva", "liquid", ["1000-1299"], "debit"),
        ("fordLL", "Forderungen aus L+L", "aktiva", "receivables", ["1400-1419"], "debit"),
        ("anlage", "Anlagevermögen", "aktiva", "fixed", ["1-699"], "debit"),
        ("vorsteuer", "Vorsteuer", "aktiva", "other", ["1539-1589"], "debit"),
        ("eigenkapital", "Eigenkapital", "passiva", "equity", ["800-899"], "credit"),
        ("verbLL", "Verbindlichkeiten aus L+L", "passiva", "liabilities", ["1600-1699"], "credit"),
        ("darlehen", "Bankdarlehen", "passiva", "liabilities", ["700-799"], "credit"),
        ("ust", "Umsatzsteuer", "passiva", "other", ["1771-1799"], "credit"),
    ]
    return {
        "schema_version": 1,
        "tenant_id": "demo-gmbh",
        "company_name": COMPANY,
        "deploy": {"srv_name": "demo"},
        "locale": "de-DE",
        "currency": "EUR",
        "chart_of_accounts": "SKR03",
        "fiscal_year_start_month": 1,
        "dashboard_mode": "generic",
        "branding": {"primary_color": "#2F6FEB", "secondary_color": "#37474F"},
        "features": {
            "multi_entity": False,
            "consolidation": False,
            "ilv": False,
            "ukv": False,
            "ukv_buckets": False,
            "proforma": False,
            "plan_comparison": False,
            "forecast": False,
        },
        "entities": [{"id": "DEMO", "name": COMPANY, "role": "operating", "parent_id": None}],
        "cost_centers": [],
        "parameters": {"tax_rate": 0.3},
        "guv_positions": [
            {"id": i, "name": n, "category": c, "accounts": a, "sign": s} for i, n, c, a, s in guv
        ],
        "balance_sheet_positions": [
            {"id": i, "name": n, "side": sd, "group": g, "accounts": a, "sign": s}
            for i, n, sd, g, a, s in bs
        ],
    }


def render() -> dict[Path, str]:
    files = {OUT / "susa" / n: t for n, t in susa_files().items()}
    files[OUT / "tenant.json"] = json.dumps(tenant_json(), indent=2, ensure_ascii=False) + "\n"
    return files


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="nur prüfen, nichts schreiben")
    args = ap.parse_args()
    files = render()

    def current(p: Path) -> str | None:
        if not p.is_file():
            return None
        with open(p, encoding="utf-8", newline="") as f:  # CRLF der SuSa erhalten
            return f.read()

    stale = [p for p, t in files.items() if current(p) != t]
    if args.check:
        for p in stale:
            print(f"veraltet: {p.relative_to(ROOT)}")
        sys.exit(1 if stale else 0)
    for p, t in files.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(t, encoding="utf-8", newline="")
    print(f"✓ {len(files)} Dateien unter {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
