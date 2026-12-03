"""
multi_entity_hooks.py
---------------------
Hook-Points für Multi-Entity-Mandanten (Holding mit Tochtergesellschaften).

Bei Single-Entity-Mandanten sind beide Hooks no-ops
und durchlaufen die Daten unverändert.

Aufrufreihenfolge im Pipeline-Flow:

    apply_mapping (je Entity)          # → entities_guv: {ent_id: {period: guv}}
         ↓
    apply_ilv_allocations              # Umlagen zwischen Entities
         ↓
    apply_consolidation                # Konzern-Pseudo-Entity "CON"
         ↓
    build_dashboard (je Entity + CON)  # UKV-Buckets, Rendering

IST vs. Forecast:
    Bei manchen Gruppen liegt die ILV bereits in der SuSa gebucht (eigene
    Aufwands-/Erlöskonten je Gesellschaft). Pro-Entity-
    Builds aus IST sind damit selbstkonsistent — die ILV-Engine ist für
    IST-Perioden (``meta.is_forecast=False``) ein No-Op. Die Regel-Engine
    wird erst für Forecast/Plan-Szenarien gebraucht, in denen ILV
    rechnerisch statt gebucht ist.

Die Consolidation-Engine arbeitet dagegen auch auf IST: sie aggregiert
alle Entities zu einer GRP-Pseudo-Entity und eliminiert ILV-Positionen
(GuV-Positionen, deren ``id`` mit ``ilv`` beginnt), damit die Gruppensicht
keine internen Doppelbuchungen enthält.
"""

from __future__ import annotations

from typing import Optional

from pipeline.drivers_config import DriversConfig
from pipeline.tenant_config import TenantConfig

# ─── ILV-Engine ───────────────────────────────────────────────────────────


def apply_ilv_allocations(
    entities_guv: dict[str, dict[str, dict]],
    tenant: TenantConfig,
    drivers: Optional[DriversConfig] = None,
) -> dict[str, dict[str, dict]]:
    """
    Interne Leistungsverrechnung — verteilt zentrale Kosten (Personal,
    IT-Lizenzen, Beratung) von Holding auf operative Töchter gemäß
    ``tenant.ilv_rules``.

    Input:  ``{entity_id: {period_key: guv_output_dict}}``
    Output: gleiche Struktur; GuV-Positionen für Forecast-Perioden werden
    um berechnete ILV-Deltas angereichert, pro Periode ein ``ilv_computed``-
    Block im ``meta``. IST-Perioden durchlaufen unverändert.

    No-op wenn ``features.ilv`` aus, keine Regeln, Single-Entity oder
    keine drivers.json.
    """
    if not tenant.features.get("ilv"):
        return entities_guv
    if len(entities_guv) <= 1:
        return entities_guv
    if not tenant.ilv_rules:
        return entities_guv
    if drivers is None:
        # Ohne Driver-Daten können Quoten nicht aufgelöst werden. Wir geben
        # das Dict still zurück — der Build-Log dokumentiert das separat.
        return entities_guv

    all_entity_ids = list(entities_guv.keys())

    for rule in tenant.ilv_rules:
        rtype = rule.get("type")
        if rtype not in {"personnel_proportional", "flat_fee_per_unit"}:
            # Unbekannter Typ → still überspringen. Schema-Check kommt später.
            continue
        holder = rule.get("holder")
        if not holder or holder not in entities_guv:
            continue
        basis = rule.get("basis_driver")
        if not basis or (drivers and not drivers.has(basis)):
            continue

        receivers_spec = rule.get("receivers", "ALL")
        if receivers_spec == "ALL":
            receivers = list(all_entity_ids)
        elif isinstance(receivers_spec, list):
            receivers = [r for r in receivers_spec if r in entities_guv]
        else:
            continue

        # Für jede Forecast-Periode die Regel anwenden. IST-Perioden
        # (``is_forecast=False``) werden übersprungen — ILV ist dort
        # bereits in SuSa gebucht.
        periods = set()
        for ent_results in entities_guv.values():
            for pk, per in ent_results.items():
                if (per.get("meta") or {}).get("is_forecast"):
                    periods.add(pk)

        for period_key in sorted(periods):
            if rtype == "personnel_proportional":
                _apply_personnel_proportional(
                    entities_guv,
                    rule,
                    holder,
                    receivers,
                    basis,
                    period_key,
                    drivers,
                )
            elif rtype == "flat_fee_per_unit":
                _apply_flat_fee(
                    entities_guv,
                    rule,
                    holder,
                    receivers,
                    basis,
                    period_key,
                    drivers,
                )

    return entities_guv


