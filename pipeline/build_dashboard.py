"""
build_dashboard.py
------------------
Liest alle Pipeline-Outputs (GuV, Personnel) und erzeugt
eine selbstständige HTML-Dashboard-Datei.

Output-Pfad: per ``--out`` oder Default
``$REPORTING_OUT/<tenant>/<entity>/index.html`` (Default ``REPORTING_OUT``
ist ``_out/`` im Repo).

Features:
  - Tenant-CI (Farben via tenant.branding — Phase 4)
  - Multi-Year Tabs (2024, 2025, 2026, ...)
  - YoY-Vergleich (toggle)
  - GKV / UKV Toggle (Gesamtkosten- vs. Umsatzkostenverfahren)
  - Indirekte Cash-Flow-Rechnung
  - Bilanzübersicht
  - KPI-Cards

Verwendung:
    python pipeline/build_dashboard.py --tenant demo-gmbh --entity DEMO
    python pipeline/build_dashboard.py --tenant demo-gmbh --entity DEMO \
        --out _out/demo/DEMO/index.html
"""

import argparse
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).parent.parent

# Projekt-Root in sys.path für `pipeline.*`-Import (wenn Script direkt aufgerufen)
sys.path.insert(0, str(BASE_DIR))
from pipeline._paths import output as _output  # noqa: E402
from pipeline.position_mapper import _account_in_range  # noqa: E402
from pipeline.tenant_config import TenantConfigError, load_tenant  # noqa: E402
from pipeline.ukv_splits import (  # noqa: E402
    apply_cost_center_split,
    apply_position_split,
    distribute,
    split_key,
)


def _prescan_tenant_flags(argv: list[str]) -> None:
    """
    Greift `--tenant=<id>` / `--entity=<id>` / `--variant=<name>` aus argv ab
    und setzt die entsprechenden env vars — damit `load_tenant()` am
    Modul-Import den richtigen Mandanten (und ggf. das Variant-Overlay) lädt
    (Phase 7: Multi-Tenant-Builds im selben Worker-Prozess, per Orchestrator
    iteriert).
    """
    for i, tok in enumerate(argv):
        for flag, env in (
            ("--tenant", "TENANT_ID"),
            ("--entity", "TENANT_ENTITY"),
            ("--variant", "REPORTING_VARIANT"),
        ):
            if tok == flag and i + 1 < len(argv):
                os.environ[env] = argv[i + 1]
            elif tok.startswith(flag + "="):
                os.environ[env] = tok.split("=", 1)[1]


_prescan_tenant_flags(sys.argv[1:])

try:
    TENANT = load_tenant()
    ENTITY = TENANT.resolve_entity_id()
except TenantConfigError as _e:
    raise SystemExit(f"❌ tenant.json: {_e}")

GUV_DIR = _output().guv_dir(TENANT.tenant_id, ENTITY)
PERSONNEL_DIR = _output().personnel_dir(TENANT.tenant_id)


def _resolve_favicon() -> Path:
    """Favicon-Datei des Tenants — oder globaler Fallback.

    Reihenfolge (Pfade je Layout via ``pipeline._paths``):
      1. ``<tenant-config>/<branding.favicon_url>`` (aus tenant.json)
      2. ``<tenant-config>/favicon.png`` (Konvention, auch ohne Config)
      3. ``BASE_DIR/dashboard/favicon.png`` — globaler Default (Single-
         Source-of-Truth, sowohl im Container via Dockerfile-COPY als auch
         lokal als Repo-Datei).
    """
    from pipeline._paths import tenant_config_file

    fav_name = ((TENANT.branding or {}).get("favicon_url") or "").strip()
    if fav_name:
        cand = tenant_config_file(TENANT.tenant_id, fav_name)
        if cand.exists():
            return cand
    legacy_per_tenant = tenant_config_file(TENANT.tenant_id, "favicon.png")
    if legacy_per_tenant.exists():
        return legacy_per_tenant
    return BASE_DIR / "dashboard" / "favicon.png"


FAVICON_PATH = _resolve_favicon()
# Statisches Frontend (für alle Mandanten gleich), wird neben dashboard.json kopiert.
APP_DIR = BASE_DIR / "dashboard" / "app"

# UKV-Bucket-Strukturen aus tenant.json (ab Phase 2). Reihenfolge & Keys kommen
# damit aus `ukv_buckets.buckets[]`; die fünf `kind`-Slots (cogs/gad/sal/ops/dev)
# werden unten auf die Dashboard-Sektionen verdrahtet (bis Phase 4 das HTML
# vollständig datengetrieben rendert).
BUCKET_KEYS = tuple(TENANT.bucket_ids())
BUCKET_LABELS = TENANT.bucket_labels()
COST_CENTER_MAPPING = TENANT.cost_center_to_bucket()  # {ks_id: bucket_id}
UKV_POSITION_BUCKETS = TENANT.position_to_bucket()  # {pos_id: bucket_id}
UKV_POSITION_ORDER = TENANT.ukv_position_order()  # [pos_id, …]
UKV_POSITION_LABELS = TENANT.ukv_position_labels()  # {pos_id: display-name}

# Position-Splits: eine GuV-Position gewichtet auf mehrere Buckets (z.B. core:
# Raumkosten nach Flächenschlüssel). Je (Position, Bucket) wird ein synthetischer
# Row-Key `<pos>__<bucket>` materialisiert, den die UKV-Renderlogik wie eine
# normale Sachkosten-Position liest. Der Parent-Key (`raumkosten`) bleibt für die
# GuV-Hauptansicht erhalten, taucht aber in keinem Bucket auf.
UKV_POSITION_SPLITS = TENANT.position_splits()  # [{position, shares, fixed_eur, label}, …]

# Kostenstellen-Splits: Personalkosten einer KSt gewichtet auf mehrere Buckets.
# Nötig, weil die Kostenstelle (Personio-Abteilung) nicht deckungsgleich ist mit
# der Funktion nach § 255 Abs. 2 HGB — ein Entwickler kann anteilig in der
# Fertigung arbeiten. Row-Keys: `personal_<ks>__<bucket>`.
UKV_COST_CENTER_SPLITS = TENANT.cost_center_splits()  # [{cost_center, shares, note}, …]
# {ks: {bucket: share}} — Renderer entscheidet damit, ob eine KSt 1:1 oder
# anteilig unter den Buckets erscheint.
UKV_CC_SPLIT_MAP = {s["cost_center"]: (s.get("shares") or {}) for s in UKV_COST_CENTER_SPLITS}

# Aktivierungsabzug (echte UKV): Bestandsveränderung + aktivierte Eigenleistungen
# mindern die Herstellungskosten der abgesetzten Leistungen.
UKV_INVENTORY_OFFSET = TENANT.inventory_offset()  # [{bucket, positions[], hidden?}, …]

# Normalzuschlagskalkulation: COGS = MEK × (1 + Σ Zuschlagssätze). Die Ist-Kosten
# des Fertigungspools landen im variance_bucket, dem die verrechneten
# Gemeinkosten gutgeschrieben werden → Über-/Unterdeckung wird sichtbar.
UKV_STD_COSTING = TENANT.standard_costing()

# Split-Arithmetik lebt in pipeline.ukv_splits (tenant-frei, unit-testbar).
_split_key = split_key

