"""
tenant_config.py
----------------
Lädt `tenant.json` (Schema v1, siehe `docs/tenant-schema.md`) und liefert
eine validierte `TenantConfig` an die Pipeline-Entrypoints.

Lookup-Reihenfolge:
  1. `REPORTING_TENANT_FILE`  — expliziter Pfad (Tests / Ad-hoc-Overrides)
  2. Lokal/Container          — Tenants-Root via `pipeline._paths`
                                (Container `/data/<tid>/tenant.json`,
                                 Lokal `Tenants/<tid>/config/tenant.json`)
  3. Remote-Container (Host)  — `/data/<tid>/tenant.json` via `_remote`
                                (SSH-Brücke vom Dev-Host zum Prod-Container)

Tenant wird über `TENANT_ID` env var oder das `tenant_id`-Argument gewählt.
Bei Single-Entity-Tenants ist `TENANT_ENTITY` optional (default: die eine
Entity); bei Multi-Entity Pflicht.

Validierung ist handgeschrieben (kein jsonschema-Dependency). Prüft:
- schema_version == 1
- Pflichtfelder auf Top-Level
- guv_positions / balance_sheet_positions: id/name/accounts/sign
- ukv_buckets.kind ∈ {cogs, gad, sal, ops, dev}
- Kreuz-Referenzen (cost_center_mapping, position_mapping)

Phase 3+ erweitert um Entity-Iteration, Driver-/Plan-/Consolidation-Parsing.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from pipeline._paths import tenant_config_file, tenants_root
from pipeline._remote import RemoteUnavailable, read_container_file

REPO_ROOT = Path(__file__).parent.parent

_VALID_UKV_KINDS = {"cogs", "gad", "sal", "ops", "dev"}
_VALID_SIGNS = {"debit", "credit"}

_VALID_DASHBOARD_MODES = {"ukv_legacy", "generic"}

# Variant-Namen landen als Verzeichnis `<reporting>/_<name>/` im Web-Root —
# daher bewusst eng: keine Pfadtrenner, keine Punkte, kein Whitespace.
_VARIANT_RE = re.compile(r"[a-z0-9-]{1,32}")


def _normalize_dashboard_mode(raw) -> str:
    """`generic_gkv` war ein früher Arbeitstitel und implizierte fälschlich,
    dass generische Tenants kein UKV hätten. Seit dem Rename heißt der Modus
    schlicht `generic` — Altwerte werden zur Sicherheit gemappt."""
    v = str(raw or "").strip() or "ukv_legacy"
    if v == "generic_gkv":
        return "generic"
    return v if v in _VALID_DASHBOARD_MODES else "ukv_legacy"


class TenantConfigError(Exception):
    """Fehler beim Laden oder Validieren einer tenant.json."""


@dataclass(frozen=True)
class TenantConfig:
    tenant_id: str
    company_name: str
    locale: str
    currency: str
    chart_of_accounts: str
    fiscal_year_start_month: int
    branding: dict
    features: dict
    entities: list
    cost_centers: list
    parameters: dict
    guv_positions: list
    balance_sheet_positions: list
    revenue_types: list
    ukv_buckets: dict
    ilv_rules: list
    consolidation: dict
    opening_balances: dict
    personnel: dict
    legacy_overrides: list
    dashboard_mapping: dict
    dashboard_mode: str  # "ukv_legacy" | "generic"  (legacy: "generic_gkv" → "generic")
    source: str
    variant: str = ""  # aktive `variants.<name>`-Overlay; "" = Prod-Build

    # ── Entity-Helfer ─────────────────────────────────────────────────
    def entity_ids(self) -> list[str]:
        return [e["id"] for e in self.entities]

    def virtual_entity_ids(self) -> list[str]:
        """Zusätzliche, von der Pipeline erzeugte Pseudo-Entities.

        Aktuell: ``GRP`` wenn ``features.consolidation=true``. Das
        Multi-Entity-Runner-Modul schreibt die ``data/guv/GRP/*.json``,
        damit ``build_dashboard`` sie wie eine reguläre Entity lesen kann.
        """
        out: list[str] = []
        if self.features.get("consolidation"):
            out.append("GRP")
        return out

    def all_entity_ids(self) -> list[str]:
        return self.entity_ids() + self.virtual_entity_ids()

    def is_virtual_entity(self, entity_id: str) -> bool:
        return entity_id in self.virtual_entity_ids()

    def resolve_entity_id(self, explicit: Optional[str] = None) -> str:
        """
        Liefert die aktive Entity-ID.
        Priorität: explicit > TENANT_ENTITY env > einzige Entity > Fehler.
        """
        ids = self.entity_ids()
        all_ids = self.all_entity_ids()
        candidate = (explicit or os.environ.get("TENANT_ENTITY", "")).strip()
        if candidate:
            if candidate not in all_ids:
                raise TenantConfigError(
                    f"Entity {candidate!r} ist nicht in tenant.entities {ids} "
                    f"(virtuell erlaubt: {self.virtual_entity_ids()})"
                )
            return candidate
        if len(ids) == 1:
            return ids[0]
        raise TenantConfigError(f"Multi-Entity-Tenant ({ids}); TENANT_ENTITY env var erforderlich.")

    # ── Generic-GKV-Helfer: Positionskategorisierung ──────────────────
    def guv_positions_categorized(self) -> list[dict]:
        """Alle guv_positions mit erschlossener bzw. explizit gesetzter
        ``category`` + ``ilv``-Flag. Feine Kategorie-Domain:

          revenue / other_income / ilv_revenue
          cogs / personnel / opex / ilv_expense
          depreciation / financial

        Explizite ``category``-Felder werden nur respektiert, wenn sie zu
        dieser feinen Domain gehören — coarse Werte wie ``"opex"`` ohne
        weitere Unterscheidung überschreiben die Inferenz nicht (
        hatte alle ILV-Positionen als ``opex`` markiert, was für die
        GuV-Sektionierung zu grob ist).
        """
        out: list[dict] = []
        for p in self.guv_positions:
            raw_cat = (p.get("category") or "").strip()
            cat = raw_cat if raw_cat in _FINE_CATEGORIES else _infer_category(p)
            ilv = bool(p.get("ilv")) if "ilv" in p else cat in ("ilv_revenue", "ilv_expense")
            out.append(
                {
                    "id": p["id"],
                    "name": p.get("name") or p["id"],
                    "category": cat,
                    "ilv": ilv,
                    "sign": p.get("sign", ""),
                }
            )
        return out

    # ── UKV-Bucket-Helfer (für build_dashboard.py) ────────────────────
    def bucket_ids(self) -> list[str]:
        return [b["id"] for b in (self.ukv_buckets.get("buckets") or [])]

    def bucket_labels(self) -> dict:
        return {b["id"]: b.get("label", b["id"]) for b in (self.ukv_buckets.get("buckets") or [])}

    def bucket_kinds(self) -> dict:
        """id → kind (cogs/gad/sal/ops/dev)."""
        return {b["id"]: b.get("kind", "") for b in (self.ukv_buckets.get("buckets") or [])}

    def cost_center_to_bucket(self) -> dict:
        return dict(self.ukv_buckets.get("cost_center_mapping") or {})

    def position_to_bucket(self) -> dict:
        return dict(self.ukv_buckets.get("position_mapping") or {})

    def position_splits(self) -> list[dict]:
        """Gewichtete Aufteilung einer GuV-Position auf mehrere UKV-Buckets.

        Anders als ``position_mapping`` (1 Position → 1 Bucket) verteilt ein
        Split eine Position anteilig (``shares``, Σ ≈ 1) plus optional fixe
        Beträge (``fixed_eur``) auf mehrere Buckets. Semantik im Dashboard-
        Builder: ``base = position_ist − Σ fixed_eur``, dann je Bucket
        ``base × share (+ fixed_eur[bucket])``. Beispiel core: Raumkosten nach
        Flächenschlüssel auf OPS/PRD/GAD/SAL, Parkplatzmiete fix auf GAD.
        """
        return list(self.ukv_buckets.get("position_splits") or [])

    def cost_center_splits(self) -> list[dict]:
        """Gewichtete Aufteilung der Personalkosten einer Kostenstelle auf Buckets.

        Gegenstück zu ``position_splits`` für die Personalseite. Nötig, weil die
        Kostenstelle (= Personio-Abteilung) nicht deckungsgleich ist mit der
        Funktion im Sinne von § 255 Abs. 2 HGB: ein Entwickler kann anteilig in
        der Fertigung arbeiten, ein Operations-Mitarbeiter im Kundenprojekt.

        Eine Kostenstelle steht entweder im ``cost_center_mapping`` (1:1) oder
        hier (1:n) — nie in beidem; ``_validate`` erzwingt das.
        """
        return list(self.ukv_buckets.get("cost_center_splits") or [])

    def inventory_offset(self) -> list[dict]:
        """Aktivierungsabzug: welche GuV-Positionen in welchem Bucket als
        Minderung der Herstellungskosten erscheinen (echte UKV).

        Liefert immer eine Liste von ``{"bucket": ..., "positions": [...]}``.
        Die Einzel-Dict-Schreibweise wird als Ein-Element-Liste normalisiert —
        mehrere Einträge braucht, wer getrennte HK-Blöcke führt (z. B. MFG:
        Produkt-Bestände auf COGS Product, Aufträge in Arbeit auf COGS
        Services).
        """
        raw = self.ukv_buckets.get("inventory_offset")
        if not raw:
            return []
        return [dict(raw)] if isinstance(raw, dict) else [dict(e) for e in raw]

    def standard_costing(self) -> list[dict]:
        """Normalkalkulation: COGS = Bemessungsgrundlage × feste Sätze.

        Statt Ist-Kosten in die Herstellungskosten zu legen, werden feste Sätze
        verrechnet — typischerweise auf den Umsatz, wodurch die Bruttomarge je
        Umsatzart konstant wird. Der Ist-Pool wandert in einen Abweichungs-
        Bucket und wird um das Verrechnete entlastet (Über-/Unterdeckung).

        Liefert immer eine Liste; ein einzelnes Objekt wird normalisiert. Je
        COGS-Block ein Eintrag (MFG: Products und Services getrennt).
        """
        raw = self.ukv_buckets.get("standard_costing")
        if not raw:
            return []
        blocks = [dict(raw)] if isinstance(raw, dict) else [dict(b) for b in raw]
        for i, b in enumerate(blocks):
            b.setdefault("id", b.get("bucket") or f"sc{i}")
        return blocks

    def ukv_position_order(self) -> list[str]:
        """guv_positions-IDs, die im position_mapping stehen — in GuV-Reihenfolge."""
        pm = self.position_to_bucket()
        return [p["id"] for p in self.guv_positions if p["id"] in pm]

    def ukv_position_labels(self) -> dict:
        """position-id → Anzeige-Label (= guv_positions[].name)."""
        pm = self.position_to_bucket()
        return {p["id"]: p["name"] for p in self.guv_positions if p["id"] in pm}

    # ── Dashboard-Mapping (UI-Key → GuV-Position) ─────────────────────
    def resolve_ui_key(self, ui_key: str, default_name: str) -> list[tuple[str, float]]:
        """
        Löst einen Dashboard-UI-Key (z.B. ``materialSerie``) in eine
        Liste von (GuV-Positionsname, Anteil)-Tupeln auf.

        Konvention aus ``tenant.json.dashboard_mapping``:

        * ``"<ui-key>": "<guv-name>"``  — 1:1-Mapping (share=1)
        * ``"<ui-key>": {"from": "<guv-name>", "share": 0.8}``
        * ``"<ui-key>": {"from": ["<guv-1>", "<guv-2>"]}`` — Summe (share=1 je)
        * ``"<ui-key>": {"from": [["<guv>", 0.5], ["<guv-2>", 0.5]]}`` —
          explizite shares als Paare.
        * Key fehlt, aber eine GuV-Position trägt genau diese ID → ihr Name
          (bzw. ihre Namen über alle ``legacy_overrides``), share=1. So
          bestimmt die ID den Platz und der Anzeigename ist frei.
        * Sonst Fallback auf ``default_name`` mit share=1.

        Wird vom Dashboard-Builder genutzt, um pro UI-Slot Werte aus einer
        oder mehreren GuV-Positionen zu aggregieren — zentraler Einstieg
        für mandantenspezifisches Umlabeln oder Aufteilen (z. B. eine
        Materialaufwand-Position auf zwei UI-Slots verteilen).
        """
        spec = (self.dashboard_mapping or {}).get(ui_key)
        if spec is None:
            by_id = self._guv_names_for_id(ui_key)
            return [(n, 1.0) for n in by_id] if by_id else [(default_name, 1.0)]
        if isinstance(spec, str):
            return [(spec, 1.0)]
        if isinstance(spec, dict):
            src = spec.get("from")
            share = float(spec.get("share", 1.0))
            if isinstance(src, str):
                return [(src, share)]
            if isinstance(src, list):
                out: list[tuple[str, float]] = []
                for item in src:
                    if isinstance(item, str):
                        out.append((item, share))
                    elif isinstance(item, (list, tuple)) and len(item) == 2:
                        out.append((str(item[0]), float(item[1])))
                return out
        # fallthrough bei ungültiger Spec → Default
        return [(default_name, 1.0)]

    def _guv_names_for_id(self, pos_id: str) -> list[str]:
        """Alle Namen, unter denen eine GuV-Position mit dieser ID geführt wird
        (Default-Schema plus legacy_overrides), in stabiler Reihenfolge."""
        specs = list(self.guv_positions or [])
        for ov in self.legacy_overrides or []:
            specs.extend(ov.get("guv_positions") or [])
        names: list[str] = []
        for p in specs:
            if p.get("id") == pos_id and p.get("name") and p["name"] not in names:
                names.append(p["name"])
        return names


_FINE_CATEGORIES = frozenset(
    {
        "revenue",
        "inventory_change",
        "own_work_capitalized",
        "other_income",
        "ilv_revenue",
        "cogs",
        "personnel",
        "opex",
        "ilv_expense",
        "depreciation",
        "financial",
    }
)


def _infer_category(pos: dict) -> str:
    """Leitet ``category`` aus id/name/sign einer guv_position ab.

    Diese Heuristik deckt SKR03-Normalfälle ab; Tenants können das Ergebnis
    jederzeit mit einem expliziten ``category``-Feld in ``guv_positions``
    überschreiben. Reihenfolge der Checks ist signifikant (spezifischer zuerst).
    """
    pid = pos.get("id", "") or ""
    pid_l = pid.lower()
    name = (pos.get("name") or "").lower()
    sign = pos.get("sign", "")

    if pid_l.startswith("ilv") or name.startswith("ilv") or "interne" in name:
        if "erloese" in pid_l or "erlös" in name or sign == "credit":
            return "ilv_revenue"
        return "ilv_expense"
    if "abschreibung" in name:
        return "depreciation"
    if "zins" in name or "finanz" in name:
        return "financial"
    # § 275 Abs. 2 Nr. 2 + 3 — vor dem generischen credit-Zweig, der sie sonst
    # als "other_income" einsortieren würde. Beide dürfen negativ werden
    # (Bestandsabbau), sind aber Ertragspositionen (sign=credit).
    if "bestandsver" in name:
        return "inventory_change"
    if "eigenleistung" in name:
        return "own_work_capitalized"
    if sign == "credit" or "erlös" in name or "ertrag" in name:
        if pid_l.startswith("umsatz") or "umsatz" in name:
            return "revenue"
        return "other_income"
    if "personal" in name and "umlage" not in name:
        return "personnel"
    if "material" in name or "fremdleistung" in name or "wareneinsatz" in name:
        return "cogs"
    return "opex"


# ─── Source-Resolution ─────────────────────────────────────────────────


def _label(path: Path) -> str:
    """Kompakter Source-Label-String — bevorzugt relativ zu Tenants-Root."""
    try:
        return str(path.relative_to(tenants_root()))
    except ValueError:
        return str(path)


def _resolve_source(tenant_id: str) -> tuple[bytes, str]:
    """Liest die rohen tenant.json-Bytes; liefert (bytes, source-label)."""
    explicit = os.environ.get("REPORTING_TENANT_FILE", "").strip()
    if explicit:
        p = Path(explicit)
        try:
            return p.read_bytes(), f"file:{p}"
        except FileNotFoundError as exc:
            raise TenantConfigError(f"REPORTING_TENANT_FILE nicht lesbar: {exc}")

    local_path = tenant_config_file(tenant_id, "tenant.json")
    if local_path.exists():
        return local_path.read_bytes(), f"local:{_label(local_path)}"

    remote_path = f"/data/{tenant_id}/tenant.json"
    try:
        return read_container_file(remote_path), f"remote:{remote_path}"
    except RemoteUnavailable as exc:
        raise TenantConfigError(
            f"tenant.json für {tenant_id!r} nicht ladbar "
            f"(lokal geprüft: {local_path}; remote: {exc})"
        )


def _read_overrides_bytes(tenant_id: str) -> tuple[bytes | None, str | None]:
    """Liest `reporting_overrides.json`, wenn vorhanden — sonst (None, None).

    Quelle analog zu tenant.json (lokal zuerst, dann Storage-Volume).
    Fehlende Datei ist kein Fehler — der Admin hat einfach noch nichts
    gespeichert.
    """
    local_path = tenant_config_file(tenant_id, "reporting_overrides.json")
    if local_path.exists():
        return local_path.read_bytes(), f"local:{_label(local_path)}"

    remote_path = f"/data/{tenant_id}/reporting_overrides.json"
    try:
        return read_container_file(remote_path), f"remote:{remote_path}"
    except RemoteUnavailable:
        return None, None


def _apply_overrides(raw: dict, tenant_id: str) -> None:
    """Overlayed Admin-UI-Saves (reporting_overrides.json) über tenant.json.

    Das Admin-UI sendet heute ein Legacy-Payload-Format (keine vollständige
    tenant.json v1):

        {
          "cost_center_mapping": {
            "mapping":       { "<cc_id>":    "<bucket_id>" },
            "bucket_labels": { "<bucket_id>": "<label>"    }
          },
          "ukv_cost_mapping": {
            "positions":     { "<pos_id>":   "<bucket_id>" }
          },
          "_meta": { "savedBy": ..., "savedAt": ... }      # optional, ignoriert
        }

    Wir mergen nicht-destruktiv in `raw.ukv_buckets`. Unbekannte Bucket-IDs
    bleiben erhalten — der nachgelagerte `_validate` meckert sie dann sauber.
    """
    raw_bytes, source = _read_overrides_bytes(tenant_id)
    if raw_bytes is None:
        return
    try:
        ov = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        # Kaputte Override-Datei soll den Build nicht töten — nur warnen und
        # mit der stock tenant.json weitermachen. Ein Admin-Save überschreibt
        # das ohnehin beim nächsten Klick.
        print(f"  ⚠  reporting_overrides.json kaputt ({source}): {exc} — ignoriere")
        return
    if not isinstance(ov, dict):
        print(f"  ⚠  reporting_overrides.json nicht Objekt ({source}) — ignoriere")
        return

    # UKV-Teile nur anwenden, wenn der Mandant UKV-Buckets hat oder der Save
    # echte UKV-Angaben enthält. Sonst bekäme ein GKV-Mandant bei jedem
    # Admin-Save einen leeren ukv_buckets-Block, und _validate bricht den
    # Build mit „ukv_buckets.buckets ist leer“ ab.
    ukv_input = any(
        (
            (ov.get("ukv_buckets") or {}).get("buckets"),
            (ov.get("cost_center_mapping") or {}).get("mapping"),
            (ov.get("cost_center_mapping") or {}).get("bucket_labels"),
            (ov.get("ukv_cost_mapping") or {}).get("positions"),
        )
    )
    if "ukv_buckets" in raw or ukv_input:
        ukv = raw.setdefault("ukv_buckets", {})
    else:
        ukv = {}  # Wegwerf-Ziel, landet nicht in raw
    ukv.setdefault("buckets", [])
    ukv.setdefault("cost_center_mapping", {})
    ukv.setdefault("position_mapping", {})

    # ── 0. cost_centers — Single-Source-of-Truth für Abteilungen/KSt.
    # Admin-UI sendet die komplette Liste (add + edit + delete in einem Rutsch).
    # Wir ersetzen entsprechend — aber nur, wenn die Liste nicht-leer ist: eine
    # versehentliche leere Liste würde sonst Personal- und UKV-Mapping killen.
    cc_new = ov.get("cost_centers")
    cc_applied = 0
    if isinstance(cc_new, list) and cc_new:
        clean: list[dict] = []
        seen: set[str] = set()
        for c in cc_new:
            if not isinstance(c, dict):
                continue
            cid = str(c.get("id") or "").strip().upper()
            clabel = str(c.get("label") or "").strip()
            if not cid or cid in seen:
                continue
            seen.add(cid)
            clean.append({"id": cid, "label": clabel or cid})
        if clean:
            raw["cost_centers"] = clean
            cc_applied = len(clean)

    # ── 1. ukv_buckets.buckets — komplette Bucket-Liste überlagern
    # Admin-UI sendet ab Phase 5 die vollständige Liste {id, label, kind}.
    # Wir ersetzen, aber nur bei nicht-leerer Liste: sonst Safety-Net analog
    # cost_centers. Wenn vorhanden, gewinnt das über die Labels-only-Legacy
    # (§2 weiter unten wird dann zum No-Op).
    buckets_new = (ov.get("ukv_buckets") or {}).get("buckets")
    buckets_applied = 0
    if isinstance(buckets_new, list) and buckets_new:
        clean_bk: list[dict] = []
        seen_bk: set[str] = set()
        for b in buckets_new:
            if not isinstance(b, dict):
                continue
            bid = str(b.get("id") or "").strip()
            blabel = str(b.get("label") or "").strip()
            bkind = str(b.get("kind") or "").strip().lower()
            if not bid or bid in seen_bk:
                continue
            if bkind not in _VALID_UKV_KINDS:
                bkind = "ops"
            seen_bk.add(bid)
            clean_bk.append({"id": bid, "label": blabel or bid, "kind": bkind})
        if clean_bk:
            ukv["buckets"] = clean_bk
            buckets_applied = len(clean_bk)

    # ── 2. cost_center → bucket
    # WICHTIG: REPLACE statt update(), analog zu cost_centers (§0). Das
    # Admin-UI sendet beim Save den vollständigen Mapping-Stand — wenn wir
    # nur mergen würden, blieben Einträge zu inzwischen umbenannten/
    # gelöschten KSt aus tenant.json bestehen und der Validator würde sie
    # später als "KSt im Mapping nicht in cost_centers" ablehnen.
    # Reproduzierter Bug: KSt-Rename EE→ET im Admin → mapping enthielt nach
    # _apply_overrides {EW, EE, GAD, ET, SAL} statt {EW, GAD, ET, SAL}.
    cc_map_new = (ov.get("cost_center_mapping") or {}).get("mapping") or {}
    if isinstance(cc_map_new, dict) and cc_map_new:
        ukv["cost_center_mapping"] = dict(cc_map_new)

    # ── 3. Legacy bucket-Labels (pre-Phase-5). Nur anwenden, wenn oben KEINE
    # volle Bucket-Liste kam — sonst würden alte Saves die neue Liste zer-
    # patchen. Bei existierender Legacy-Override ohne ukv_buckets wird hier
    # weiter gemerged/angelegt (kind-Fallback "ops") wie gehabt.
    labels_new = (ov.get("cost_center_mapping") or {}).get("bucket_labels") or {}
    if buckets_applied == 0 and isinstance(labels_new, dict) and labels_new:
        existing_ids = {b.get("id") for b in ukv["buckets"] if isinstance(b, dict)}
        for b in ukv["buckets"]:
            if isinstance(b, dict) and b.get("id") in labels_new:
                b["label"] = labels_new[b["id"]]
        for bid, label in labels_new.items():
            if bid not in existing_ids:
                ukv["buckets"].append({"id": bid, "label": label, "kind": "ops"})

    # ── 4. position → bucket (UKV-Mapping)
    pos_map_new = (ov.get("ukv_cost_mapping") or {}).get("positions") or {}
    if isinstance(pos_map_new, dict) and pos_map_new:
        ukv["position_mapping"].update(pos_map_new)

    # ── 4a. Split-Positionen gewinnen über das (Admin-UI-)position_mapping.
    # Eine in tenant.json::ukv_buckets.position_splits gesplittete Position darf
    # nicht zusätzlich 1:1 einem Bucket zugeordnet sein (sonst doppelte Zählung:
    # einmal als voller Betrag im Bucket, einmal als Split-Anteile). Das Admin-UI
    # kennt Splits nicht und sendet die Position evtl. weiter im ukv_cost_mapping
    # mit — wir entfernen sie hier deterministisch aus dem gemergten Mapping.
    for _split in ukv.get("position_splits") or []:
        if isinstance(_split, dict):
            ukv["position_mapping"].pop(_split.get("position"), None)

    # ── 4b. entities — nur Edit (name/role/parent_id). Add/Delete ist bewusst
    # raus aus dem Admin-UI: neue Entity-IDs ohne Daten würden den nächsten
    # Pipeline-Lauf leer durchschleifen, gelöschte Entities würden
    # `data/guv/<EID>/` und `personnel/<EID>.json` verwaisen. Deshalb matchen
    # wir Override-Einträge strikt auf vorhandene IDs und mergen nur die drei
    # Felder — der Rest (id, sonstige tenant.json-Felder) bleibt intakt.
    entities_new = ov.get("entities")
    entities_applied = 0
    if isinstance(entities_new, list) and entities_new:
        raw_entities = raw.get("entities") or []
        by_id = {e.get("id"): e for e in raw_entities if isinstance(e, dict)}
        for patch in entities_new:
            if not isinstance(patch, dict):
                continue
            eid = str(patch.get("id") or "").strip()
            tgt = by_id.get(eid)
            if tgt is None:
                continue  # unbekannte ID → verworfen (kein Add via Override)
            for field in ("name", "role", "parent_id"):
                if field in patch:
                    val = patch[field]
                    tgt[field] = None if val in ("", None) else str(val)
            entities_applied += 1

    # ── 5. features — Admin-Toggle für optionale Dashboard-Sektionen.
    # Einzig zulässige Keys sind die bereits in tenant.json vorhandenen; unbe-
    # kannte werden verworfen (schützt vor Schema-Drift durchs Admin-UI).
    features_new = ov.get("features")
    features_applied = 0
    if isinstance(features_new, dict):
        existing_features = raw.get("features") or {}
        for k, v in features_new.items():
            if k in existing_features:
                existing_features[k] = bool(v)
                features_applied += 1
        raw["features"] = existing_features

    meta = ov.get("_meta") or {}
    print(
        f"  ✓  reporting_overrides angewendet ({source}) "
        f"— cost_centers={cc_applied} buckets={buckets_applied} "
        f"cc_map={len(cc_map_new)} labels={len(labels_new)} pos={len(pos_map_new)} "
        f"entities={entities_applied} features={features_applied}"
        + (f" · savedBy={meta.get('savedBy')}" if meta.get("savedBy") else "")
    )


def _apply_variant(raw: dict, variant: str) -> None:
    """Overlayed `variants.<name>` über die geladene Config.

    Zweck: Vorschau-Builds (`--variant next`), die dieselben Daten wie Prod
    lesen, aber mit anderen Feature-Flags rendern — damit ein Umbau live
    reviewt werden kann, ohne das Prod-Dashboard anzufassen.

    Anders als ``_apply_overrides`` (Admin-UI, darf nur *bestehende* Keys
    umschalten) darf ein Variant-Block **neue** Feature-Keys einführen: die
    Blöcke sind von uns im Repo gepflegt, nicht von außen editierbar, und ein
    Flag für eine noch nicht ausgerollte Sektion existiert per Definition noch
    nicht in ``features``.

    Unbekannter Variant-Name ist ein harter Fehler — sonst würde ein Vertipper
    still ein Dashboard mit Prod-Flags in das Vorschau-Verzeichnis schreiben.
    """
    variants = raw.get("variants") or {}
    if not isinstance(variants, dict):
        raise TenantConfigError("tenant.variants muss Objekt sein")
    if variant not in variants:
        known = sorted(variants) or ["—"]
        raise TenantConfigError(
            f"Variante {variant!r} nicht in tenant.variants definiert (bekannt: {', '.join(known)})"
        )
    spec = variants[variant] or {}
    if not isinstance(spec, dict):
        raise TenantConfigError(f"tenant.variants.{variant} muss Objekt sein")

    features_new = spec.get("features")
    applied = 0
    if isinstance(features_new, dict):
        features = raw.get("features") or {}
        for k, v in features_new.items():
            features[k] = bool(v)
            applied += 1
        raw["features"] = features

    # `ukv_buckets` sektionsweise überschreiben (buckets / cost_center_mapping /
    # position_mapping / position_splits / cost_center_splits / inventory_offset).
    # Merge auf Sektionsebene, nicht tiefer: wer `cost_center_mapping` angibt,
    # ersetzt es vollständig — eine halb übernommene Kostenstellen-Zuordnung
    # wäre schwerer zu durchschauen als eine ganze.
    ukv_new = spec.get("ukv_buckets")
    ukv_applied: list[str] = []
    if isinstance(ukv_new, dict):
        ukv = dict(raw.get("ukv_buckets") or {})
        for k, v in ukv_new.items():
            ukv[k] = v
            ukv_applied.append(k)
        raw["ukv_buckets"] = ukv

    detail = f"features={applied}"
    if ukv_applied:
        detail += f" ukv_buckets=[{', '.join(sorted(ukv_applied))}]"
    print(f"  ✓  Variante {variant!r} angewendet — {detail}")


# ─── Validierung ───────────────────────────────────────────────────────


def _require(raw: dict, key: str, typ=None) -> None:
    if key not in raw:
        raise TenantConfigError(f"tenant.json: Pflichtfeld {key!r} fehlt")
    if typ is not None and not isinstance(raw[key], typ):
        raise TenantConfigError(
            f"tenant.json: {key!r} muss {typ.__name__} sein, ist {type(raw[key]).__name__}"
        )


def _validate_positions(positions: list, label: str) -> None:
    for i, pos in enumerate(positions):
        if not isinstance(pos, dict):
            raise TenantConfigError(f"{label}[{i}] ist kein Objekt")
        for k in ("id", "name", "accounts", "sign"):
            if k not in pos:
                raise TenantConfigError(f"{label}[{i}] braucht Feld {k!r}")
        if pos["sign"] not in _VALID_SIGNS:
            raise TenantConfigError(
                f"{label}[{i}].sign muss debit|credit sein, ist {pos['sign']!r}"
            )
        # computed=true: Wert entsteht in der Pipeline (z. B. Konsolidierungs-
        # differenz), nicht aus SuSa-Konten — dort ist die Liste leer.
        if not isinstance(pos["accounts"], list) or (
            not pos["accounts"] and not pos.get("computed")
        ):
            raise TenantConfigError(f"{label}[{i}].accounts muss nicht-leere Liste sein")


def _validate(raw: dict) -> None:
    _require(raw, "schema_version", int)
    if raw["schema_version"] != 1:
        raise TenantConfigError(
            f"tenant.json: schema_version={raw['schema_version']} nicht unterstützt (erwartet 1)"
        )

    for k in ("tenant_id", "company_name"):
        _require(raw, k, str)

    _require(raw, "entities", list)
    if not raw["entities"]:
        raise TenantConfigError("tenant.entities ist leer")
    for i, ent in enumerate(raw["entities"]):
        if not isinstance(ent, dict) or "id" not in ent or "name" not in ent:
            raise TenantConfigError(f"tenant.entities[{i}] braucht id + name")

    _require(raw, "guv_positions", list)
    if not raw["guv_positions"]:
        raise TenantConfigError("tenant.guv_positions ist leer")
    _validate_positions(raw["guv_positions"], "guv_positions")
    _validate_positions(raw.get("balance_sheet_positions") or [], "balance_sheet_positions")

    # Varianten (optional). Struktur wird auch dann geprüft, wenn gerade keine
    # Variante aktiv ist — ein kaputter Block soll beim normalen Prod-Build
    # auffallen und nicht erst, wenn jemand den Vorschau-Build anwirft.
    variants = raw.get("variants")
    if variants is not None:
        if not isinstance(variants, dict):
            raise TenantConfigError("tenant.variants muss Objekt sein")
        for name, spec in variants.items():
            if not _VARIANT_RE.fullmatch(name):
                raise TenantConfigError(
                    f"tenant.variants[{name!r}]: Name muss [a-z0-9-]{{1,32}} sein "
                    "(landet als Verzeichnisname im Web-Root)"
                )
            if not isinstance(spec, dict):
                raise TenantConfigError(f"tenant.variants.{name} muss Objekt sein")
            feats = spec.get("features")
            if feats is not None and not isinstance(feats, dict):
                raise TenantConfigError(f"tenant.variants.{name}.features muss Objekt sein")
            ub = spec.get("ukv_buckets")
            if ub is not None and not isinstance(ub, dict):
                raise TenantConfigError(f"tenant.variants.{name}.ukv_buckets muss Objekt sein")

    # UKV-Buckets (optional; wenn da, dann in sich konsistent)
    ukv = raw.get("ukv_buckets")
    if ukv:
        if not isinstance(ukv, dict):
            raise TenantConfigError("ukv_buckets muss Objekt sein")
        buckets = ukv.get("buckets") or []
        if not buckets:
            raise TenantConfigError("ukv_buckets.buckets ist leer")
        bucket_ids = set()
        for b in buckets:
            if not isinstance(b, dict) or "id" not in b:
                raise TenantConfigError("ukv_buckets.buckets[].id fehlt")
            bucket_ids.add(b["id"])
            if "kind" in b and b["kind"] not in _VALID_UKV_KINDS:
                raise TenantConfigError(
                    f"ukv_buckets.buckets[{b['id']}].kind {b['kind']!r} ungültig "
                    f"(erlaubt: {sorted(_VALID_UKV_KINDS)})"
                )
            # `subtotal` zieht nach diesem Block eine Zwischensumme (Erlöse
            # minus alle bisherigen Kosten) — damit lässt sich eine gestaffelte
            # Deckungsbeitragsrechnung rein über die Konfiguration abbilden.
            # `subtotal_margin` ergänzt die zugehörige Prozentzeile.
            for fld in ("subtotal", "subtotal_margin", "relief_label"):
                if fld in b and not isinstance(b[fld], str):
                    raise TenantConfigError(
                        f"ukv_buckets.buckets[{b['id']}].{fld} muss ein String sein"
                    )
            if b.get("subtotal_margin") and not b.get("subtotal"):
                raise TenantConfigError(
                    f"ukv_buckets.buckets[{b['id']}].subtotal_margin ohne subtotal — "
                    f"die Prozentzeile bezieht sich auf die Zwischensumme"
                )

        cc_ids = {c["id"] for c in raw.get("cost_centers") or [] if isinstance(c, dict)}
        for ks, bkt in (ukv.get("cost_center_mapping") or {}).items():
            if cc_ids and ks not in cc_ids:
                raise TenantConfigError(
                    f"ukv_buckets.cost_center_mapping: {ks!r} nicht in cost_centers"
                )
            if bkt not in bucket_ids:
                raise TenantConfigError(
                    f"ukv_buckets.cost_center_mapping[{ks}] -> {bkt!r}: "
                    f"kein bekannter Bucket ({sorted(bucket_ids)})"
                )

        pos_ids = {p["id"] for p in raw["guv_positions"]}
        for pid, bkt in (ukv.get("position_mapping") or {}).items():
            if pid not in pos_ids:
                raise TenantConfigError(
                    f"ukv_buckets.position_mapping: Position {pid!r} nicht in guv_positions"
                )
            if bkt not in bucket_ids:
                raise TenantConfigError(
                    f"ukv_buckets.position_mapping[{pid}] -> {bkt!r}: kein bekannter Bucket"
                )

        # position_splits (optional): eine Position gewichtet auf mehrere
        # Buckets. Muss: bekannte Position, alle Buckets bekannt, Σ shares ≈ 1
        # (Toleranz analog revenue_types), fixed_eur-Buckets bekannt. Eine
        # Position darf nicht gleichzeitig im position_mapping stehen (sonst
        # doppelte Zuordnung → Σ Buckets ≠ GuV).
        pm_keys = set((ukv.get("position_mapping") or {}).keys())
        for i, split in enumerate(ukv.get("position_splits") or []):
            if not isinstance(split, dict):
                raise TenantConfigError(f"ukv_buckets.position_splits[{i}] ist kein Objekt")
            pid = split.get("position")
            if pid not in pos_ids:
                raise TenantConfigError(
                    f"ukv_buckets.position_splits[{i}].position {pid!r} nicht in guv_positions"
                )
            if pid in pm_keys:
                raise TenantConfigError(
                    f"ukv_buckets.position_splits: {pid!r} steht auch im position_mapping "
                    f"— eine Position kann nur gemappt ODER gesplittet werden"
                )
            shares = split.get("shares") or {}
            if not isinstance(shares, dict) or not shares:
                raise TenantConfigError(
                    f"ukv_buckets.position_splits[{pid}].shares muss nicht-leeres Objekt sein"
                )
            share_sum = 0.0
            for bkt, sh in shares.items():
                if bkt not in bucket_ids:
                    raise TenantConfigError(
                        f"ukv_buckets.position_splits[{pid}].shares -> {bkt!r}: kein bekannter Bucket"
                    )
                try:
                    share_sum += float(sh)
                except (TypeError, ValueError):
                    raise TenantConfigError(
                        f"ukv_buckets.position_splits[{pid}].shares[{bkt}]={sh!r} nicht numerisch"
                    )
            if abs(share_sum - 1.0) > 0.001:
                raise TenantConfigError(
                    f"ukv_buckets.position_splits[{pid}]: Σ shares = {share_sum:.4f}, muss 1.0 sein"
                )
            for bkt in split.get("fixed_eur") or {}:
                if bkt not in bucket_ids:
                    raise TenantConfigError(
                        f"ukv_buckets.position_splits[{pid}].fixed_eur -> {bkt!r}: kein bekannter Bucket"
                    )

        # cost_center_splits (optional): Personalkosten einer Kostenstelle
        # gewichtet auf mehrere Buckets. Analog zu position_splits — eine
        # Kostenstelle darf nicht zusätzlich im cost_center_mapping stehen,
        # sonst zählte ihr Personal doppelt.
        cc_map_keys = set((ukv.get("cost_center_mapping") or {}).keys())
        seen_cc: set = set()
        for i, split in enumerate(ukv.get("cost_center_splits") or []):
            if not isinstance(split, dict):
                raise TenantConfigError(f"ukv_buckets.cost_center_splits[{i}] ist kein Objekt")
            ks = split.get("cost_center")
            if cc_ids and ks not in cc_ids:
                raise TenantConfigError(
                    f"ukv_buckets.cost_center_splits[{i}].cost_center {ks!r} nicht in cost_centers"
                )
            if ks in cc_map_keys:
                raise TenantConfigError(
                    f"ukv_buckets.cost_center_splits: {ks!r} steht auch im cost_center_mapping "
                    f"— eine Kostenstelle kann nur gemappt ODER gesplittet werden"
                )
            if ks in seen_cc:
                raise TenantConfigError(f"ukv_buckets.cost_center_splits: {ks!r} doppelt definiert")
            seen_cc.add(ks)
            shares = split.get("shares") or {}
            if not isinstance(shares, dict) or not shares:
                raise TenantConfigError(
                    f"ukv_buckets.cost_center_splits[{ks}].shares muss nicht-leeres Objekt sein"
                )
            share_sum = 0.0
            for bkt, sh in shares.items():
                if bkt not in bucket_ids:
                    raise TenantConfigError(
                        f"ukv_buckets.cost_center_splits[{ks}].shares -> {bkt!r}: "
                        f"kein bekannter Bucket"
                    )
                try:
                    share_sum += float(sh)
                except (TypeError, ValueError):
                    raise TenantConfigError(
                        f"ukv_buckets.cost_center_splits[{ks}].shares[{bkt}]={sh!r} nicht numerisch"
                    )
            if abs(share_sum - 1.0) > 0.001:
                raise TenantConfigError(
                    f"ukv_buckets.cost_center_splits[{ks}]: Σ shares = {share_sum:.4f}, muss 1.0 sein"
                )

        # inventory_offset (optional): Bestandsveränderung + aktivierte
        # Eigenleistungen als Aktivierungsabzug in einen Bucket ziehen (echte
        # UKV: Herstellungskosten der *abgesetzten* Leistungen).
        inv_raw = ukv.get("inventory_offset")
        if inv_raw is not None:
            if isinstance(inv_raw, dict):
                inv_entries = [inv_raw]
            elif isinstance(inv_raw, list):
                inv_entries = inv_raw
            else:
                raise TenantConfigError(
                    "ukv_buckets.inventory_offset muss Objekt oder Liste von Objekten sein"
                )
            seen_offset_pos: set = set()
            for entry in inv_entries:
                if not isinstance(entry, dict):
                    raise TenantConfigError("ukv_buckets.inventory_offset[]: Objekt erwartet")
                bkt = entry.get("bucket")
                if bkt not in bucket_ids:
                    raise TenantConfigError(
                        f"ukv_buckets.inventory_offset.bucket {bkt!r}: kein bekannter Bucket"
                    )
                for pid in entry.get("positions") or []:
                    if pid not in pos_ids:
                        raise TenantConfigError(
                            f"ukv_buckets.inventory_offset.positions: {pid!r} nicht in guv_positions"
                        )
                    # Doppelzählung: die Position würde einmal als Aufwand im
                    # Bucket und einmal als Aktivierungsabzug gezählt.
                    if pid in pm_keys:
                        raise TenantConfigError(
                            f"ukv_buckets.inventory_offset.positions: {pid!r} steht auch im "
                            f"position_mapping — das zählt die Position doppelt"
                        )
                    if any(s.get("position") == pid for s in (ukv.get("position_splits") or [])):
                        raise TenantConfigError(
                            f"ukv_buckets.inventory_offset.positions: {pid!r} steht auch in "
                            f"position_splits — das zählt die Position doppelt"
                        )
                    if pid in seen_offset_pos:
                        raise TenantConfigError(
                            f"ukv_buckets.inventory_offset: {pid!r} in mehreren Buckets "
                            f"— das zählt die Position doppelt"
                        )
                    seen_offset_pos.add(pid)

        # standard_costing (optional): Normalkalkulation je COGS-Block.
        # Objekt oder Liste von Objekten — je Block ein eigener Satz-Katalog.
        sc_raw = ukv.get("standard_costing")
        if isinstance(sc_raw, dict):
            sc_blocks = [sc_raw]
        elif isinstance(sc_raw, list):
            sc_blocks = sc_raw
        elif sc_raw:
            raise TenantConfigError(
                "ukv_buckets.standard_costing muss Objekt oder Liste von Objekten sein"
            )
        else:
            sc_blocks = []
        seen_sc_buckets: set = set()
        for sc in sc_blocks:
            if not isinstance(sc, dict):
                raise TenantConfigError("ukv_buckets.standard_costing[]: Objekt erwartet")
            if sc.get("bucket") in seen_sc_buckets:
                raise TenantConfigError(
                    f"ukv_buckets.standard_costing: Bucket {sc.get('bucket')!r} mehrfach "
                    f"kalkuliert — je Block genau ein Satz-Katalog"
                )
            seen_sc_buckets.add(sc.get("bucket"))
            for key in ("bucket", "variance_bucket"):
                if sc.get(key) not in bucket_ids:
                    raise TenantConfigError(
                        f"ukv_buckets.standard_costing.{key} {sc.get(key)!r}: kein bekannter Bucket"
                    )
            if sc["bucket"] == sc["variance_bucket"]:
                raise TenantConfigError(
                    "ukv_buckets.standard_costing: bucket und variance_bucket müssen "
                    "verschieden sein — sonst hebt sich die Verrechnung im selben Block auf"
                )
            # Basis: entweder eine GuV-Position oder ein roher Row-Key (z. B.
            # eine Umsatzart `revtype_<id>`). Genau eines von beiden.
            if sc.get("base_key"):
                if sc.get("base_position"):
                    raise TenantConfigError(
                        "ukv_buckets.standard_costing: base_key und base_position "
                        "schließen sich aus"
                    )
                rt_ids = {f"revtype_{rt['id']}" for rt in (raw.get("revenue_types") or [])}
                if sc["base_key"] not in rt_ids and sc["base_key"] not in pos_ids:
                    raise TenantConfigError(
                        f"ukv_buckets.standard_costing.base_key {sc['base_key']!r}: weder "
                        f"guv_position noch revtype_<id> (bekannt: {sorted(rt_ids)})"
                    )
            elif sc.get("base_position") not in pos_ids:
                raise TenantConfigError(
                    f"ukv_buckets.standard_costing.base_position "
                    f"{sc.get('base_position')!r} nicht in guv_positions"
                )
            try:
                share = float(sc.get("base_share", 1.0))
            except (TypeError, ValueError):
                raise TenantConfigError("ukv_buckets.standard_costing.base_share nicht numerisch")
            if not 0.0 < share <= 1.0:
                raise TenantConfigError(
                    f"ukv_buckets.standard_costing.base_share={share} muss in (0, 1] liegen"
                )
            surcharges = sc.get("surcharges") or []
            if not isinstance(surcharges, list) or not surcharges:
                raise TenantConfigError(
                    "ukv_buckets.standard_costing.surcharges muss nicht-leere Liste sein"
                )
            seen_sc: set = set()
            for i, s in enumerate(surcharges):
                if not isinstance(s, dict) or "id" not in s:
                    raise TenantConfigError(
                        f"ukv_buckets.standard_costing.surcharges[{i}].id fehlt"
                    )
                if s["id"] in seen_sc:
                    raise TenantConfigError(
                        f"ukv_buckets.standard_costing.surcharges: id {s['id']!r} doppelt"
                    )
                try:
                    float(s["rate"])
                except (TypeError, KeyError, ValueError):
                    raise TenantConfigError(
                        f"ukv_buckets.standard_costing.surcharges[{s['id']}].rate nicht numerisch"
                    )
                # `of` verweist auf "base" oder einen VORHER definierten Satz —
                # Vorwärtsreferenzen wären beim sequenziellen Rechnen still 0.
                ref = s.get("of") or "base"
                if ref != "base" and ref not in seen_sc:
                    raise TenantConfigError(
                        f"ukv_buckets.standard_costing.surcharges[{s['id']}].of={ref!r}: "
                        f"muss 'base' oder ein vorher definierter Satz sein"
                    )
                vb = s.get("variance_bucket")
                if vb is not None and vb not in bucket_ids:
                    raise TenantConfigError(
                        f"ukv_buckets.standard_costing.surcharges[{s['id']}].variance_bucket "
                        f"{vb!r}: kein bekannter Bucket"
                    )
                seen_sc.add(s["id"])

    # revenue_types (optional): zwei Varianten — entweder accounts-basiert
    # (ein Konten-Sub-Mapping innerhalb von Umsatzerlöse) oder share-basiert
    # (fixe Annahme über die Aufteilung, weil die Buchhaltung keine Spurung
    # nach Umsatzart kennt — typischer Fall: Steuerberater-Susa). Mischung
    # innerhalb eines Tenants ist nicht erlaubt — sonst wäre Σ unklar.
    rts = raw.get("revenue_types") or []
    if rts:
        if not isinstance(rts, list):
            raise TenantConfigError("revenue_types muss Liste sein")
        modes: set[str] = set()
        share_sum = 0.0
        for i, rt in enumerate(rts):
            if not isinstance(rt, dict) or "id" not in rt:
                raise TenantConfigError(f"revenue_types[{i}].id fehlt")
            if "share" in rt:
                modes.add("share")
                try:
                    sh = float(rt["share"])
                except (TypeError, ValueError):
                    raise TenantConfigError(f"revenue_types[{rt['id']}].share muss numerisch sein")
                if not (0.0 <= sh <= 1.0):
                    raise TenantConfigError(f"revenue_types[{rt['id']}].share={sh} außerhalb [0,1]")
                share_sum += sh
            elif "accounts" in rt:
                modes.add("accounts")
                if not isinstance(rt["accounts"], list) or not rt["accounts"]:
                    raise TenantConfigError(
                        f"revenue_types[{rt['id']}].accounts muss nicht-leere Liste sein"
                    )
            else:
                raise TenantConfigError(
                    f"revenue_types[{rt['id']}] braucht entweder 'share' oder 'accounts'"
                )
        if len(modes) > 1:
            raise TenantConfigError(
                "revenue_types: Mischung aus 'share' und 'accounts' nicht erlaubt"
            )
        if "share" in modes and abs(share_sum - 1.0) > 0.001:
            raise TenantConfigError(
                f"revenue_types: Σ share = {share_sum:.4f}, muss 1.0 sein (Toleranz 0.001)"
            )


# ─── Loader ────────────────────────────────────────────────────────────

_cache: dict[tuple[str, str], TenantConfig] = {}


def load_tenant(tenant_id: Optional[str] = None, variant: Optional[str] = None) -> TenantConfig:
    """
    Lädt und validiert `tenant.json`. Pro Prozess gecached per (tenant_id, variant).

    Nutzt `tenant_id`-Argument oder fällt auf `TENANT_ID` env var zurück;
    analog `variant` / `REPORTING_VARIANT` (leer = Prod-Build).
    """
    tid = (tenant_id or os.environ.get("TENANT_ID", "")).strip()
    if not tid:
        raise TenantConfigError("TENANT_ID env var nicht gesetzt (und kein tenant_id-Argument)")
    var = (variant if variant is not None else os.environ.get("REPORTING_VARIANT", "")).strip()
    # Cache-Key enthält die Variante: derselbe Tenant kann im selben Prozess
    # einmal als Prod- und einmal als Vorschau-Config gebraucht werden.
    ckey = (tid, var)
    if ckey in _cache:
        return _cache[ckey]

    raw_bytes, source = _resolve_source(tid)
    try:
        raw = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TenantConfigError(f"tenant.json JSON-Fehler ({source}): {exc}")

    if raw.get("tenant_id") != tid:
        raise TenantConfigError(
            f"tenant.json.tenant_id={raw.get('tenant_id')!r} != angeforderter TENANT_ID={tid!r}"
        )

    # Admin-UI-Saves kommen als separates JSON (reporting_overrides.json)
    # und werden vor der Validierung hereingemerged, damit Schema-Checks
    # auch die gemergeten Felder sehen.
    _apply_overrides(raw, tid)

    # Variant-Overlay NACH den Admin-Overrides: eine Vorschau-Variante soll
    # gezielt gewinnen (sie schaltet die noch nicht ausgerollte Sektion frei),
    # während der Admin weiterhin die Prod-Flags steuert.
    if var:
        _apply_variant(raw, var)

    _validate(raw)

    cfg = TenantConfig(
        tenant_id=raw["tenant_id"],
        company_name=raw["company_name"],
        locale=raw.get("locale", "de-DE"),
        currency=raw.get("currency", "EUR"),
        chart_of_accounts=raw.get("chart_of_accounts", "SKR03"),
        fiscal_year_start_month=int(raw.get("fiscal_year_start_month", 1)),
        branding=raw.get("branding") or {},
        features=raw.get("features") or {},
        entities=list(raw["entities"]),
        cost_centers=list(raw.get("cost_centers") or []),
        parameters=raw.get("parameters") or {},
        guv_positions=list(raw["guv_positions"]),
        balance_sheet_positions=list(raw.get("balance_sheet_positions") or []),
        revenue_types=list(raw.get("revenue_types") or []),
        ukv_buckets=raw.get("ukv_buckets") or {},
        ilv_rules=list(raw.get("ilv_rules") or []),
        consolidation=raw.get("consolidation") or {},
        opening_balances=raw.get("opening_balances") or {},
        personnel=raw.get("personnel") or {},
        legacy_overrides=list(raw.get("legacy_overrides") or []),
        dashboard_mapping=dict(raw.get("dashboard_mapping") or {}),
        dashboard_mode=_normalize_dashboard_mode(raw.get("dashboard_mode")),
        source=source,
        variant=var,
    )
    _cache[ckey] = cfg
    suffix = f", Variante {var!r}" if var else ""
    print(f"  ✓  tenant.json geladen: {cfg.tenant_id} ({source}{suffix})")
    return cfg
