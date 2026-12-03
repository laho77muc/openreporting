"""
at_susa_converter.py
--------------------
Konvertiert österreichische Saldenlisten (XLSX, RLG-Kontenrahmen) ins
DATEV-Saldenlisten-CSV-Format (SKR03), das die Pipeline erwartet.

Hintergrund: Die österreichische Tochter (entity ``ATX``) bekommt vom
Steuerberater monatliche Saldenlisten im Format
``Saldenliste MMYYYY.xlsx`` mit Spalten Firma / Fibu / Kontoklasse /
KontoNr / Kontobezeichnung / EB / Lfd. Soll / Lfd. Haben / Monat-Soll /
Monat-Haben / Saldo Soll / Saldo Haben.

Der Konverter macht:
1. Liest XLSX (Sheet "Excel-Export")
2. Filtert Σ-Zeilen (Kontoklasse oder KontoNr leer)
3. Mappt AT-Kontonummern → SKR03 via ``at_to_skr03_mapping.json``
4. Aggregiert AT-Konten, die auf dasselbe SKR03-Konto mappen
5. Schreibt DATEV-Saldenlisten-CSV (semicolon, deutsche Zahlen, cp1252-
   kompatible Bezeichnungen → wir nutzen utf-8, das ist die existierende
   Pipeline-Konvention für österreichische Gesellschaften)

Sonderlogik:
- Konten mit ``auto_saldo: [<soll_konto>, <haben_konto>]`` (ILV) werden
  je nach Saldo-Vorzeichen auf das Soll- oder Haben-Konto gemappt.

Aufruf (CLI):
    python -m pipeline.at_susa_converter \\
        --xlsx /path/to/Saldenliste 062025.xlsx \\
        --mapping tenants/<mandant>/at_to_skr03_mapping.json \\
        --out SUSA_000000_000000_20250601_6.csv

Programmatisch:
    from pipeline.at_susa_converter import convert
    convert(xlsx_path, mapping_path, out_path)
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

import openpyxl

# ── Output-Format ────────────────────────────────────────────────────────────

CSV_HEADER_LINE_1 = [
    "Kontonummer",
    "Kontobezeichnung",
    "Anfangsbestand",
    "Monatsumsatz",
    "Monatsumsatz",
    "Jahresumsatz",
    "Jahresumsatz",
    "Saldo",
    "USt",
]
CSV_HEADER_LINE_2 = ["", "", " ", "Soll", "Haben", "Soll", "Haben", " ", ""]


def _fmt_eur(val: float) -> str:
    """1234.56 → '1.234,56'. None / 0 → '0,00'."""
    if val is None:
        val = 0.0
    # Format US, dann . ↔ , swap
    s = f"{val:,.2f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def _num(v) -> float:
    """Robuste Konvertierung: None → 0.0, sonst float()."""
    if v is None:
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(".", "").replace(",", "."))
    except (ValueError, AttributeError):
        return 0.0


# ── Filename-Parser ──────────────────────────────────────────────────────────

_RE_SALDENLISTE = re.compile(r"Saldenliste\s+(\d{2})(\d{4})\.xlsx?$", re.IGNORECASE)


def parse_filename(name: str) -> tuple[int, int] | None:
    """``Saldenliste 062025.xlsx`` → (2025, 6). Returns None bei Mismatch."""
    m = _RE_SALDENLISTE.search(name)
    if not m:
        return None
    month, year = int(m.group(1)), int(m.group(2))
    if not 1 <= month <= 12:
        return None
    return year, month


def susa_filename(
    year: int, month: int, beraterno: str = "000000", mandantno: str = "000000"
) -> str:
    """Erzeugt das von der Pipeline erwartete SUSA-Filename-Schema.

    Beispiel: 2025, 6 → SUSA_000000_000000_20250601_6.csv
    """
    period_start = f"{year:04d}{month:02d}01"
    return f"SUSA_{beraterno}_{mandantno}_{period_start}_{month}.csv"


# ── Mapping-Lookup ───────────────────────────────────────────────────────────


def _resolve_target(at_konto: str, mapping: dict, saldo: float) -> tuple[str, str] | None:
    """Liefert (skr03_konto, label) oder None wenn unmapped.

    Behandelt auto_saldo-Konten (ILV) — wählt Soll-/Haben-Variante anhand
    des YTD-Saldos.
    """
    entry = mapping.get(at_konto)
    if not entry or not isinstance(entry, dict):
        return None
    if "auto_saldo" in entry:
        soll_konto, haben_konto = entry["auto_saldo"][0], entry["auto_saldo"][1]
        target = soll_konto if saldo >= 0 else haben_konto
        return target, entry.get("label", "")
    if "skr03" in entry:
        return entry["skr03"], entry.get("label", "")
    return None


# ── Hauptkonvertierung ───────────────────────────────────────────────────────


def _aggregate_and_render(ws, mapping: dict) -> tuple[str, dict]:
    """Kern-Logik: iteriert über Worksheet-Rows, aggregiert auf SKR03, rendert CSV.

    Returnt (csv_text, stats). Side-effect-frei — kein File-I/O.
    """
    # Aggregator: skr03 → dict(label, eb, monat_soll, monat_haben, jahr_soll, jahr_haben)
    agg: dict[str, dict] = defaultdict(
        lambda: {
            "label": "",
            "eb": 0.0,
            "monat_soll": 0.0,
            "monat_haben": 0.0,
            "jahr_soll": 0.0,
            "jahr_haben": 0.0,
        }
    )
    unmapped: list[tuple[str, str]] = []
    n_data_rows = 0

    for r in range(2, ws.max_row + 1):
        konto_klasse = ws.cell(row=r, column=3).value
        konto_nr = ws.cell(row=r, column=4).value
        # Σ-Zeile (Kontoklasse oder KontoNr leer) → überspringen
        if konto_klasse is None or konto_nr is None:
            continue

        n_data_rows += 1
        at_konto = (
            str(int(konto_nr)) if isinstance(konto_nr, (int, float)) else str(konto_nr).strip()
        )
        at_label = (ws.cell(row=r, column=5).value or "").strip()
        eb = _num(ws.cell(row=r, column=6).value)
        jahr_soll = _num(ws.cell(row=r, column=7).value)
        jahr_haben = _num(ws.cell(row=r, column=8).value)  # bereits negativ in AT-XLSX
        monat_soll = _num(ws.cell(row=r, column=9).value)
        monat_haben = _num(ws.cell(row=r, column=10).value)  # bereits negativ

        # Saldo YTD = EB + Lfd.Soll + Lfd.Haben (Haben ist negativ)
        saldo = eb + jahr_soll + jahr_haben

        resolved = _resolve_target(at_konto, mapping, saldo)
        if resolved is None:
            unmapped.append((at_konto, at_label))
            continue
        skr03, skr03_label = resolved

        b = agg[skr03]
        if not b["label"]:
            b["label"] = skr03_label or at_label
        b["eb"] += eb
        b["monat_soll"] += monat_soll
        b["monat_haben"] += monat_haben
        b["jahr_soll"] += jahr_soll
        b["jahr_haben"] += jahr_haben

    # CSV in-memory rendern (StringIO)
    import io

    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";", quoting=csv.QUOTE_ALL)
    writer.writerow(CSV_HEADER_LINE_1)
    writer.writerow(CSV_HEADER_LINE_2)

    def _sort_key(k):
        try:
            return (0, int(k))
        except ValueError:
            return (1, k)

    for skr03 in sorted(agg.keys(), key=_sort_key):
        b = agg[skr03]
        saldo = b["eb"] + b["jahr_soll"] + b["jahr_haben"]
        writer.writerow(
            [
                skr03,
                b["label"],
                _fmt_eur(b["eb"]),
                _fmt_eur(b["monat_soll"]),
                _fmt_eur(b["monat_haben"]),
                _fmt_eur(b["jahr_soll"]),
                _fmt_eur(b["jahr_haben"]),
                _fmt_eur(saldo),
                "",
            ]
        )
    return buf.getvalue(), {
        "rows_read": n_data_rows,
        "skr03_konten": len(agg),
        "unmapped": unmapped,
    }


def convert_workbook(wb, mapping: dict) -> tuple[str, dict]:
    """Konvertiert ein bereits geladenes openpyxl-Workbook in DATEV-CSV-Text.

    Trennt I/O vom Konvertierungs-Code — derselbe Pfad aus CLI und
    HTTP-Endpoint nutzbar.
    """
    if "Excel-Export" not in wb.sheetnames:
        raise ValueError("Sheet 'Excel-Export' nicht gefunden")
    ws = wb["Excel-Export"]
    return _aggregate_and_render(ws, mapping)


def load_mapping(mapping_path: Path) -> dict:
    """Lädt + filtert das Mapping-JSON (entfernt _meta-Key)."""
    raw = json.loads(mapping_path.read_text(encoding="utf-8"))
    return {k: v for k, v in raw.items() if not k.startswith("_")}


def convert(xlsx_path: Path, mapping_path: Path, out_path: Path) -> dict:
    """CLI-Variante: liest XLSX + Mapping vom Filesystem, schreibt CSV."""
    mapping = load_mapping(mapping_path)
    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    csv_text, stats = convert_workbook(wb, mapping)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(csv_text, encoding="utf-8")
    return stats


# ── CLI ──────────────────────────────────────────────────────────────────────


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    p.add_argument("--xlsx", required=True, help="Pfad zur AT-Saldenliste (XLSX)")
    p.add_argument("--mapping", required=True, help="Pfad zum at_to_skr03_mapping.json")
    p.add_argument("--out", required=True, help="Output-Pfad (DATEV-CSV)")
    args = p.parse_args()
    stats = convert(Path(args.xlsx), Path(args.mapping), Path(args.out))
    print(f"✓ {stats['rows_read']} AT-Zeilen → {stats['skr03_konten']} SKR03-Konten")
    if stats["unmapped"]:
        print(f"⚠ {len(stats['unmapped'])} unmapped AT-Konten:")
        for k, lbl in stats["unmapped"]:
            print(f"    {k}  {lbl}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