# Material-Positionen tenant-getrieben: alle guv_positions mit id-Präfix "material".
# Ein Mandant kann Material in mehrere Positionen splitten (z. B. materialSerie +
# materialPrototyping) oder eine einzelne führen (materialaufwand). Row-Key == Position-ID;
# Label == guv_positions[].name. Reihenfolge = Reihenfolge in tenant.json.
MATERIAL_POSITIONS = [p for p in TENANT.guv_positions if p["id"].startswith("material")]
MATERIAL_KEYS = [p["id"] for p in MATERIAL_POSITIONS]
MATERIAL_LABELS = {p["id"]: p["name"] for p in MATERIAL_POSITIONS}


def _bucket_by_kind(kind: str) -> str:
    """Ersten Bucket mit passendem `kind` liefern; '' wenn nicht vorhanden."""
    for b in TENANT.ukv_buckets.get("buckets", []):
        if b.get("kind") == kind:
            return b["id"]
    return ""


_BKT_COGS = _bucket_by_kind("cogs")
_BKT_GAD = _bucket_by_kind("gad")
_BKT_SAL = _bucket_by_kind("sal")
_BKT_OPS = _bucket_by_kind("ops")
_BKT_DEV = _bucket_by_kind("dev")


# ─── Daten einlesen ──────────────────────────────────────────────────────────


def load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ─── Bilanz: Positionen → feste Dashboard-Plätze ────────────────────────────
#
# Das Bilanz-Dashboard hat eine feste Zeilenstruktur (renderBS). Welche
# Position aus tenant.json auf welchen Platz gehört, bestimmt ihre `id` —
# der Anzeigename ist frei. Pipeline-Ausgaben (data/guv/*.json) führen
# Positionen unter ihrem Namen; deshalb sammeln wir je Platz alle Namen, die
# im Mandanten (inkl. legacy_overrides) für diese ID vorkommen, und summieren
# sie. Mehrere Namen je Platz entstehen, wenn ein Schema über die Zeit oder je
# Gesellschaft anders benannt ist; GRP aggregiert dann über alle Varianten.
_BS_SLOT_BY_ID = {
    "kasse": "bsKasse",
    "fordLL": "bsFordLL",
    "ilvForderungen": "bsIlvForderungen",
    "vorraete": "bsVorraete",
    "unfertigeLstg": "bsUnfertigeLstg",
    "anlage": "bsAnlage",
    "finanzanlagen": "bsFinanzanlagen",
    "eigenkapital": "bsEigenkapital",
    "rueckst": "bsRueckst",
    "verbLL": "bsVerbLL",
    "darlehen": "bsDarlehen",
    "verbVerbUnt": "bsVerbVerbUnt",
    "darlehenAnVU": "bsDarlehenAnVU",
    "vorsteuer": "bsVorsteuer",
    "ust": "bsUSt",
    "lohnVerb": "bsLohnVerb",
    "forschungszulage": "bsForschungszulage",
    "passRAP": "bsPassRAP",
    "sonstUV": "bsSonstUV",
    "sonstVerb": "bsSonstVerb",
    "konsDiffIc": "bsKonsDiff",
}
# Positionen, die die Pipeline selbst erzeugt (Konsolidierung), unabhängig
# davon, ob der Mandant sie in tenant.json deklariert.
_BS_BUILTIN_NAMES = {"Konsolidierungsdifferenz Intercompany": "bsKonsDiff"}


def _bs_names_by_slot() -> dict[str, list[str]]:
    names: dict[str, list[str]] = {}
    lists = [TENANT.balance_sheet_positions] + [
        o.get("balance_sheet_positions") or [] for o in (TENANT.legacy_overrides or [])
    ]
    unknown = set()
    for positions in lists:
        for pos in positions:
            slot = _BS_SLOT_BY_ID.get(pos.get("id"))
            if slot is None:
                unknown.add(pos.get("id"))
                continue
            bucket = names.setdefault(slot, [])
            if pos.get("name") not in bucket:
                bucket.append(pos.get("name"))
    for name, slot in _BS_BUILTIN_NAMES.items():
        bucket = names.setdefault(slot, [])
        if name not in bucket:
            bucket.append(name)
    if unknown:
        print(
            f"⚠  Bilanzpositionen ohne Dashboard-Platz (ID unbekannt): {', '.join(sorted(unknown))}"
            f" — erlaubt sind: {', '.join(_BS_SLOT_BY_ID)}"
        )
    return names


_BS_NAMES = _bs_names_by_slot()
# Positionsname → Dashboard-Platz (für opening_bs)
_OPENING_BS_MAP = {name: slot for slot, ns in _BS_NAMES.items() for name in ns}


def _ukv_cost_centers() -> list[str]:
    """Alle UKV-relevanten Kostenstellen — 1:1 gemappte und gesplittete.

    `_validate` stellt sicher, dass keine KSt in beiden Listen steht; die
    Reihenfolge ist stabil (Mapping zuerst), damit Row-Keys reproduzierbar sind.
    """
    return list(COST_CENTER_MAPPING.keys()) + [
        ks for ks in UKV_CC_SPLIT_MAP if ks not in COST_CENTER_MAPPING
    ]


def _aggregate_buckets(get_pex) -> dict:
    """
    Aggregiert Kostenstellen-PEX in UKV-Buckets gemäß `cost_center_mapping`
    (1:1) und `cost_center_splits` (anteilig).
    `get_pex(code)` liefert den Monats-EUR-Wert für eine Kostenstelle.

    Σ über alle Buckets == Σ Personalkosten aller gemappten KSt — die
    Split-Arithmetik legt den Rundungsrest auf den größten Anteil, damit die
    GKV↔UKV-Invariante centgenau hält.

    Gibt Dict mit den Bucket-Keys aus tenant.json zurück (auch leere Buckets).
    """
    buckets: dict = {b: 0.0 for b in BUCKET_KEYS}
    for ks, bucket in COST_CENTER_MAPPING.items():
        if bucket in buckets:
            buckets[bucket] = round(buckets[bucket] + (get_pex(ks) or 0.0), 2)
    for ks, shares in UKV_CC_SPLIT_MAP.items():
        for bucket, amt in distribute(get_pex(ks) or 0.0, shares).items():
            if bucket in buckets:
                buckets[bucket] = round(buckets[bucket] + amt, 2)
    return buckets


def _plan_personal_per_kst(get_pex, ks_codes, plan_personal_total: float) -> dict:
    """
    Verteilt `plan_personalkosten` (Σ-Wert aus PF-File) anteilig auf KSt,
    damit der UKV-EBT-Renderer Plan-Personal pro Bucket korrekt einrechnet.

    Schlüssel: IST-Anteil pro KSt (aus pers/staff.json). Wenn IST-Σ-Personal
    = 0 (neue Entity ohne staff-Erfassung), gleichmäßig auf alle KSt verteilen.

    Gibt Dict {`plan_personal_<KSt>`: float} zurück. Bei plan_personal_total=0
    leere Werte für alle KSt.
    """
    ks_list = list(ks_codes)
    if not ks_list or abs(plan_personal_total) < 0.005:
        return {f"plan_personal_{ks}": 0.0 for ks in ks_list}
    ist_per_ks = {ks: float(get_pex(ks) or 0.0) for ks in ks_list}
    ist_total = sum(ist_per_ks.values())
    if abs(ist_total) > 0.005:
        # IST-Verteilung als Schlüssel
        return {
            f"plan_personal_{ks}": round(plan_personal_total * ist_per_ks[ks] / ist_total, 2)
            for ks in ks_list
        }
    # Fallback: gleichmäßig
    share = plan_personal_total / len(ks_list)
    return {f"plan_personal_{ks}": round(share, 2) for ks in ks_list}