def _apply_personnel_proportional(
    entities_guv: dict,
    rule: dict,
    holder: str,
    receivers: list[str],
    basis_driver: str,
    period_key: str,
    drivers: DriversConfig,
) -> None:
    """Holder-Personalkosten aus angegebenen Kostenstellen proportional
    zum Driver-Anteil auf alle Receiver verteilen.

    Setzt ``meta.ilv_computed[rule_id]`` pro Entity. Modifiziert keine
    gemappten GuV-Positionen direkt — die Rendering-Schicht liest die
    ILV-Deltas aus dem Meta-Block und blendet sie als Sub-Rows ein.
    """
    holder_period = entities_guv.get(holder, {}).get(period_key) or {}
    if not holder_period:
        return
    cost_centers = rule.get("cost_centers") or []

    # Holder-Personalkosten aus per-Kostenstelle-Breakdown ziehen (Personal-
    # Allocator schreibt das in guv.personnel_breakdown; wenn nicht da,
    # fallback: 0 → kein Effekt).
    pb = holder_period.get("personnel_breakdown") or {}
    cc_costs = {cc: float(pb.get(cc, 0.0)) for cc in cost_centers}

    shares = drivers.shares(basis_driver, receivers, period_key)

    computed = {}
    for receiver in receivers:
        share = shares.get(receiver, 0.0)
        if share <= 0:
            continue
        for cc, cost in cc_costs.items():
            if cost == 0:
                continue
            delta = round(cost * share, 2)
            if delta == 0:
                continue
            computed.setdefault(receiver, {})[cc] = delta

    rule_id = rule.get("id") or "personnel_proportional"

    # Holder: Erlöse (Summe der an andere Receiver weiterverrechneten Anteile)
    holder_meta = holder_period.setdefault("meta", {})
    ilv_computed = holder_meta.setdefault("ilv_computed", {})
    holder_total_ertrag = 0.0
    for receiver, by_cc in computed.items():
        if receiver == holder:
            continue
        holder_total_ertrag += sum(by_cc.values())
    ilv_computed[rule_id] = {
        "type": "personnel_proportional",
        "role": "holder",
        "counterparty": [r for r in receivers if r != holder],
        "ertrag_eur": round(holder_total_ertrag, 2),
    }

    # Receiver: Aufwand je Kostenstelle
    for receiver, by_cc in computed.items():
        if receiver == holder:
            continue
        rec_period = entities_guv.setdefault(receiver, {}).setdefault(period_key, {})
        rec_meta = rec_period.setdefault("meta", {})
        rec_ilv = rec_meta.setdefault("ilv_computed", {})
        rec_ilv[rule_id] = {
            "type": "personnel_proportional",
            "role": "receiver",
            "counterparty": holder,
            "aufwand_by_cost_center": by_cc,
            "aufwand_total_eur": round(sum(by_cc.values()), 2),
        }


