#!/usr/bin/env python3
"""Pro-Forma-SuSas (``*_pf.csv``) aus einer Monatsplanung erzeugen.

Ersetzt die fest verdrahtete Excel-Zuordnung von ``generate_proforma_susas.py``
durch zwei Dateien je Mandant:

Planung (CSV, ``;``-getrennt, Beträge in EUR, Dezimalpunkt oder -komma)::

    Zeile;Jan;Feb;Mär;Apr;Mai;Jun;Jul;Aug;Sep;Okt;Nov;Dez;Abschluss
    Umsatz Produkt;110000;110000;...;
    Personal;105916,67;...;

  Beträge positiv auf der natürlichen Seite der Zeile (Erlös = Haben,
  Aufwand = Soll). Negative Werte drehen die Seite. Die Spalte ``Abschluss``
  ist optional und wird dem Dezember zugeschlagen (die Pipeline kennt keine
  13. Periode).

Zuordnung (JSON)::

    {
      "firma": "Beispiel GmbH", "mandant": "12345", "berater": "67890",
      "jahr": 2027, "wj_beginn": "20270101",
      "zeilen": {
        "Umsatz Produkt": [{"konto": "8402", "bezeichnung": "Erlöse Produkt", "seite": "haben"}],
        "Personal": [
          {"konto": "4120", "bezeichnung": "Gehälter", "seite": "soll", "anteil": 0.82},
          {"konto": "4130", "bezeichnung": "Soziale Abgaben", "seite": "soll", "anteil": 0.18}
        ]
      }
    }

  ``anteil`` (Default 1) teilt eine Zeile auf mehrere Konten; die Anteile
  einer Zeile müssen 1 ergeben. Jede Planzeile braucht eine Zuordnung und
  umgekehrt — sonst bricht das Skript ab, statt still Werte zu verlieren.

Bilanz (optional, CSV, ``;``-getrennt, EUR)::

    Position;Eröffnung;Jan;Feb;...;Dez
    Kasse;942894,00;1200367,00;...

  Endbestände je Monat, positiv auf der natürlichen Seite (Aktiva Soll,
  Passiva Haben). Die Zuordnung bekommt dazu einen Block ``"bilanz"`` im
  selben Format wie ``"zeilen"``, mit ``seite`` ``aktiva`` oder ``passiva``.
  Das laufende Jahresergebnis gehört NICHT in die Bilanz-CSV — es entsteht
  aus den GuV-Konten. Die Konten erhalten EB-Wert, Monatsbewegung und Saldo,
  daraus rechnet das Dashboard Bilanz und indirekten Cashflow. Das Skript
  prüft je Monat, ob Soll und Haben aufgehen (Bilanz = GuV-Ergebnis).

Rundung (``--runden 100``): GuV-Konten werden kumuliert gerundet (jeder
Monat glatt, Jahressumme je Konto höchstens N/2 daneben), Bilanzbestände
direkt. Das Bilanzkonto aus ``"bilanz_ausgleich"`` (typisch die Kasse)
nimmt den Rest auf, damit Soll und Haben exakt aufgehen.

Aufruf::

    python -m pipeline.generate_proforma_from_plan \\
        --plan planung.csv --mapping zuordnung.json --out <tenant>/susa \\
        [--bilanz bilanz.csv] [--runden 100]

Schreibt ``SUSA_<mandant>_<berater>_<wj_beginn>_<1..12>_pf.csv`` im Format
der DATEV-SuSa (Monat und kumuliert), wie ``susa_reader`` sie liest.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime
from pathlib import Path

MONATE = [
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


def _zahl(s: str) -> float:
    s = (s or "").strip()
    if not s or s in ("-", "–"):
        return 0.0
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    return float(s)


def lies_planung(pfad: Path) -> dict[str, list[float]]:
    """Zeile → 12 Monatswerte (Abschluss im Dezember)."""
    with pfad.open(encoding="utf-8-sig", newline="") as f:
        zeilen = list(csv.reader(f, delimiter=";"))
    kopf = [k.strip() for k in zeilen[0]]
    if len(kopf) < 13:
        raise SystemExit(
            f"❌ {pfad.name}: erwartet Zeile + 12 Monate (+ Abschluss), gefunden {len(kopf)} Spalten"
        )
    mit_abschluss = len(kopf) >= 14
    plan: dict[str, list[float]] = {}
    for nr, z in enumerate(zeilen[1:], start=2):
        if not z or not z[0].strip() or z[0].lstrip().startswith("#"):
            continue
        name = z[0].strip()
        if name in plan:
            raise SystemExit(f"❌ {pfad.name}:{nr}: Zeile „{name}“ doppelt")
        werte = [_zahl(z[i]) if i < len(z) else 0.0 for i in range(1, 13)]
        if mit_abschluss and len(z) > 13:
            werte[11] += _zahl(z[13])
        plan[name] = werte
    return plan


def buche(plan: dict[str, list[float]], zuordnung: dict) -> dict[str, dict]:
    """Konto → {bezeichnung, soll: [12 Monatsbeträge, Soll positiv]}."""
    zeilen = zuordnung["zeilen"]
    fehlt = sorted(set(plan) - set(zeilen))
    ueber = sorted(set(zeilen) - set(plan))
    if fehlt or ueber:
        raise SystemExit(
            "❌ Planung und Zuordnung passen nicht zusammen."
            + (f"\n   ohne Zuordnung: {fehlt}" if fehlt else "")
            + (f"\n   nicht in der Planung: {ueber}" if ueber else "")
        )
    konten: dict[str, dict] = {}
    for name, ziele in zeilen.items():
        summe = sum(z.get("anteil", 1.0) for z in ziele)
        if abs(summe - 1.0) > 1e-9:
            raise SystemExit(f"❌ Zeile „{name}“: Anteile ergeben {summe}, nicht 1")
        for ziel in ziele:
            seite = ziel["seite"]
            if seite not in ("soll", "haben"):
                raise SystemExit(f"❌ Zeile „{name}“: seite muss soll|haben sein, nicht {seite!r}")
            vz = 1.0 if seite == "soll" else -1.0
            k = konten.setdefault(
                str(ziel["konto"]), {"bezeichnung": ziel["bezeichnung"], "soll": [0.0] * 12}
            )
            for m, wert in enumerate(plan[name]):
                k["soll"][m] += vz * wert * ziel.get("anteil", 1.0)
    for k in konten.values():
        k["soll"] = [round(v, 2) for v in k["soll"]]
    return konten


def lies_bilanz(pfad: Path) -> dict[str, tuple[float, list[float]]]:
    """Position → (Eröffnung, 12 Monatsendbestände)."""
    with pfad.open(encoding="utf-8-sig", newline="") as f:
        zeilen = list(csv.reader(f, delimiter=";"))
    if len(zeilen[0]) < 14:
        raise SystemExit(f"❌ {pfad.name}: erwartet Position + Eröffnung + 12 Monate")
    bilanz: dict[str, tuple[float, list[float]]] = {}
    for nr, z in enumerate(zeilen[1:], start=2):
        if not z or not z[0].strip() or z[0].lstrip().startswith("#"):
            continue
        name = z[0].strip()
        if name in bilanz:
            raise SystemExit(f"❌ {pfad.name}:{nr}: Position „{name}“ doppelt")
        bilanz[name] = (_zahl(z[1]), [_zahl(z[i]) if i < len(z) else 0.0 for i in range(2, 14)])
    return bilanz


def buche_bilanz(bilanz: dict, zuordnung: dict, guv_konten: dict) -> dict[str, dict]:
    """Konto → {bezeichnung, eb, saldo: [12]} (Soll positiv)."""
    ziele_je_pos = zuordnung.get("bilanz") or {}
    fehlt = sorted(set(bilanz) - set(ziele_je_pos))
    ueber = sorted(set(ziele_je_pos) - set(bilanz))
    if fehlt or ueber:
        raise SystemExit(
            "❌ Bilanz und Zuordnung passen nicht zusammen."
            + (f"\n   ohne Zuordnung: {fehlt}" if fehlt else "")
            + (f"\n   nicht in der Bilanz: {ueber}" if ueber else "")
        )
    konten: dict[str, dict] = {}
    for name, ziele in ziele_je_pos.items():
        summe = sum(z.get("anteil", 1.0) for z in ziele)
        if abs(summe - 1.0) > 1e-9:
            raise SystemExit(f"❌ Bilanzposition „{name}“: Anteile ergeben {summe}, nicht 1")
        eb, saldi = bilanz[name]
        for ziel in ziele:
            seite = ziel["seite"]
            if seite not in ("aktiva", "passiva"):
                raise SystemExit(
                    f"❌ Bilanzposition „{name}“: seite muss aktiva|passiva sein, nicht {seite!r}"
                )
            konto = str(ziel["konto"])
            if konto in guv_konten:
                raise SystemExit(f"❌ Konto {konto} steht in GuV und Bilanz")
            vz = (1.0 if seite == "aktiva" else -1.0) * ziel.get("anteil", 1.0)
            k = konten.setdefault(
                konto, {"bezeichnung": ziel["bezeichnung"], "eb": 0.0, "saldo": [0.0] * 12}
            )
            k["eb"] += vz * eb
            for m, wert in enumerate(saldi):
                k["saldo"][m] += vz * wert
    for k in konten.values():
        k["eb"] = round(k["eb"], 2)
        k["saldo"] = [round(v, 2) for v in k["saldo"]]
    return konten


def abstimmung(guv: dict, bilanz: dict) -> list[float]:
    """Je Monat: Summe aller Salden (Soll positiv). 0 = Soll und Haben gehen auf.

    Index 0..11 = Monate; vorangestellt die Eröffnungsbilanz.
    """
    eb = round(sum(k["eb"] for k in bilanz.values()), 2)
    rest = [eb]
    for m in range(12):
        s = sum(k["saldo"][m] for k in bilanz.values())
        s += sum(sum(k["soll"][: m + 1]) for k in guv.values())
        rest.append(round(s, 2))
    return rest


def runde(guv: dict, bilanz: dict | None, n: float, ausgleich: str | None) -> None:
    """Rundet auf Vielfache von n (in place); Ausgleichskonto schließt die Bilanz."""

    def r(v: float) -> float:
        return round(round(v / n) * n, 2)

    for k in guv.values():
        cum, vorher, monate = 0.0, 0.0, []
        for v in k["soll"]:
            cum += v
            gerundet = r(cum)
            monate.append(round(gerundet - vorher, 2))
            vorher = gerundet
        k["soll"] = monate
    if not bilanz:
        return
    if not ausgleich or ausgleich not in bilanz:
        raise SystemExit('❌ --runden mit Bilanz braucht "bilanz_ausgleich" (ein Bilanzkonto)')
    for k in bilanz.values():
        k["eb"] = r(k["eb"])
        k["saldo"] = [r(v) for v in k["saldo"]]
    andere = [k for nr, k in bilanz.items() if nr != ausgleich]
    a = bilanz[ausgleich]
    a["eb"] = round(-sum(k["eb"] for k in andere), 2)
    for m in range(12):
        guv_kum = sum(sum(k["soll"][: m + 1]) for k in guv.values())
        a["saldo"][m] = round(-(sum(k["saldo"][m] for k in andere) + guv_kum), 2)


def _eur(v: float) -> str:
    if abs(v) < 0.005:
        return '""'
    s = f"{abs(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return s


def _seiten(v: float) -> str:
    """Soll-positiven Betrag als 'Soll;Haben' schreiben."""
    return f'{_eur(v)};""' if v >= 0 else f'"";{_eur(-v)}'


def susa_text(
    monat: int, konten: dict[str, dict], meta: dict, stempel: str, bilanz: dict | None = None
) -> str:
    name = MONATE[monat]
    jahr = meta["jahr"]
    kum = f"{MONATE[0]} - {name}"
    zeilen = [
        f"Pro-Forma SuSa | Summen- und Saldenliste für {name} {jahr}",
        f'"{meta["firma"]}";{meta["mandant"]};{meta["berater"]};{stempel}',
        "",
        "Konten:;Wirtschaftsjahr:;Zeitraum:;Währung:;Nullsalden:",
        f"Sachkonten;01.01.{jahr};{name} {jahr};EUR;Alle Konten",
        "",
        f"Konto;Kontobezeichnung;EB-Wert Soll;EB-Wert Haben;{name} Soll;{name} Haben;"
        f"{kum} Soll;{kum} Haben;Saldo per {name} Soll;Saldo per {name} Haben",
    ]
    bilanz = bilanz or {}
    # Konten mit Unterkonto ("4400 00") sortieren nach (Konto, Unterkonto)
    for konto in sorted([*konten, *bilanz], key=lambda k: tuple(int(t) for t in k.split())):
        if konto in bilanz:
            b = bilanz[konto]
            vorher = b["eb"] if monat == 0 else b["saldo"][monat - 1]
            saldo = b["saldo"][monat]
            zeilen.append(
                f'"{konto}";"{b["bezeichnung"]:<40}";{_seiten(b["eb"])};'
                f"{_seiten(round(saldo - vorher, 2))};{_seiten(round(saldo - b['eb'], 2))};"
                f"{_seiten(saldo)}"
            )
            continue
        k = konten[konto]
        periode = k["soll"][monat]
        kumuliert = round(sum(k["soll"][: monat + 1]), 2)
        if abs(kumuliert) < 0.005 and abs(periode) < 0.005:
            continue
        zeilen.append(
            f'"{konto}";"{k["bezeichnung"]:<40}";"";"";'
            f"{_seiten(periode)};{_seiten(kumuliert)};{_seiten(kumuliert)}"
        )
    return "\n".join(zeilen) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--plan", required=True, type=Path)
    ap.add_argument("--mapping", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--bilanz", type=Path, help="Monatsendbestände je Bilanzposition (optional)")
    ap.add_argument("--runden", type=float, help="auf Vielfache runden, z. B. 100")
    a = ap.parse_args(argv)

    meta = json.loads(a.mapping.read_text(encoding="utf-8"))
    konten = buche(lies_planung(a.plan), meta)
    bilanz = buche_bilanz(lies_bilanz(a.bilanz), meta, konten) if a.bilanz else None
    if a.runden:
        runde(konten, bilanz, a.runden, meta.get("bilanz_ausgleich"))
    stempel = datetime.now().strftime("%d.%m.%Y %H:%M Uhr")
    a.out.mkdir(parents=True, exist_ok=True)
    for m in range(12):
        datei = (
            a.out / f"SUSA_{meta['mandant']}_{meta['berater']}_{meta['wj_beginn']}_{m + 1}_pf.csv"
        )
        datei.write_text(susa_text(m, konten, meta, stempel, bilanz), encoding="utf-8")
        print(f"  {datei.name}")

    erloes = -sum(sum(k["soll"]) for k in konten.values() if sum(k["soll"]) < 0)
    aufwand = sum(sum(k["soll"]) for k in konten.values() if sum(k["soll"]) > 0)
    print(f"\n12 Pro-Forma-SuSas in {a.out.resolve()}")
    print(
        f"Haben-Salden {erloes:,.2f} €  Soll-Salden {aufwand:,.2f} €  Ergebnis {erloes - aufwand:,.2f} €"
    )
    if bilanz:
        rest = abstimmung(konten, bilanz)
        groesste = max(rest, key=abs)
        print(f"Abstimmung Soll/Haben je Monat (EB, Jan–Dez): {rest}")
        if abs(groesste) > 1.0:
            print(f"⚠  Bilanz geht nicht auf: größte Differenz {groesste:,.2f} €")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