def build_month_row(year_s: str, month_s: str) -> dict:
    guv = load_json(GUV_DIR / f"{year_s}_{month_s}.json")
    pers = load_json(PERSONNEL_DIR / f"{ENTITY}.json")

    def _resolve(positions_dict, ui_key, default_name):
        """Summe über alle (name, share)-Paare aus tenant.dashboard_mapping."""
        total = 0.0
        for name, share in TENANT.resolve_ui_key(ui_key, default_name):
            val = positions_dict.get(name, {}).get("value_eur", 0.0) or 0.0
            total += val * share
        return round(total, 2)

    def g(name, _ui=None):
        # _ui erlaubt tenant-spezifisches Umlabeln/Splitten; default = identity.
        if _ui:
            return _resolve(guv.get("positions", {}), _ui, name)
        return guv.get("positions", {}).get(name, {}).get("value_eur", 0.0) or 0.0

    def gAny(*names):
        """Summe über mehrere Position-Namen (Naming-Drift, z. B.
        „Verbindlichkeiten Darlehen" vs. „… & Mietkauf" vs. „… / Gesellschafter").
        Summe statt erster Treffer: Eine Einzel-Entity hat nur eine Variante,
        GRP aggregiert aber über Entities mit verschiedenen Schemata (OPB 2025
        SKR04) — „erster ≠ 0" hätte dort eine Variante verschluckt."""
        return round(sum(g(n) for n in names), 2)

    def gp(name, _ui=None):
        if _ui:
            return _resolve(guv.get("plan_positions", {}), _ui, name)
        return guv.get("plan_positions", {}).get(name, {}).get("value_eur", 0.0) or 0.0

    def p(dept):
        return pers.get(year_s, {}).get(month_s, {}).get(dept, {}).get("eur", 0.0) or 0.0

    has_plan = bool(guv.get("plan_positions"))
    is_forecast = bool(guv.get("meta", {}).get("is_forecast", False))

    row = {
        "umsatzErloese": g("Umsatzerlöse", _ui="umsatzErloese"),
        "sonstBetrieblich": g("Sonstige betriebliche Erträge", _ui="sonstBetrieblich"),
        "fremdleistungen": g("Fremdleistungen", _ui="fremdleistungen"),
        # Material: tenant-getrieben — jede guv_position mit id-Präfix "material"
        # wird als eigener Row-Key emittiert (id → Wert). Dashboard iteriert
        # MATERIAL_KEYS; damit funktionieren gesplittete Material-Positionen
        # ebenso wie eine einzelne materialaufwand-Position.
        **{pid: g(name, _ui=pid) for pid, name in MATERIAL_LABELS.items()},
        "personalkosten": g("Personalkosten", _ui="personalkosten"),
        # ── Personalkosten nach UKV-Funktionsbereich ──
        # Aggregation Kostenstelle → Bucket gemäß tenant.ukv_buckets.cost_center_mapping.
        **_aggregate_buckets(p),
        # Per-KSt-Personalkosten für den generic-UKV-Renderer, der Personal-je-KSt
        # unter dem zugehörigen Funktionsbereich-Bucket als Detailzeile ausweist.
        # Keys: `personal_<KSt>`. Legacy-Renderer ignoriert diese Keys.
        **{f"personal_{ks}": p(ks) for ks in _ukv_cost_centers()},
        # Plan-Aufteilung Personal-Σ auf KSt — wir haben keine echten Plan-pers-
        # Daten, nehmen daher die IST-KSt-Verteilung als Schlüssel und skalieren
        # plan_personalkosten entsprechend. Wenn IST-Σ Personal = 0 (z. B. neue
        # Entity ohne staff-Erfassung), gleichmäßig auf alle KSt verteilen.
        **(
            _plan_personal_per_kst(
                p, _ukv_cost_centers(), gp("Personalkosten", _ui="personalkosten")
            )
            if has_plan
            else {}
        ),
        "abschreibungen": g("Abschreibungen", _ui="abschreibungen"),
        "raumkosten": g("Raumkosten", _ui="raumkosten"),
        "werbekosten": g("Werbekosten", _ui="werbekosten"),
        "reisekosten": g("Reisekosten", _ui="reisekosten"),
        "itLizenzen": g("IT & Lizenzen", _ui="itLizenzen"),
        "beratungskosten": g("Beratungskosten", _ui="beratungskosten"),
        "buchfuehrungskosten": g("Buchführungs- und Abschlusskosten", _ui="buchfuehrungskosten"),
        "sonstigeAufwand": g("Sonstige betriebliche Aufwendungen", _ui="sonstigeAufwand"),
        "finanzergebnis": g("Finanzergebnis", _ui="finanzergebnis"),
        "_headcount": pers.get(year_s, {}).get(month_s, {}).get("active_headcount", 0),
        "_has_plan": has_plan,
        "_is_forecast": is_forecast,
        # ── Bilanzpositionen ──
        # Je Dashboard-Platz alle Positionsnamen, die der Mandant für die
        # zugehörige ID führt (siehe _bs_names_by_slot). bsKonsDiff (nur GRP)
        # ist der Rest der Intercompany-Eliminierung aus
        # multi_entity_hooks.apply_consolidation.
        **{slot: gAny(*_BS_NAMES.get(slot, [])) for slot in _BS_STOCK_KEYS},
    }

    # ── Generic-GKV: alle guv_positions indiziert per id emittieren ──
    # Der datengetriebene Renderer (dashboard_mode=generic) iteriert
    # POSITIONS_META und liest row[pos.id]. Für Tenants im Legacy-UKV-Modus
    # sind diese Extra-Keys einfach still vorhanden und werden ignoriert.
    #
    # Period-aware: build_dashboard liest pro Monat ein File. Bei
    # Tenants mit legacy_overrides verwenden ältere Perioden andere
    # Position-IDs (z. B. 2026 `umsatzA`, 2025 noch `umsatzB`). Die row muss für JEDE Periode die jeweils
    # passenden IDs enthalten — sonst sind die Werte aus 2025 unsichtbar
    # im Dashboard. Wir vereinen daher Default + alle Legacy-Override-
    # Positionen und emittieren beide ID-Sätze parallel; die jeweils nicht
    # zutreffende ID hat einfach Wert 0 (Position nicht im positions-Dict).
    _all_position_specs = list(TENANT.guv_positions)
    for _ov in TENANT.legacy_overrides or []:
        for _ov_p in _ov.get("guv_positions") or []:
            _all_position_specs.append(_ov_p)
    _seen_ids: set = set()
    for _p in _all_position_specs:
        _pid = _p["id"]
        if _pid in _seen_ids:
            continue
        _seen_ids.add(_pid)
        _name = _p.get("name") or _pid
        if _pid not in row:
            row[_pid] = g(_name)
        if has_plan:
            _plan_key = f"plan_{_pid}"
            if _plan_key not in row:
                row[_plan_key] = gp(_name)

    # ── Revenue-Types accounts-Variante: pro Type Σ über die definierten
    # SKR-Konten aus den `category=revenue`-Positionen. amount_eur in der
    # Pipeline-Output ist bereits sign-bereinigt (positiv für credit), also
    # einfach addieren. share-Variante wird JS-seitig aus den Position-
    # Werten berechnet, dafür ist hier nichts zu tun.
    _acct_revtypes = [rt for rt in (TENANT.revenue_types or []) if rt.get("accounts")]
    if _acct_revtypes:
        _rev_pos_names = [
            p["name"] for p in TENANT.guv_positions_categorized() if p["category"] == "revenue"
        ]
        # Ist und Plan getrennt: eine Normalkalkulation mit `base_key` =
        # revtype_<id> braucht auch den Plan-Wert, sonst wären die Plan-COGS
        # null und die Plan-Bruttomarge stünde bei 100 %.
        _flat: list[tuple[str, float]] = []
        for _name in _rev_pos_names:
            for _a in guv.get("positions", {}).get(_name, {}).get("accounts", []):
                _flat.append((_a["nr"], _a.get("amount_eur") or 0.0))
        for _rt in _acct_revtypes:
            _ranges = _rt["accounts"]
            _s = sum(v for nr, v in _flat if any(_account_in_range(nr, r) for r in _ranges))
            row[f"revtype_{_rt['id']}"] = round(_s, 2)

        # Plan-Umsatzarten: Plan-Positionen kommen positionsweise, ohne
        # Konten-Detail — deshalb den Plan-Umsatz über den Ist-Mix der Periode
        # verteilen (gleiche Konvention wie `_plan_personal_per_kst`). Ohne das
        # wären die Plan-COGS einer Normalkalkulation null und die
        # Plan-Bruttomarge stünde bei 100 %.
        if has_plan:
            _plan_rev_total = sum(gp(_n) for _n in _rev_pos_names)
            _ist_by_rt = {rt["id"]: row.get(f"revtype_{rt['id']}", 0.0) for rt in _acct_revtypes}
            _ist_sum = sum(_ist_by_rt.values())
            for _rt in _acct_revtypes:
                if abs(_ist_sum) > 0.005:
                    _v = _plan_rev_total * _ist_by_rt[_rt["id"]] / _ist_sum
                else:
                    _v = _plan_rev_total / len(_acct_revtypes)
                row[f"plan_revtype_{_rt['id']}"] = round(_v, 2)

    if has_plan:
        row.update(
            {
                "plan_umsatzErloese": gp("Umsatzerlöse", _ui="umsatzErloese"),
                "plan_sonstBetrieblich": gp(
                    "Sonstige betriebliche Erträge", _ui="sonstBetrieblich"
                ),
                "plan_fremdleistungen": gp("Fremdleistungen", _ui="fremdleistungen"),
                **{f"plan_{pid}": gp(name, _ui=pid) for pid, name in MATERIAL_LABELS.items()},
                "plan_personalkosten": gp("Personalkosten", _ui="personalkosten"),
                "plan_abschreibungen": gp("Abschreibungen", _ui="abschreibungen"),
                "plan_raumkosten": gp("Raumkosten", _ui="raumkosten"),
                "plan_werbekosten": gp("Werbekosten", _ui="werbekosten"),
                "plan_reisekosten": gp("Reisekosten", _ui="reisekosten"),
                "plan_itLizenzen": gp("IT & Lizenzen", _ui="itLizenzen"),
                "plan_beratungskosten": gp("Beratungskosten", _ui="beratungskosten"),
                "plan_buchfuehrungskosten": gp(
                    "Buchführungs- und Abschlusskosten", _ui="buchfuehrungskosten"
                ),
                "plan_sonstigeAufwand": gp(
                    "Sonstige betriebliche Aufwendungen", _ui="sonstigeAufwand"
                ),
                "plan_finanzergebnis": gp("Finanzergebnis", _ui="finanzergebnis"),
            }
        )
        # Personalkosten-Funktionsbereiche proportional zum Ist-Split auf Plan anwenden
        plan_pk = gp("Personalkosten")
        ist_pk = row["personalkosten"]
        dept_keys = list(BUCKET_KEYS)
        for dk in dept_keys:
            if ist_pk != 0:
                anteil = row.get(dk, 0.0) / ist_pk
                row["plan_" + dk] = round(plan_pk * anteil, 2)
            else:
                row["plan_" + dk] = round(plan_pk / len(dept_keys), 2)

    # ── UKV Position-Splits materialisieren ──────────────────────────────
    # Je gesplittete Position (z.B. raumkosten) einen synthetischen Row-Key
    # `<pos>__<bucket>` je Bucket schreiben — für Ist und (falls vorhanden)
    # Plan. base = position − Σ fixed_eur; bucket = base×share (+ fixed_eur[bkt]).
    # Σ über alle Buckets == Parent-Position (da Σ shares = 1) → reconciled.
    for _split in UKV_POSITION_SPLITS:
        apply_position_split(row, _split, has_plan)

    # ── UKV Kostenstellen-Splits materialisieren ─────────────────────────
    # Analog zu den Position-Splits, aber auf `personal_<ks>`. Der
    # ungesplittete Parent-Key bleibt stehen (GKV-Sicht + Konsistenz-Check).
    for _cc_split in UKV_COST_CENTER_SPLITS:
        apply_cost_center_split(row, _cc_split, has_plan)

    # ── Normalzuschläge auf die Materialeinzelkosten ─────────────────────
    # Je Zuschlagssatz ein Row-Key `sc_<id>`; die Summe als `sc_relief` (mit
    # umgekehrtem Vorzeichen im Abweichungs-Bucket). Basis ist die Produkt-MEK
    # = base_position × base_share.
    for _prefix in ("", "plan_"):
        if _prefix == "plan_" and not has_plan:
            continue
        # Entlastung je Zielbucket über ALLE Kalkulationsblöcke hinweg
        # aufsummieren — mehrere Blöcke dürfen denselben Ist-Pool entlasten.
        _by_target: dict = {}
        for _blk in UKV_STD_COSTING:
            # Bemessungsgrundlage: roher Row-Key (`base_key`, z. B. eine
            # Umsatzart) oder GuV-Position. Auf den Umsatz bezogen ist die
            # Bruttomarge per Konstruktion konstant — Zweck der Übung.
            _bkey = _blk.get("base_key") or _blk.get("base_position")
            _base = (row.get(f"{_prefix}{_bkey}", 0.0) or 0.0) * float(_blk.get("base_share", 1.0))
            _bid = _blk["id"]
            row[f"{_prefix}sc_base__{_bid}"] = round(_base, 2)
            # `of` erlaubt Kaskaden: MEK als Quote vom Umsatz, MGK/HEK/HGK
            # dann als Zuschlag auf die so ermittelte MEK.
            _vals: dict = {"base": _base}
            for _s in _blk["surcharges"]:
                _v = round(_vals.get(_s.get("of") or "base", 0.0) * float(_s["rate"]), 2)
                _vals[_s["id"]] = _v
                row[f"{_prefix}sc_{_bid}__{_s['id']}"] = _v
                _t = _s.get("variance_bucket") or _blk.get("variance_bucket")
                _by_target[_t] = round(_by_target.get(_t, 0.0) + _v, 2)
        for _t, _v in _by_target.items():
            row[f"{_prefix}sc_relief__{_t}"] = _v

    return row