def _apply_flat_fee(
    entities_guv: dict,
    rule: dict,
    holder: str,
    receivers: list[str],
    basis_driver: str,
    period_key: str,
    drivers: DriversConfig,
) -> None:
    """Pauschal-Fee pro Driver-Einheit pro Monat vom Holder an Receiver."""
    eur_per_unit = float(rule.get("eur_per_unit") or 0.0)
    if eur_per_unit == 0:
        return

    rule_id = rule.get("id") or "flat_fee_per_unit"

    holder_period = entities_guv.setdefault(holder, {}).setdefault(period_key, {})
    holder_meta = holder_period.setdefault("meta", {})
    holder_ilv = holder_meta.setdefault("ilv_computed", {})

    total_ertrag = 0.0
    for receiver in receivers:
        if receiver == holder:
            continue  # Lizenzgeber bucht sich selbst keinen Aufwand
        units = drivers.value(basis_driver, receiver, period_key)
        if units <= 0:
            continue
        fee = round(units * eur_per_unit, 2)
        if fee == 0:
            continue

        rec_period = entities_guv.setdefault(receiver, {}).setdefault(period_key, {})
        rec_meta = rec_period.setdefault("meta", {})
        rec_ilv = rec_meta.setdefault("ilv_computed", {})
        rec_ilv[rule_id] = {
            "type": "flat_fee_per_unit",
            "role": "receiver",
            "counterparty": holder,
            "units": units,
            "eur_per_unit": eur_per_unit,
            "aufwand_total_eur": fee,
        }
        total_ertrag += fee

    holder_ilv[rule_id] = {
        "type": "flat_fee_per_unit",
        "role": "holder",
        "counterparty": [r for r in receivers if r != holder],
        "ertrag_eur": round(total_ertrag, 2),
    }


# ─── Consolidation-Engine ─────────────────────────────────────────────────


# GuV-Position-IDs, die in der Konzernsicht eliminiert werden (Intercompany).
# Konvention: id beginnt mit ``ilv`` (lowercase). Wird bei ``eliminate_intercompany``
# angewandt.
def _is_ilv_position_id(pos_id: str) -> bool:
    return bool(pos_id) and pos_id.lower().startswith("ilv")


