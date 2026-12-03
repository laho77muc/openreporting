"""
position_mapper.py
------------------
Wendet GuV-/Bilanz-Positions-Mappings aus `tenant.json` auf SuSa-Kontendaten an.

(Vorher: `yaml_mapper.py`, das `config/guv_mapping.yaml` geladen hat — ab
Phase 2 kommen positions/bs_positions direkt aus `TenantConfig`.)

Logik:
  1. Prüft ob für die Entity + Periode ein `legacy_override` (scope=guv|both)
     die Positions-Liste ersetzt.
  2. Ordnet jeden Kontensaldo einer GuV-Position zu (First-Match-Wins über
     alle Positionen hinweg).
  3. Berechnet den Positionswert nach Vorzeichen-Konvention:
       sign="credit" → value = haben - soll  (Erträge / Passiva)
       sign="debit"  → value = soll  - haben (Aufwendungen / Aktiva)
     Positiver Wert = planmäßig (Erlös bei credit, Kosten bei debit).
  4. Bilanzpositionen werden separat verarbeitet und nutzen Saldo-Spalten
     (Endbestand) statt Periodenbeträge. Legacy-Overrides mit scope=bs|both
     greifen analog.
"""

from __future__ import annotations

from datetime import date
from typing import Optional


def _account_in_range(account_nr: str, range_str: str) -> bool:
    """Prüft ob Kontonummer-Key zur Range/Einzelkonto-Spec passt.

    Konto-Keys aus susa_reader können Sub-Konto-Suffix enthalten:
        "4400"      — Hauptkonto ohne Sub
        "4400 00"   — Hauptkonto 4400 mit Sub 00
        "4400 02"   — Hauptkonto 4400 mit Sub 02

    Range-Spec-Varianten:
        "4000-4799"  — Range über Hauptnummern, Sub egal
        "6825"       — Einzelkonto, Sub egal (matcht "6825", "6825 00", …)
        "4400 02"    — Einzelkonto mit Sub-Spezifikation, exakter Match nur
                       auf "4400 02" (NICHT auf "4400 00" oder "4400")
        "4400 00-4400 03"  — Range über Subs eines Hauptkontos
    """
    range_str = str(range_str).strip()

    # Konto-Key in Haupt + Sub zerlegen
    acc_parts = account_nr.split()
    acc_main = acc_parts[0]
    acc_sub = acc_parts[1] if len(acc_parts) > 1 else None

    # Range mit "-": könnte über Hauptnummern oder über Sub-Konten gehen
    if "-" in range_str:
        a, b = range_str.split("-", 1)
        a, b = a.strip(), b.strip()
        # Wenn Range beide Sub-Konten enthält: Subs vergleichen
        if " " in a and " " in b:
            am_main, am_sub = a.split()
            bm_main, bm_sub = b.split()
            if am_main == bm_main == acc_main and acc_sub is not None:
                return am_sub <= acc_sub <= bm_sub
            return False
        # Sonst: Hauptnummern-Range (Subs ignorieren)
        return int(a.split()[0]) <= int(acc_main) <= int(b.split()[0])

    # Einzel-Spec
    if " " in range_str:
        # Sub-spezifischer Match: exakt auf "main sub"
        return account_nr == range_str
    # Hauptnummer ohne Sub-Spec: matcht alle Subs
    return acc_main == range_str


def _find_override(
    entity: str,
    period_date: date,
    overrides: list,
    scope_field: str,
) -> Optional[list]:
    """
    Liefert die Override-Positionsliste für (entity, period_date) oder None.

    `scope_field` ist "guv_positions" oder "balance_sheet_positions"; greift
    nur wenn `scope` ∈ {"both", Typ-Slug}. Typ-Slug: "guv"/"bs".
    """
    if not overrides:
        return None
    slug = "guv" if scope_field == "guv_positions" else "bs"
    for ov in overrides:
        if ov.get("entity_id") != entity:
            continue
        scope = ov.get("scope", "both")
        if scope not in ("both", slug):
            continue
        valid_until_str = ov.get("valid_until")
        if valid_until_str:
            try:
                valid_until = date.fromisoformat(str(valid_until_str))
            except ValueError:
                continue
            if period_date > valid_until:
                continue
        positions = ov.get(scope_field)
        if positions:
            return list(positions)
    return None


def _compute_position_value(
    position: dict,
    accounts: dict,
    already_mapped: set,
    use_saldo: bool = False,
    use_eb: bool = False,
) -> dict:
    """
    Berechnet Positions-Wert aus Kontodaten. Überspringt bereits gemappte Konten
    (`already_mapped`) für First-Match-Wins.

    Bei `use_saldo`: saldo_soll/haben (Bilanzposition, Endbestand).
    Bei `use_eb`:    eb_soll/haben    (Eröffnungsbilanz Januar).
    Sonst:           period_soll/haben (P&L-Flow).
    """
    pos_name = position["name"]
    sign = position["sign"]
    account_ranges = position.get("accounts", [])
    matched: list = []

    for konto_nr, kdata in accounts.items():
        if konto_nr in already_mapped:
            continue
        for rng in account_ranges:
            rng_clean = str(rng).split("#")[0].strip()  # Kommentare raus (altes YAML)
            if _account_in_range(konto_nr, rng_clean):
                if use_eb:
                    soll = kdata.get("eb_soll", 0.0)
                    haben = kdata.get("eb_haben", 0.0)
                elif use_saldo:
                    soll = kdata.get("saldo_soll", 0.0)
                    haben = kdata.get("saldo_haben", 0.0)
                else:
                    soll = kdata["period_soll"]
                    haben = kdata["period_haben"]
                amount = (haben - soll) if sign == "credit" else (soll - haben)
                matched.append(
                    {
                        "nr": konto_nr,
                        "name": kdata["name"],
                        "period_soll": round(soll, 2),
                        "period_haben": round(haben, 2),
                        "amount_eur": round(amount, 2),
                    }
                )
                break  # Konto nur einer Range je Position

    total = round(sum(a["amount_eur"] for a in matched), 2)
    return {
        "name": pos_name,
        "sign": sign,
        "value_eur": total,
        "accounts": sorted(matched, key=lambda x: x["nr"]),
    }