def sum_rows(rows: list) -> dict:
    if not rows:
        return {}
    total = {}
    for row in rows:
        for k, v in row.items():
            if k.startswith("_"):
                total[k] = v
            else:
                total[k] = round(total.get(k, 0.0) + (v or 0.0), 2)
    return total


_BS_STOCK_KEYS = [
    "bsKasse",
    "bsFordLL",
    "bsIlvForderungen",
    "bsVorraete",
    "bsUnfertigeLstg",
    "bsAnlage",
    "bsFinanzanlagen",
    "bsEigenkapital",
    "bsRueckst",
    "bsVerbLL",
    "bsDarlehen",
    "bsVerbVerbUnt",
    "bsDarlehenAnVU",
    "bsVorsteuer",
    "bsUSt",
    "bsLohnVerb",
    "bsForschungszulage",
    "bsPassRAP",
    "bsSonstUV",
    "bsSonstVerb",
    "bsKonsDiff",
]


def build_all_data() -> dict:
    if not GUV_DIR.exists():
        return {}

    months_by_year: dict = {}
    for f in sorted(GUV_DIR.glob("*.json")):
        try:
            year_s, month_s = f.stem.split("_")
        except ValueError:
            continue
        row = build_month_row(year_s, month_s)
        months_by_year.setdefault(year_s, {})[month_s] = row

    # ── BS-Deltas (monatliche Veränderung, für indirekte CF-Rechnung) ────
    for year_s, month_dict in months_by_year.items():
        # Eröffnungsbilanz aus dem Januar-JSON. Das Mapping enthält Aliase
        # für historische Naming-Varianten (z. B. "Anlagvermögen" Tippfehler,
        # "Verbindlichkeiten Darlehen / Gesellschafter" SKR04-Variante).
        # Aliase werden summiert (wie gAny in build_month_row): Eine Einzel-
        # Entity hat nur eine Variante, GRP aggregiert Entities mit
        # verschiedenen Schemata und braucht alle.
        jan_json = load_json(GUV_DIR / f"{year_s}_01.json")
        opening_bs_raw = jan_json.get("opening_bs", {})
        prev: dict = {sk: 0.0 for sk in _BS_STOCK_KEYS}
        for src_name, dash_key in _OPENING_BS_MAP.items():
            prev[dash_key] = round(prev[dash_key] + (opening_bs_raw.get(src_name, 0.0) or 0.0), 2)

        for m in sorted(month_dict.keys()):
            row = month_dict[m]
            for k in _BS_STOCK_KEYS:
                row[k + "_d"] = round(row.get(k, 0.0) - prev.get(k, 0.0), 2)
            prev = row

    # YTD annual sums (P&L flows additive; BS = last month)
    annual = {}
    for yr, month_dict in months_by_year.items():
        annual[yr] = sum_rows(list(month_dict.values()))
        if month_dict:
            last_m = sorted(month_dict.keys())[-1]
            for k in _BS_STOCK_KEYS:
                annual[yr][k] = month_dict[last_m].get(k, 0.0)

    return {"months": months_by_year, "annual": annual}


