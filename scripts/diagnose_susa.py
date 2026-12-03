#!/usr/bin/env python3
"""
diagnose_susa.py
----------------
Diagnose-Tool für die „Abweichung zur Kasse"-Lücke.

Zeigt für eine SuSa-Periode:
  1. Alle Konten mit Bewegung, gruppiert nach Mapping-Status
     (P&L-Position / Bilanz-Position / UNMAPPED).
  2. Bilanz-Check: Aktiva-Summe vs. Passiva-Summe und die Lücke.
  3. Vergleich mit Vorperiode: welche Bilanz-Delta-Bewegungen entstehen und
     welche Konten dahinter stehen.
  4. CF-Modell-Rekonstruktion exakt wie das Dashboard rechnet, plus die
     Abweichung zur Kasse.

Aufruf:
    python scripts/diagnose_susa.py --period 2026-03 --prev 2026-02
    python scripts/diagnose_susa.py --period 2026-03         # ohne Vormonat
    python scripts/diagnose_susa.py --period 2026-03 --topn 30

Quelle: liest direkt aus `susa/*.csv`, wendet das Mapping aus `tenant.json`
an — unabhängig vom pre-computed `data/guv/<ENTITY>/*.json`. Damit siehst du
auch Änderungen am Mapping sofort, ohne Pipeline-Rerun.

Tenant via `TENANT_ID` env var; Entity via `TENANT_ENTITY` (default: einzige
Entity aus tenant.entities).
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path

BASE_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(BASE_DIR))

from pipeline.position_mapper import apply_mapping
from pipeline.susa_reader import read_susa_folder
from pipeline.tenant_config import TenantConfigError, load_tenant

try:
    TENANT = load_tenant()
    ENTITY = TENANT.resolve_entity_id()
except TenantConfigError as _e:
    raise SystemExit(f"❌ tenant.json: {_e}")

SUSA_DIR = BASE_DIR / "susa" / ENTITY


def fmt_eur(v: float, width: int = 14) -> str:
    if v == 0 or v is None:
        return f"{'—':>{width}}"
    return f"{v:>{width},.2f}"


def colored(text: str, color: str) -> str:
    """Nur ANSI-Farben wenn stdout ein TTY ist."""
    if not sys.stdout.isatty():
        return text
    codes = {"red": "31", "green": "32", "yellow": "33", "cyan": "36", "grey": "90", "bold": "1"}
    return f"\033[{codes[color]}m{text}\033[0m"


def load_bs_config() -> tuple[list[dict], set[str], set[str]]:
    """Liefert (bs_positions, aktiva_names, passiva_names) aus tenant.json."""
    bs = TENANT.balance_sheet_positions
    aktiva = {p["name"] for p in bs if p.get("sign") == "debit"}
    passiva = {p["name"] for p in bs if p.get("sign") == "credit"}
    return bs, aktiva, passiva


def build_konto_index(mapped: dict) -> dict[str, str]:
    """konto_nr → position_name (P&L oder BS, was zuerst gemapped wurde)."""
    idx: dict[str, str] = {}
    for pos_name, pos in mapped["positions"].items():
        for acc in pos["accounts"]:
            idx.setdefault(acc["nr"], pos_name)
    return idx


def section(title: str) -> None:
    print()
    print(colored("─" * 80, "grey"))
    print(colored(f"  {title}", "bold"))
    print(colored("─" * 80, "grey"))


def diagnose_period(period_key: str, periods: dict, prev_key: str | None, topn: int) -> None:
    if period_key not in periods:
        print(f"❌ Periode {period_key} nicht in {SUSA_DIR}")
        sys.exit(1)
    pdata = periods[period_key]
    accounts = pdata["accounts"]
    year, month = pdata["year"], pdata["month"]

    mapped = apply_mapping(
        accounts,
        ENTITY,
        year,
        month,
        TENANT.guv_positions,
        TENANT.balance_sheet_positions,
        TENANT.legacy_overrides,
    )
    bs_cfg, aktiva_names, passiva_names = load_bs_config()
    bs_names = aktiva_names | passiva_names

    konto_to_pos = build_konto_index(mapped)

    # ────────────────────────────────────────────────────────────────
    print(colored(f"\n  SuSa-Diagnose {period_key}", "bold"))
    print(f"  Quelle : {', '.join(pdata['source_files'])}")
    print(f"  Konten : {len(accounts)} total")

    # ── Konten-Übersicht gruppiert nach Mapping ──
    section("1. Unmapped Konten mit Bewegung (period_soll + period_haben > 0)")
    unmapped = []
    for knr, kdata in accounts.items():
        if knr in konto_to_pos:
            continue
        mov = max(kdata["period_soll"], kdata["period_haben"])
        if mov > 0:
            unmapped.append((knr, kdata, kdata["period_soll"] - kdata["period_haben"]))
    if not unmapped:
        print(colored("  ✓ keine — alle bewegten Konten sind im Mapping", "green"))
    else:
        unmapped.sort(key=lambda x: -abs(x[2]))
        print(
            f"  {'Konto':6s} {'Bezeichnung':40s} {'Soll':>12s} {'Haben':>12s} {'Netto (S-H)':>14s}"
        )
        tot_s, tot_h = 0.0, 0.0
        for knr, kdata, netto in unmapped[:topn]:
            print(
                f"  {knr:6s} {kdata['name'][:40]:40s} "
                f"{fmt_eur(kdata['period_soll'], 12)} "
                f"{fmt_eur(kdata['period_haben'], 12)} "
                f"{colored(fmt_eur(netto, 14), 'yellow' if abs(netto) > 100 else 'grey')}"
            )
            tot_s += kdata["period_soll"]
            tot_h += kdata["period_haben"]
        if len(unmapped) > topn:
            print(f"  … {len(unmapped) - topn} weitere mit kleinerer Bewegung")
        print(
            f"  {'SUM':6s} {'':40s} {fmt_eur(tot_s, 12)} {fmt_eur(tot_h, 12)} {fmt_eur(tot_s - tot_h, 14)}"
        )

    # ── Bilanz-Check: Aktiva vs Passiva ──
    section("2. Bilanz-Check (Stand Ende Monat)")
    aktiva_sum = sum(
        mapped["positions"][n]["value_eur"] for n in aktiva_names if n in mapped["positions"]
    )
    passiva_sum = sum(
        mapped["positions"][n]["value_eur"] for n in passiva_names if n in mapped["positions"]
    )
    bs_delta = aktiva_sum - passiva_sum

    print(f"  Aktiva-Summe   {fmt_eur(aktiva_sum, 16)}")
    for name in sorted(aktiva_names):
        v = mapped["positions"].get(name, {}).get("value_eur", 0.0)
        print(f"     {name:50s} {fmt_eur(v, 14)}")
    print()
    print(f"  Passiva-Summe  {fmt_eur(passiva_sum, 16)}")
    for name in sorted(passiva_names):
        v = mapped["positions"].get(name, {}).get("value_eur", 0.0)
        print(f"     {name:50s} {fmt_eur(v, 14)}")
    print()
    cls = "red" if abs(bs_delta) > 100 else "green"
    print(
        f"  Differenz (A−P){fmt_eur(bs_delta, 16)}  {colored('⇐ nicht ausgeglichen' if abs(bs_delta) > 100 else 'ausgeglichen', cls)}"
    )
    if abs(bs_delta) > 100:
        print(
            colored(
                f"  > Bilanz ist um {bs_delta:,.2f} EUR offen. In SuSa ueblich: das laufende",
                "grey",
            )
        )
        print(colored("    Jahresergebnis ist noch nicht ins EK gebucht. Dieser Rest", "grey"))
        print(colored("    verschiebt sich Monat fuer Monat, und genau die monatliche", "grey"))
        print(colored("    Aenderung erscheint als Abweichung zur Kasse.", "grey"))

    # ── Vergleich mit Vormonat ──
    if prev_key and prev_key in periods:
        section(f"3. Deltas {prev_key} → {period_key}")

        pdata_prev = periods[prev_key]
        accounts_prev = pdata_prev["accounts"]
        mapped_prev = apply_mapping(
            accounts_prev,
            ENTITY,
            pdata_prev["year"],
            pdata_prev["month"],
            TENANT.guv_positions,
            TENANT.balance_sheet_positions,
            TENANT.legacy_overrides,
        )

        bs_positions = [p for p in bs_cfg if p["name"] in bs_names]
        print(f"  {'Position':45s} {'Feb-Saldo':>14s} {'Mär-Saldo':>14s} {'Δ':>14s}")
        deltas = {}
        for p in bs_positions:
            n = p["name"]
            v_now = mapped["positions"].get(n, {}).get("value_eur", 0.0)
            v_prev = mapped_prev["positions"].get(n, {}).get("value_eur", 0.0)
            d = v_now - v_prev
            deltas[n] = d
            sign_sym = "A" if p.get("sign") == "debit" else "P"
            c = "yellow" if abs(d) > 100 else "grey"
            print(
                f"  [{sign_sym}] {n:41s} {fmt_eur(v_prev, 14)} {fmt_eur(v_now, 14)} "
                f"{colored(fmt_eur(d, 14), c)}"
            )
        prev_bs_delta = sum(
            mapped_prev["positions"].get(n, {}).get("value_eur", 0.0) for n in aktiva_names
        ) - sum(mapped_prev["positions"].get(n, {}).get("value_eur", 0.0) for n in passiva_names)
        print()
        print(
            f"  Bilanz-Δ (A−P) Vormonat → aktuell:  "
            f"{fmt_eur(prev_bs_delta, 14)} → {fmt_eur(bs_delta, 14)}  "
            f"Veränderung: {fmt_eur(bs_delta - prev_bs_delta, 14)}"
        )

        # ── CF-Modell exakt wie Dashboard ──
        section(f"4. CF-Modell-Rekonstruktion {period_key}")

        def g(pos_name: str) -> float:
            return mapped["positions"].get(pos_name, {}).get("value_eur", 0.0)

        # EBT aus P&L
        pl_plus = g("Umsatzerlöse") + g("Sonstige betriebliche Erträge")
        pl_minus = (
            g("Personalkosten")
            + g("Material – Serie")
            + g("Material – Prototyping/R&D")
            + g("Fremdleistungen")
            + g("Raumkosten")
            + g("Werbekosten")
            + g("Reisekosten")
            + g("IT & Lizenzen")
            + g("Beratungskosten")
            + g("Buchführungs- und Abschlusskosten")
            + g("Sonstige betriebliche Aufwendungen")
            + g("Abschreibungen")
            + g("Finanzergebnis")
        )
        ebt = pl_plus - pl_minus
        abschr = g("Abschreibungen")
        d = deltas

        print(f"  EBT (Jahresüberschuss-Monat):        {fmt_eur(ebt, 14)}")
        print(f"  + Abschreibungen:                    {fmt_eur(abschr, 14)}")
        print(f"  ± Δ Rückstellungen:                  {fmt_eur(d.get('Rückstellungen', 0), 14)}")
        print(
            f"  − Δ Forderungen L+L:                 {fmt_eur(-d.get('Forderungen aus L+L', 0), 14)}"
        )
        print(f"  − Δ Vorräte:                         {fmt_eur(-d.get('Vorräte', 0), 14)}")
        print(
            f"  ± Δ Verbindlichkeiten L+L:           {fmt_eur(d.get('Verbindlichkeiten aus L+L', 0), 14)}"
        )
        print(f"  − Δ Vorsteuer:                       {fmt_eur(-d.get('Vorsteuer (VSt)', 0), 14)}")
        print(
            f"  ± Δ USt:                             {fmt_eur(d.get('Umsatzsteuer-Verbindlichkeiten (USt)', 0), 14)}"
        )
        print(
            f"  ± Δ Lohnverbindlichkeiten:           {fmt_eur(d.get('Lohn- / Gehaltsverbindlichkeiten', 0), 14)}"
        )
        print(
            f"  ± Δ Sonst. Verbindlichkeiten:        {fmt_eur(d.get('Sonstige Verbindlichkeiten', 0), 14)}"
        )
        print(
            f"  − Δ Sonstiges UV:                    {fmt_eur(-d.get('Sonstiges Umlaufvermögen', 0), 14)}"
        )
        op_cf = (
            ebt
            + abschr
            + d.get("Rückstellungen", 0)
            - d.get("Forderungen aus L+L", 0)
            - d.get("Vorräte", 0)
            + d.get("Verbindlichkeiten aus L+L", 0)
            - d.get("Vorsteuer (VSt)", 0)
            + d.get("Umsatzsteuer-Verbindlichkeiten (USt)", 0)
            + d.get("Lohn- / Gehaltsverbindlichkeiten", 0)
            + d.get("Sonstige Verbindlichkeiten", 0)
            - d.get("Sonstiges Umlaufvermögen", 0)
        )
        print(f"  = Operativer Cashflow:               {colored(fmt_eur(op_cf, 14), 'cyan')}")

        fin_cf = d.get("Verbindlichkeiten Darlehen & Mietkauf", 0) + d.get("Eigenkapital", 0)
        print(f"  Finanzierungs-CF (ΔDarlehen + ΔEK):  {colored(fmt_eur(fin_cf, 14), 'cyan')}")

        inv_cf = -(d.get("Anlagevermögen", 0) + abschr)
        print(f"  Investitions-CF (−(ΔAnlage + D&A)):  {colored(fmt_eur(inv_cf, 14), 'cyan')}")

        total_cf = op_cf + fin_cf + inv_cf
        d_kasse = d.get("Kassenbestand / Bankguthaben", 0)
        abw = d_kasse - total_cf

        print(f"  {'':37s} {'─' * 14}")
        print(f"  Modellierter Gesamt-CF:              {fmt_eur(total_cf, 14)}")
        print(f"  ΔKasse (tatsächlich):                {fmt_eur(d_kasse, 14)}")
        cls = "red" if abs(abw) > 1 else "green"
        print(
            f"  {colored('ABWEICHUNG zur Kasse:', 'bold')}                {colored(fmt_eur(abw, 14), cls)}"
        )

        # ── Hypothesen-Check: welche Konten bewegen die Bilanzlücke? ──
        section("5. Konto-Drill-Down der Bilanz-Δ-Bewegungen")
        print("  (Konten nach Position gruppiert; Top-Bewegungen pro BS-Position)")

        # Vorperiode-Index für per-Konto-Delta
        prev_sal = {
            knr: (kd.get("saldo_soll", 0) - kd.get("saldo_haben", 0))
            for knr, kd in accounts_prev.items()
        }
        curr_sal = {
            knr: (kd.get("saldo_soll", 0) - kd.get("saldo_haben", 0))
            for knr, kd in accounts.items()
        }

        all_knr = set(prev_sal) | set(curr_sal)
        per_pos: dict[str, list] = defaultdict(list)
        for knr in all_knr:
            d_sal = curr_sal.get(knr, 0) - prev_sal.get(knr, 0)
            if abs(d_sal) < 1:
                continue
            pos_name = konto_to_pos.get(knr) or "⚠ UNMAPPED"
            name = (accounts.get(knr) or accounts_prev.get(knr) or {}).get("name", "?")
            per_pos[pos_name].append((knr, name, d_sal))

        # Pro BS-Position top-Bewegungen anzeigen
        for pos_name in sorted(per_pos.keys(), key=lambda n: n if n in bs_names else f"zz_{n}"):
            entries = per_pos[pos_name]
            entries.sort(key=lambda x: -abs(x[2]))
            is_bs = pos_name in bs_names
            is_unmapped = pos_name.startswith("⚠")
            total = sum(e[2] for e in entries)
            if not is_bs and not is_unmapped:
                continue  # P&L-Konten-Deltas aus Salden lass ich raus (Flows sind Periodenbeträge)
            head_c = "red" if is_unmapped else "cyan"
            print(f"\n  {colored(pos_name, head_c)} (Σ Δ-Saldo: {fmt_eur(total, 14)})")
            for knr, name, d_sal in entries[:10]:
                print(f"    {knr:6s} {name[:50]:50s} {fmt_eur(d_sal, 14)}")
            if len(entries) > 10:
                print(f"    … {len(entries) - 10} weitere Konten")
    else:
        if prev_key:
            print(
                colored(
                    f"\n  (Vormonat {prev_key} nicht in SuSa-Ordner → Delta-Analyse übersprungen)",
                    "grey",
                )
            )


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--period", required=True, help="z.B. 2026-03")
    ap.add_argument("--prev", help="Vormonat für Delta-Analyse, z.B. 2026-02")
    ap.add_argument("--topn", type=int, default=20, help="Max Einträge pro Liste (Default 20)")
    args = ap.parse_args()

    periods = read_susa_folder(SUSA_DIR, ENTITY)
    diagnose_period(args.period, periods, args.prev, args.topn)


if __name__ == "__main__":
    main()