def apply_consolidation(
    entities_guv: dict[str, dict[str, dict]],
    tenant: TenantConfig,
) -> dict[str, dict[str, dict]]:
    """
    Erzeugt eine Konzern-Pseudo-Entity (ID aus ``consolidation.root_entity``
    mit Suffix ``_GRP``, default ``GRP``) aus allen Entities gemäß
    ``tenant.consolidation``-Regeln.

    Eliminierung: Positionen, deren ``id`` mit ``ilv`` beginnt (Konvention),
    werden auf 0 gesetzt, wenn ``eliminate_intercompany=true``.

    Input/Output wie bei ``apply_ilv_allocations``; die Konsolidierungs-
    Entity wird additiv eingefügt, Einzel-Entities bleiben erhalten.

    No-op wenn ``features.consolidation`` aus oder Single-Entity.
    """
    if not tenant.features.get("consolidation"):
        return entities_guv
    if len(entities_guv) <= 1:
        return entities_guv
    cons = tenant.consolidation or {}
    if not cons:
        return entities_guv

    grp_id = "GRP"
    eliminate = bool(cons.get("eliminate_intercompany", True))

    # Konsolidierungsdifferenz: Beide Seiten konzerninterner Posten auf 0 zu
    # setzen ist nur richtig, wenn sie sich decken. Weichen sie ab (HOL bucht
    # die Rechnung im Mai, die Tochter im Juni; HOL storniert, die Tochter
    # nicht), bleibt die Differenz sonst nirgends stehen und erscheint im
    # Konzern-Cashflow als „Abweichung zur Kasse". Mit
    # ``consolidation.difference_positions`` wird sie stattdessen als eigene
    # GuV- bzw. Bilanzposition ausgewiesen (Haben-Saldo: Erträge − Aufwand,
    # Verbindlichkeiten − Forderungen).
    diff_cfg = cons.get("difference_positions") or {}
    diff_guv_name = _position_name_by_id(tenant.guv_positions, diff_cfg.get("guv"))
    diff_bs_name = _position_name_by_id(tenant.balance_sheet_positions, diff_cfg.get("bs"))
    bs_names = {p.get("name") for p in tenant.balance_sheet_positions}

    # Sammle alle Perioden aus allen Entities
    all_periods: set[str] = set()
    for ent_results in entities_guv.values():
        all_periods.update(ent_results.keys())

    grp_results: dict[str, dict] = {}
    entity_ids = sorted(entities_guv.keys())

    for period_key in sorted(all_periods):
        # Pro Periode: Positionen summieren, ILV ggf. eliminieren
        agg_positions: dict[str, dict] = {}
        agg_plan: dict[str, dict] = {}
        agg_opening_bs: dict[str, float] = {}
        # Restbeträge der Eliminierung, getrennt nach GuV und Bilanz
        resid = {"guv": 0.0, "bs": 0.0, "plan_guv": 0.0, "plan_bs": 0.0, "opening_bs": 0.0}
        has_plan_delta = False
        is_forecast = False
        years: set[int] = set()
        months: set[int] = set()
        source_files: list[str] = []

        for eid in entity_ids:
            per = entities_guv[eid].get(period_key)
            if not per:
                continue
            meta = per.get("meta") or {}
            if meta.get("is_forecast"):
                is_forecast = True
            if meta.get("year"):
                years.add(meta["year"])
            if meta.get("month"):
                months.add(meta["month"])
            if meta.get("has_plan_delta"):
                has_plan_delta = True
            for sf in meta.get("source_files") or []:
                source_files.append(f"{eid}:{sf}")

            # IST-Positionen summieren
            for pname, pdata in (per.get("positions") or {}).items():
                val = float(pdata.get("value_eur", 0.0))
                if eliminate and _position_is_ilv_by_name(pname, tenant):
                    side = "bs" if pname in bs_names else "guv"
                    resid[side] += _credit_signed(val, pdata.get("sign"), pname, tenant)
                    val = 0.0
                if pname in agg_positions:
                    agg_positions[pname]["value_eur"] = agg_positions[pname]["value_eur"] + val
                else:
                    agg_positions[pname] = {
                        "value_eur": val,
                        "sign": pdata.get("sign"),
                        "accounts": list(pdata.get("accounts") or []),
                    }

            # Plan-Positionen (falls vorhanden)
            for pname, pdata in (per.get("plan_positions") or {}).items():
                val = float(pdata.get("value_eur", 0.0))
                if eliminate and _position_is_ilv_by_name(pname, tenant):
                    side = "plan_bs" if pname in bs_names else "plan_guv"
                    resid[side] += _credit_signed(val, pdata.get("sign"), pname, tenant)
                    val = 0.0
                if pname in agg_plan:
                    agg_plan[pname]["value_eur"] += val
                else:
                    agg_plan[pname] = {"value_eur": val}

            # Eröffnungsbilanz aggregieren — pro Position-Name über alle
            # Entities aufsummieren. Nur in der Januar-Datei pro Jahr
            # tatsächlich befüllt (siehe build_dashboard._OPENING_BS_MAP);
            # in Folgemonaten ist opening_bs leer und liefert nichts.
            for pname, raw in (per.get("opening_bs") or {}).items():
                val = float(raw or 0.0)
                if eliminate and _position_is_ilv_by_name(pname, tenant):
                    resid["opening_bs"] += _credit_signed(val, None, pname, tenant)
                    val = 0.0
                agg_opening_bs[pname] = agg_opening_bs.get(pname, 0.0) + val

        if diff_guv_name:
            agg_positions[diff_guv_name] = {
                "value_eur": resid["guv"],
                "sign": "credit",
                "accounts": [],
            }
            if agg_plan:
                agg_plan[diff_guv_name] = {"value_eur": resid["plan_guv"]}
        if diff_bs_name:
            agg_positions[diff_bs_name] = {
                "value_eur": resid["bs"],
                "sign": "credit",
                "accounts": [],
            }
            if agg_plan:
                agg_plan[diff_bs_name] = {"value_eur": resid["plan_bs"]}
            if agg_opening_bs:
                agg_opening_bs[diff_bs_name] = resid["opening_bs"]

        # Summary nur aus GuV-Positionen (Bilanz-Positionen werden im
        # selben positions-Dict gehalten, dürfen aber nicht in den Ertrags-/
        # Aufwands-Summen landen — siehe position_mapper.apply_mapping).
        total_ertrag = 0.0
        total_aufwand = 0.0
        for pname, pdata in agg_positions.items():
            if pname in bs_names:
                continue
            val = pdata["value_eur"]
            sign = pdata.get("sign")
            if sign == "credit":
                total_ertrag += val
            elif sign == "debit":
                total_aufwand += val

        grp_period = {
            "meta": {
                "entity": grp_id,
                "period": period_key,
                "year": min(years) if years else None,
                "month": min(months) if months else None,
                "is_forecast": is_forecast,
                "has_plan_delta": has_plan_delta,
                "consolidation": {
                    "root_entity": cons.get("root_entity"),
                    "eliminate_intercompany": eliminate,
                    "source_entities": entity_ids,
                },
                "source_files": sorted(source_files),
            },
            "summary": {
                "total_ertraege_eur": round(total_ertrag, 2),
                "total_aufwendungen_eur": round(total_aufwand, 2),
                "ebitda_eur": round(total_ertrag - total_aufwand, 2),
            },
            "positions": {
                pname: {
                    "value_eur": round(pdata["value_eur"], 2),
                    "sign": pdata.get("sign"),
                    "accounts": pdata.get("accounts") or [],
                }
                for pname, pdata in agg_positions.items()
            },
            "unmapped_accounts": [],
            "opening_bs": {pname: round(val, 2) for pname, val in agg_opening_bs.items()},
        }
        if agg_plan:
            grp_period["plan_positions"] = {
                pname: {"value_eur": round(pdata["value_eur"], 2)}
                for pname, pdata in agg_plan.items()
            }

        grp_results[period_key] = grp_period

    entities_guv[grp_id] = grp_results
    return entities_guv