# ─── HTML-Generierung ───────────────────────────────────────────────────────


def generate_html(data: dict, out_path: Path):
    years = sorted(data.get("months", {}).keys())
    if not years:
        # Hard-Failure: ohne Daten würden wir entweder gar kein HTML schreiben
        # oder ein leeres Skelett (je nach Renderer-Version). Der Orchestrator
        # muss das als Build-Failure sehen, sonst landet ein silent-broken
        # Dashboard im Caddy-Static-Mount.
        print("❌ Keine Daten gefunden — wahrscheinlich ist pipeline.run vorher gescheitert.")
        sys.exit(1)

    # ── Bucket-Labels + reverse-mapping (KSt-Codes je Bucket) aus tenant.json ──
    # Damit Section-Header und "Personal XYZ"-Zeilen dem im Admin-UI gesetzten
    # Mapping folgen (statt hart "PRD/ADM/SAL/OPS/RND+ENG").
    bl = BUCKET_LABELS
    _codes_by_bucket: dict = {b: [] for b in BUCKET_KEYS}
    for _ks in sorted(COST_CENTER_MAPPING.keys()):
        _bkt = COST_CENTER_MAPPING[_ks]
        if _bkt in _codes_by_bucket:
            _codes_by_bucket[_bkt].append(_ks)

    def _codes(b: str) -> str:
        return " + ".join(_codes_by_bucket[b]) if _codes_by_bucket.get(b) else "—"

    # Pro UKV-Sektion (COGS/GAD/SAL/OPS/DEV) den zugehörigen Bucket aus tenant.json
    # ziehen. Welcher Bucket welche Section füllt, entscheidet `kind`.
    lbl_cogs, codes_cogs = bl.get(_BKT_COGS, ""), _codes(_BKT_COGS)
    lbl_gad, codes_gad = bl.get(_BKT_GAD, ""), _codes(_BKT_GAD)
    lbl_sal, codes_sal = bl.get(_BKT_SAL, ""), _codes(_BKT_SAL)
    lbl_ops, codes_ops = bl.get(_BKT_OPS, ""), _codes(_BKT_OPS)
    lbl_prd, codes_prd = bl.get(_BKT_DEV, ""), _codes(_BKT_DEV)

    # Bucket-IDs für JS-Lookups (row-Keys aus _aggregate_buckets + UKV_SACH-Schlüssel).
    # Mandanten dürfen die IDs frei wählen (z. B. pexOPS/pexPRD oder pexOps/pexDev) —
    # deshalb hier aus dem per-kind-Mapping, nicht mehr hart im JS-Template.
    # Fallback "__none__": nicht-existierender Key → Lookup liefert sauber 0,
    # statt versehentlich auf einen anderen Bucket zu treffen.
    bkt_cogs = _BKT_COGS or "__none__"
    bkt_gad = _BKT_GAD or "__none__"
    bkt_sal = _BKT_SAL or "__none__"
    bkt_ops = _BKT_OPS or "__none__"
    bkt_dev = _BKT_DEV or "__none__"

    # ── UKV-Sachkosten-Mapping (position → bucket) aus tenant.ukv_buckets ──
    # Dashboard rendert die UKV-Sachkostenzeilen dynamisch aus diesem Mapping.
    _ukv_sach: dict = {b: [] for b in BUCKET_KEYS}
    for pos in UKV_POSITION_ORDER:
        bkt = UKV_POSITION_BUCKETS.get(pos)
        if bkt in _ukv_sach:
            _ukv_sach[bkt].append(pos)
    # Position-Splits: je Bucket den synthetischen Split-Key als eigene
    # Sachkostenzeile einhängen (Row-Werte kommen aus build_month_row).
    _ukv_pos_labels = dict(UKV_POSITION_LABELS)
    for _split in UKV_POSITION_SPLITS:
        _pos = _split["position"]
        _label = _split.get("label") or UKV_POSITION_LABELS.get(_pos) or _pos
        for _bkt in _split.get("shares") or {}:
            if _bkt in _ukv_sach:
                _skey = _split_key(_pos, _bkt)
                _ukv_sach[_bkt].append(_skey)
                _ukv_pos_labels[_skey] = _label

    # ── Metadaten für den generic-UKV-Renderer ────────────────────────
    # UKV_BUCKETS: geordnete Liste der in tenant.ukv_buckets.buckets[] definierten
    # Buckets (id, label, kind). Reihenfolge bestimmt die Darstellung.
    # UKV_KST_MAPPING: Kostenstelle → Bucket-ID (= cost_center_mapping).
    # KST_LABELS: KSt-ID → Anzeige-Label aus tenant.cost_centers.
    # {ks: {bucket: share}} — der Renderer hängt eine gesplittete KSt unter
    # JEDEN beteiligten Bucket und liest dort `personal_<ks>__<bucket>`.

    # ── Branding + Features aus tenant.json ───────────────────────────
    # Farben: primary = Akzent (Links, Highlights), secondary = Header-Bg.
    # Fallback-Farben, wenn tenant.json nichts setzt.
    _brand = TENANT.branding or {}
    primary_color = _brand.get("primary_color") or "#fc5424"
    secondary_color = _brand.get("secondary_color") or "#011a27"
    # Titel-HTML: optional `company_name_html` erlaubt Brand-Styling (<span class="accent">fi</span>Sens).
    # Ohne Override: plain-escaped company_name — keine Style-Spielerei.
    import html as _html

    company_title = _html.escape(TENANT.company_name)
    company_h1 = _brand.get("company_name_html") or company_title

    # JS-seitige Feature-Flags — steuern optionale Dashboard-Bereiche (Forschungszulage,
    # Plan-Comparison, Forecast etc.) ohne Sonderlogik aus Datenpräsenz.

    # ── Generic-Renderer: Positionsmetadaten fürs JS ──────────────────
    # Ein Array von {id, name, category, ilv}-Dicts in GuV-Reihenfolge.
    # Der Generic-Renderer gruppiert das JS-seitig in Sektionen (revenue →
    # ilv_revenue → cogs → personnel → opex → ilv_expense → depreciation → financial).
    #
    # Für period-aware Mandanten (z. B. 2025 vs. 2026 unterschiedliche
    # Konten + IDs) müssen auch alle legacy_overrides-IDs hier auftauchen,
    # damit JS-Aggregationen (revK-Filter, CF-Formel) für historische Perioden
    # korrekt arbeiten. Reihenfolge: erst Default, dann alle Legacy-Overrides
    # (deduplicated by id) — die Default-Position-Reihenfolge bleibt erhalten,
    # Legacy-only-IDs werden hinten angehängt.
    _meta_default = TENANT.guv_positions_categorized()
    _meta_seen_ids = {p["id"] for p in _meta_default}
    _meta_extra = []
    for _ov in TENANT.legacy_overrides or []:
        for _ov_p in _ov.get("guv_positions") or []:
            if _ov_p.get("id") and _ov_p["id"] not in _meta_seen_ids:
                _meta_seen_ids.add(_ov_p["id"])
                _meta_extra.append(
                    {
                        "id": _ov_p["id"],
                        "name": _ov_p.get("name") or _ov_p["id"],
                        "category": _ov_p.get("category", "opex"),
                        "sign": _ov_p.get("sign", "debit"),
                    }
                )
    # Sub-Breakdown der Umsatzerlöse nach Umsatzart. Zwei Modi (siehe
    # tenant-schema.md §revenue_types): accounts-basiert (Konten-Sub-Mapping)
    # oder share-basiert (fixe Annahme, weil die Buchhaltung keine Spurung
    # nach Umsatzart kennt). Der Renderer entscheidet anhand des Modus
    # (`share` vs. `accounts`-Feld), wie eine Zeile berechnet wird.
    DASHBOARD_MODE = TENANT.dashboard_mode or "ukv_legacy"
    # UKV-Verfügbarkeit ist orthogonal zum Dashboard-Mode: auch `generic`-
    # Tenants können UKV haben, sobald `ukv_buckets.position_mapping` gepflegt
    # ist. Der Toggle wird JS-seitig nur eingeblendet, wenn echte Mappings da
    # sind — sonst hätte der User einen Toggle ohne Inhalt.
    TENANT_ID_JS = TENANT.tenant_id.replace('"', "").replace("'", "")

    # ── Entity-Navigation (Multi-Entity-Tenants) ──────────────────────
    # Jedes per-Entity-Dashboard liegt unter …/reporting/<ENTITY>/index.html.
    # Geschwister-Links sind relativ: ../<other>/ . GRP (falls vorhanden)
    # hängen wir ans Ende; auf Single-Entity-Tenants bleibt die Nav leer.
    _entity_labels = {e["id"]: e.get("name") or e["id"] for e in TENANT.entities}
    _entity_labels.setdefault("GRP", "Gruppe (konsolidiert)")
    _all_ents = TENANT.all_entity_ids()
    if len(_all_ents) > 1:
        _pills = []
        for _eid in _all_ents:
            _lbl = _html.escape(_entity_labels.get(_eid, _eid))
            _is_active = _eid == ENTITY
            _cls = "entity-pill active" if _is_active else "entity-pill"
            if _is_active:
                _pills.append(f'<span class="{_cls}" title="{_lbl}">{_eid}</span>')
            else:
                _pills.append(f'<a class="{_cls}" href="../{_eid}/" title="{_lbl}">{_eid}</a>')
        ENTITY_NAV_HTML = (
            '<div class="entity-nav"><span class="entity-nav-label">Entity:</span>'
            + "".join(_pills)
            + "</div>"
        )
    else:
        ENTITY_NAV_HTML = ""

    # ── Vorschau-Banner (Variant-Builds) ──────────────────────────────
    # Ein Variant-Dashboard liegt unter derselben Domain wie Prod und wird mit
    # Externen geteilt. Ohne sichtbaren Hinweis wäre nicht erkennbar, dass die
    # Zahlen nach einer noch nicht freigegebenen Logik gerendert sind — der
    # Banner ist deshalb bewusst nicht wegklickbar.
    if TENANT.variant:
        # Vorschau liegt unter <entity>/_<variant>/ — Prod ist eine Ebene höher.
        _prod_href = "../"
        VARIANT_BANNER_HTML = (
            f'<div class="variant-banner">Vorschau-Build '
            f"<strong>{_html.escape(TENANT.variant)}</strong> — enthält noch nicht "
            f"freigegebene Auswertungslogik. Verbindlich ist das "
            f'<a href="{_html.escape(_prod_href)}">Produktiv-Dashboard</a>.</div>'
        )
    else:
        VARIANT_BANNER_HTML = ""

    # Footer-Metadaten: Build-Zeitstempel (lokale Server-Zeit — für Tenants
    # mit Locale de-DE im Format "22.04.2026, 11:47").
    build_time = datetime.now().strftime("%d.%m.%Y, %H:%M")

    payload = {
        "schema": 1,
        "tenant_id": TENANT.tenant_id,
        "entity": ENTITY,
        "data": {"months": data["months"], "annual": data["annual"], "years": years},
        "config": {
            "tenant_id": TENANT_ID_JS,
            "company_name": TENANT.company_name,
            "company_h1": company_h1,
            "branding": {"primary_color": primary_color, "secondary_color": secondary_color},
            "entity_nav_html": ENTITY_NAV_HTML,
            "variant_banner_html": VARIANT_BANNER_HTML,
            "build_time": build_time,
            "dashboard_mode": DASHBOARD_MODE,
            "features": TENANT.features or {},
            "positions_meta": _meta_default + _meta_extra,
            "revenue_types": TENANT.revenue_types or [],
            "material_keys": MATERIAL_KEYS,
            "material_labels": MATERIAL_LABELS,
            "ukv_available": bool(UKV_POSITION_BUCKETS),
            "ukv_sach": _ukv_sach,
            "ukv_pos_labels": _ukv_pos_labels,
            "ukv_buckets": TENANT.ukv_buckets.get("buckets", []),
            "ukv_kst_mapping": COST_CENTER_MAPPING,
            "ukv_cc_splits": UKV_CC_SPLIT_MAP,
            "ukv_inventory_offset": UKV_INVENTORY_OFFSET,
            "ukv_std_costing": UKV_STD_COSTING,
            "kst_labels": {c["id"]: c.get("label") or c["id"] for c in (TENANT.cost_centers or [])},
            "buckets": {
                "cogs": bkt_cogs,
                "gad": bkt_gad,
                "sal": bkt_sal,
                "ops": bkt_ops,
                "dev": bkt_dev,
            },
            "bucket_labels": {
                "cogs": lbl_cogs,
                "gad": lbl_gad,
                "sal": lbl_sal,
                "ops": lbl_ops,
                "prd": lbl_prd,
            },
            "bucket_codes": {
                "cogs": codes_cogs,
                "gad": codes_gad,
                "sal": codes_sal,
                "ops": codes_ops,
                "prd": codes_prd,
            },
        },
    }
    # allow_nan=False: der Browser liest das per JSON.parse, das kennt kein NaN.
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))

    out_dir = out_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "dashboard.json").write_text(raw, encoding="utf-8")
    for name in ("index.html", "app.js"):
        shutil.copyfile(APP_DIR / name, out_dir / name)
    if FAVICON_PATH.exists():
        shutil.copyfile(FAVICON_PATH, out_dir / "favicon.png")
    # Kopie im Ausgabe-Volume: Quelle der Reporting-API (GET /api/dashboard/<entity>).
    # Vorschau-Builds nicht — die liest das Frontend aus ihrem eigenen Ordner.
    if not TENANT.variant:
        api_copy = _output().dashboard_file(TENANT.tenant_id, ENTITY)
        api_copy.parent.mkdir(parents=True, exist_ok=True)
        tmp = api_copy.with_suffix(".json.tmp")
        tmp.write_text(raw, encoding="utf-8")
        tmp.replace(api_copy)
    print(f"✓ Dashboard geschrieben: {out_dir} (dashboard.json {len(raw):,} Bytes)")