def apply_mapping(
    accounts: dict,
    entity: str,
    year: int,
    month: int,
    guv_positions: list,
    bs_positions: list,
    legacy_overrides: Optional[list] = None,
) -> dict:
    """
    Wendet GuV- und Bilanz-Positions-Mapping an.

    Rückgabe:
        {
            "mapping_used": "standard" | "legacy_override:<entity>",
            "positions": { name: {value_eur, sign, accounts} },
            "unmapped_accounts": [...],
            "summary": {total_ertraege_eur, total_aufwendungen_eur, ebitda_eur}
        }
    """
    period_date = date(year, month, 1)
    overrides = legacy_overrides or []

    override_guv = _find_override(entity, period_date, overrides, "guv_positions")
    guv_to_use = override_guv if override_guv is not None else guv_positions
    mapping_used = f"legacy_override:{entity}" if override_guv is not None else "standard"

    override_bs = _find_override(entity, period_date, overrides, "balance_sheet_positions")
    bs_to_use = override_bs if override_bs is not None else bs_positions

    # ── P&L-Mapping (eigenes First-Match-Wins) ───────────────────────────
    mapped_konten: set[str] = set()
    result_positions: dict[str, dict] = {}
    for position in guv_to_use:
        pr = _compute_position_value(position, accounts, mapped_konten)
        result_positions[pr["name"]] = pr
        for acc in pr["accounts"]:
            mapped_konten.add(acc["nr"])

    # ── Bilanz-Mapping (eigenes First-Match-Wins, nutzt saldo_*) ─────────
    mapped_konten_bs: set[str] = set()
    for position in bs_to_use:
        pr = _compute_position_value(position, accounts, mapped_konten_bs, use_saldo=True)
        result_positions[pr["name"]] = pr
        for acc in pr["accounts"]:
            mapped_konten_bs.add(acc["nr"])

    # ── Nicht gemappte P&L-Konten ────────────────────────────────────────
    # Wichtig: auch BS-mapped-Konten (mapped_konten_bs) ausschließen, sonst
    # erscheinen Verbindlichkeiten/Rückstellungen (3xxx in SKR03) als
    # "unmapped P&L" obwohl sie korrekt in BS aggregiert sind. Range
    # 2000-9999 deckt SKR03 (Erträge ab 4000) UND SKR04 (sonstige Erträge
    # in 2700-2799) ab. Konten unter 2000 sind reine BS-Konten (Anlage /
    # Umlauf) — werden separat aggregiert.
    unmapped = []
    for konto_nr, kdata in accounts.items():
        if konto_nr in mapped_konten or konto_nr in mapped_konten_bs:
            continue
        soll = kdata["period_soll"]
        haben = kdata["period_haben"]
        konto_main = konto_nr.split()[0] if " " in konto_nr else konto_nr
        if (soll > 0 or haben > 0) and 2000 <= int(konto_main) <= 9999:
            unmapped.append(
                {
                    "nr": konto_nr,
                    "name": kdata["name"],
                    "period_soll": round(soll, 2),
                    "period_haben": round(haben, 2),
                }
            )
    unmapped.sort(key=lambda x: x["nr"])

    # ── Zusammenfassung (nur P&L) ────────────────────────────────────────
    bs_names = {p["name"] for p in bs_to_use}
    total_ertraege = sum(
        p["value_eur"]
        for name, p in result_positions.items()
        if p["sign"] == "credit" and name not in bs_names
    )
    total_aufwendungen = sum(
        p["value_eur"]
        for name, p in result_positions.items()
        if p["sign"] == "debit" and name not in bs_names
    )
    ebitda = round(total_ertraege - total_aufwendungen, 2)

    return {
        "mapping_used": mapping_used,
        "positions": result_positions,
        "unmapped_accounts": unmapped,
        "summary": {
            "total_ertraege_eur": round(total_ertraege, 2),
            "total_aufwendungen_eur": round(total_aufwendungen, 2),
            "ebitda_eur": ebitda,
        },
    }


def apply_bs_opening_mapping(
    accounts: dict,
    entity: str,
    year: int,
    bs_positions: list,
    legacy_overrides: Optional[list] = None,
) -> dict:
    """
    Eröffnungsbilanzsalden (31.12. Vorjahr) aus EB-Spalten des Januar-SuSa.
    Gibt `{position_name: value_eur}` zurück.
    """
    period_date = date(year, 1, 1)
    override_bs = _find_override(
        entity, period_date, legacy_overrides or [], "balance_sheet_positions"
    )
    bs_to_use = override_bs if override_bs is not None else bs_positions

    mapped_konten_bs: set[str] = set()
    result: dict[str, float] = {}
    for position in bs_to_use:
        pr = _compute_position_value(position, accounts, mapped_konten_bs, use_eb=True)
        result[pr["name"]] = pr["value_eur"]
        for acc in pr["accounts"]:
            mapped_konten_bs.add(acc["nr"])
    return result