def _position_name_by_id(positions: list, pos_id: str | None) -> str | None:
    if not pos_id:
        return None
    for p in positions:
        if p.get("id") == pos_id:
            return p.get("name")
    raise ValueError(f"consolidation.difference_positions: Position {pos_id!r} nicht deklariert")


def _credit_signed(val: float, sign: str | None, pos_name: str, tenant: TenantConfig) -> float:
    """Wert im Haben-Saldo: Erträge/Verbindlichkeiten positiv, Aufwand/Forderungen negativ."""
    if sign is None:
        for p in [*tenant.guv_positions, *tenant.balance_sheet_positions]:
            if p.get("name") == pos_name:
                sign = p.get("sign")
                break
    return val if sign == "credit" else -val


def _position_is_ilv_by_name(pos_name: str, tenant: TenantConfig) -> bool:
    """Prüft, ob eine GuV- oder BS-Position als Intercompany eliminiert wird.

    GuV-Pfad: Position-Name → id über ``tenant.guv_positions`` auflösen,
    ``ilv``-Präfix der id prüfen.

    BS-Pfad: ``tenant.balance_sheet_positions`` durchsuchen. id-Präfixe
    ``ilv`` und ``verbVerbUnt`` (Verbindlichkeiten verbundene Unternehmen)
    gelten als Intercompany. Beide Seiten zu eliminieren ist für die
    CF-Konzernsicht entscheidend: würde nur die Asset-Seite (ilvForderungen)
    zu 0 gesetzt, bliebe der Liability-Δ (verbVerbUnt) im FinCF erhalten und
    die Asymmetrie zwischen Mutter-Forderung und Tochter-Verbindlichkeit
    würde als Phantom-Drift in „Abweichung zur Kasse" landen.

    Fallback (Name-Heuristik) ist deaktiviert — alle eliminierten Positionen
    müssen explizit in ``tenant.guv_positions`` oder
    ``tenant.balance_sheet_positions`` mit passender id deklariert sein.
    """
    for p in tenant.guv_positions:
        if p.get("name") == pos_name:
            return _is_ilv_position_id(p.get("id", ""))
    for p in tenant.balance_sheet_positions:
        if p.get("name") == pos_name:
            pid = (p.get("id") or "").lower()
            # Intercompany-BS-Konvention: Positions mit id-Präfixen "ilv",
            # "verbverbunt" oder "darlehenanvu" werden bei eliminate_intercompany
            # auf 0 gesetzt. Beide Asset- und Liability-Seiten müssen abgedeckt
            # sein, sonst entstehen Bilanz-Asymmetrien (z. B. HOL-Forderung
            # an OPC ohne Pendant zur OPC-Verbindlichkeit an HOL).
            return (
                pid.startswith("ilv")
                or pid.startswith("verbverbunt")
                or pid.startswith("darlehenanvu")
            )
    return False