def build_validation_snapshot(data: dict) -> dict:
    """
    Schreibt einen kompakten Roh-Daten-Snapshot, der dem Admin-Frontend
    erlaubt, die GKV↔UKV-Konsistenz LIVE mit dem gerade editierten Mapping
    zu prüfen — ohne Pipeline-Rerun.

    Schema bewusst klein gehalten (~20–30 KB für 36 Perioden), enthält pro
    Periode nur die für Re-Aggregation nötigen Felder:
      • personalkosten_total : `g("Personalkosten")` (GKV-Quelle)
      • personal_by_kst      : Roh-EUR pro Kostenstelle aus personnel/{ENTITY}.json
                               (Σ sollte personalkosten_total entsprechen)
      • positions            : alle Schema-Positionen aus `UKV_POSITION_LABELS`

    Der Admin aggregiert daraus selbst:
      GKV-Σ = personalkosten_total + Σ(positions)
      UKV-Σ = Σ(personal_by_kst[ks] für ks im aktuellen cost_center_mapping)
            + Σ(positions[pos]      für pos im aktuellen ukv_cost_mapping)
    """
    pers = load_json(PERSONNEL_DIR / f"{ENTITY}.json")

    # Set aller bekannten KSt-Codes aus dem aktuellen `cost_center_mapping`
    # (tenant.json). Ein neuer KSt-Code wandert automatisch mit, sobald er dort
    # eingetragen ist.
    kst_codes = sorted(COST_CENTER_MAPPING.keys())
    pos_keys = list(UKV_POSITION_LABELS.keys())

    periods = []
    for year_s in sorted(data.get("months", {})):
        for month_s in sorted(data["months"][year_s]):
            row = data["months"][year_s][month_s]
            pers_m = pers.get(year_s, {}).get(month_s, {})
            periods.append(
                {
                    "period": f"{year_s}-{month_s}",
                    "is_forecast": bool(row.get("_is_forecast")),
                    "personalkosten_total": round(float(row.get("personalkosten", 0.0) or 0.0), 2),
                    "personal_by_kst": {
                        ks: round(float(pers_m.get(ks, {}).get("eur", 0.0) or 0.0), 2)
                        for ks in kst_codes
                    },
                    "positions": {k: round(float(row.get(k, 0.0) or 0.0), 2) for k in pos_keys},
                }
            )

    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "kst_codes": kst_codes,
        "bucket_keys": list(BUCKET_KEYS),
        "position_keys": pos_keys,
        "tolerance_eur": 1.0,
        "periods": periods,
    }


def validate_revenue_type_coverage() -> list[dict]:
    """Erlöskonten, die in keinem `revenue_types`-Eintrag stehen (accounts-Modus).

    Die Umsatzart-Zeilen summieren sich dann nicht auf den Erlöse-Header — im
    Dashboard sieht man eine Differenz, aber nicht deren Ursache. Betrifft nur
    die accounts-Variante; share-basierte Tenants teilen per Definition 100 %.

    Liest die Konten-Detaillisten der `category=revenue`-Positionen aus den
    bereits erzeugten GuV-JSONs (Forecast-Perioden ausgenommen).
    """
    acct_types = [rt for rt in (TENANT.revenue_types or []) if rt.get("accounts")]
    if not acct_types:
        return []
    ranges = [r for rt in acct_types for r in rt["accounts"]]
    rev_names = [
        p["name"] for p in TENANT.guv_positions_categorized() if p["category"] == "revenue"
    ]
    missing: dict = {}
    for f in sorted(GUV_DIR.glob("*.json")):
        guv = load_json(f)
        if guv.get("meta", {}).get("is_forecast"):
            continue
        for name in rev_names:
            for a in guv.get("positions", {}).get(name, {}).get("accounts", []):
                val = a.get("amount_eur") or 0.0
                if abs(val) < 0.005:
                    continue
                nr = a["nr"]
                if any(_account_in_range(nr, r) for r in ranges):
                    continue
                e = missing.setdefault(nr, {"nr": nr, "name": a.get("name", ""), "amount_eur": 0.0})
                e["amount_eur"] = round(e["amount_eur"] + val, 2)
    return sorted(missing.values(), key=lambda e: -abs(e["amount_eur"]))


def validate_gkv_ukv_consistency(data: dict, tolerance_eur: float = 1.0) -> dict:
    """
    Pro Periode prüfen, dass die GKV-Σ-Aufwendungen exakt den UKV-Σ-Aufwendungen
    entsprechen. Beide Summen müssen strukturell gleich sein, sofern:
      • COST_CENTER_MAPPING vollständig ist (jede Personal-KSt → genau 1 Bucket),
      • UKV_COST_MAPPING vollständig ist (jede UKV-Sachkostenposition → genau 1 Bucket).

    Wenn nicht, fehlt eine Position/KSt im UKV-Mapping → das Dashboard zeigt sie
    in GKV, aber sie verschwindet aus den UKV-Sections. Das ist sonst nur per
    Hand-Vergleich „EBITDA(GKV) gegen Σ(UKV-Bucket-Zahlen)" auffindbar.

    Toleranz 1.00 € filtert Float-Rounding. Echte Mapping-Lücken erzeugen
    Δ ≥ Position-Wert und liegen weit über der Toleranz.

    Returns: {
      'ok': bool,
      'periods_checked': int,
      'periods_with_delta': [{period, gkv_sum, ukv_sum, delta}, ...],
      'max_abs_delta': float,
    }
    """
    # GKV-Seite + UKV-Seite: alle Positionen, die das tenant.json-Mapping als
    # UKV-relevant markiert hat. Eine Position, die im position_mapping fehlt,
    # fällt aus den UKV-Sections heraus — dieser Check findet genau diese Lücke.
    gkv_pos_keys = list(UKV_POSITION_LABELS.keys())
    ukv_pos_keys = list(UKV_POSITION_BUCKETS.keys())

    issues = []
    max_abs_delta = 0.0
    n = 0

    for year_s in sorted(data.get("months", {})):
        for month_s in sorted(data["months"][year_s]):
            row = data["months"][year_s][month_s]
            n += 1

            # GKV-Σ-Aufwand: personalkosten + Σ(alle Schema-Positions)
            gkv_sum = float(row.get("personalkosten", 0.0) or 0.0)
            for k in gkv_pos_keys:
                gkv_sum += float(row.get(k, 0.0) or 0.0)

            # UKV-Σ-Aufwand: Σ(Personal-Buckets aggregated, via cost_center_mapping)
            #              + Σ(NUR die im UKV-Mapping registrierten Positions)
            ukv_sum = 0.0
            for b in BUCKET_KEYS:
                ukv_sum += float(row.get(b, 0.0) or 0.0)
            for k in ukv_pos_keys:
                ukv_sum += float(row.get(k, 0.0) or 0.0)

            delta = round(gkv_sum - ukv_sum, 2)
            if abs(delta) > tolerance_eur:
                issues.append(
                    {
                        "period": f"{year_s}-{month_s}",
                        "gkv_sum": round(gkv_sum, 2),
                        "ukv_sum": round(ukv_sum, 2),
                        "delta": delta,
                    }
                )
            if abs(delta) > max_abs_delta:
                max_abs_delta = abs(delta)

    return {
        "ok": not issues,
        "periods_checked": n,
        "periods_with_delta": issues,
        "max_abs_delta": round(max_abs_delta, 2),
    }


def _print_validation(result: dict) -> None:
    """Render-Helper für validate_gkv_ukv_consistency-Ergebnis."""
    if result["ok"]:
        print(
            f"✓ GKV↔UKV-Konsistenz: {result['periods_checked']} Perioden geprüft, "
            f"max Δ = {result['max_abs_delta']:.2f} €"
        )
        return
    issues = result["periods_with_delta"]
    print(
        f"⚠  GKV↔UKV-Konsistenz: {len(issues)} von {result['periods_checked']} "
        f"Perioden mit Δ > 1 € (max Δ = {result['max_abs_delta']:.2f} €):"
    )
    for issue in issues[:10]:
        print(
            f"   {issue['period']}: GKV={issue['gkv_sum']:>14,.2f}€  "
            f"UKV={issue['ukv_sum']:>14,.2f}€  Δ={issue['delta']:>10,.2f}€"
        )
    if len(issues) > 10:
        print(f"   … {len(issues) - 10} weitere")
    print(
        "   Ursache: GuV-Position oder Personal-KSt fehlt im UKV-Mapping. "
        "Prüfe tenant.json (ukv_buckets.cost_center_mapping / position_mapping)."
    )


def main():
    parser = argparse.ArgumentParser(description="Financial Reporting Dashboard – HTML-Generierung")
    parser.add_argument(
        "--tenant",
        help="Tenant-ID (überschreibt TENANT_ID env var). Vom Prescan vor load_tenant() ausgewertet.",
    )
    parser.add_argument(
        "--entity",
        help="Entity-ID (überschreibt TENANT_ENTITY env var). Bei Multi-Entity-Mandanten Pflicht.",
    )
    parser.add_argument(
        "--variant",
        help=(
            "Name eines `variants.<name>`-Blocks aus tenant.json (Vorschau-Build mit "
            "abweichenden Feature-Flags). Vom Prescan vor load_tenant() ausgewertet."
        ),
    )
    # Default-Output ins Build-Output-Verzeichnis (Source/Output-Trennung,
    # Session C). Orchestrator ``scripts/build_all_tenants.py`` setzt --out
    # explizit auf ``<REPORTING_OUT>/<srv>/reporting/<entity>/index.html``.
    _default_out = (
        Path(os.environ.get("REPORTING_OUT", str(BASE_DIR / "_out")))
        / TENANT.tenant_id
        / ENTITY
        / "index.html"
    )
    parser.add_argument("--out", default=str(_default_out))
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Bei Δ > 1 € im GKV↔UKV-Check mit Exit-Code 1 abbrechen",
    )
    args = parser.parse_args()
    data = build_all_data()

    # Ohne UKV-Mapping gibt es keine UKV-Sicht (UKV_AVAILABLE=false im
    # Dashboard) — dann ist auch der Abgleich gegen 0 € bedeutungslos.
    if UKV_POSITION_BUCKETS:
        validation = validate_gkv_ukv_consistency(data)
        _print_validation(validation)
    else:
        validation = {"ok": True}

    rt_gaps = validate_revenue_type_coverage()
    if rt_gaps:
        total = sum(e["amount_eur"] for e in rt_gaps)
        print(f"⚠  {len(rt_gaps)} Erlöskonto/-en in keiner Umsatzart (Σ {total:,.2f} €):")
        for e in rt_gaps[:10]:
            print(f"   {e['nr']:<10} {e['name'][:44]:46} {e['amount_eur']:>13,.2f} €")
        print("   Die Umsatzart-Zeilen summieren sich nicht auf den Erlöse-Header.")
        print("   Prüfe tenant.json (revenue_types[].accounts).")
    else:
        print("✓ Umsatzarten decken alle Erlöskonten ab")
    if not validation["ok"] and args.strict:
        sys.exit(1)

    # Validation-Snapshot für die Admin-GUI mitschreiben (#3.2 Phase 3).
    # Wird neben dem Dashboard deployed; der Admin fetcht ihn und macht damit
    # Live-Recompute der GKV↔UKV-Konsistenz mit dem gerade editierten Mapping.
    snapshot = build_validation_snapshot(data)
    snap_path = Path(args.out).parent / "reporting_validation.json"
    snap_path.parent.mkdir(parents=True, exist_ok=True)
    with open(snap_path, "w", encoding="utf-8") as f:
        json.dump(snapshot, f, ensure_ascii=False, separators=(",", ":"))
    print(
        f"✓ Validation-Snapshot: {snap_path} ({snap_path.stat().st_size:,} bytes, {len(snapshot['periods'])} Perioden)"
    )

    generate_html(data, Path(args.out))


if __name__ == "__main__":
    main()
