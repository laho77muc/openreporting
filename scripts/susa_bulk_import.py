#!/usr/bin/env python3
"""
susa_bulk_import.py
-------------------
Spielt einen Stapel SuSa-CSVs der Steuerberatung in einen Tenant ein —
mit erweiterter Plausibilisierung vorab und einem Rückweg.

Ersatz für den Einzel-Upload im Admin, wenn mehrere Gesellschaften und
Monate auf einmal kommen. Drei Schritte:

    plan      prüft den Stapel gegen den Bestand, schreibt nichts
    leermonat erzeugt eine Ersatz-SuSa für einen Monat ohne Buchungen
    apply     sichert alles, was berührt wird, und schreibt dann
    rollback  stellt den Stand vor einem apply wieder her

Aufruf (im Container mit ``/data``-Mount oder lokal mit
``REPORTING_TENANTS_ROOT``):

    python scripts/susa_bulk_import.py plan  --tenant <mandant> --src ./SuSa
    python scripts/susa_bulk_import.py apply --tenant <mandant> --src ./SuSa \\
        --supersede --map 2=OPE
    python scripts/susa_bulk_import.py rollback --tenant <mandant> \\
        --backup <tenant>/susa_import_backups/<zeitstempel>

Prüfungen (Fehler blockieren ``apply``, Hinweise nicht):

  Datei      Dateiname-Schema, Kopfzeile (Berater/Mandant, Wirtschaftsjahr,
             Monat) passt zum Dateinamen.
  Routing    Mandant → Entity über tenant.json ``susa_mandant``, gelernte
             Bestandsdateien oder ``--map``. Unbekannt → Fehler, nie raten.
  Summen     Sachkonten: EB, Monat, kumuliert und Saldo je Soll = Haben.
             Personenkonten (≥ 5 Stellen) sind über die Sammelkonten schon
             enthalten und bleiben außen vor.
  Zeile      EB + kumulierter Verkehr = Saldo je Konto.
  Kette      gegen den Vormonat (neu oder Bestand, gleicher Mandant und
             Wirtschaftsjahr): EB unverändert, kum(M-1) + Monat(M) = kum(M).
             Fehlt ein Monat, wird sein Verkehr aus der Kette abgeleitet.
  Konflikt   andere Ist-Datei derselben Entity und Periode (z. B. alter
             Platzhalter-Mandant) — der Reader würde beide addieren. Mit
             ``--supersede`` werden sie beim apply entfernt (gesichert).
  Ersatz     gleichnamige Bestandsdatei mit anderem Inhalt: Abweichung
             der Erfolgskonten wird beziffert.
  Mapping    Erfolgskonten mit Bewegung, die keiner GuV-/Bilanzposition
             zugeordnet sind.
  Ausreißer  Erträge/Aufwendungen des Monats gegen den Median der
             bisherigen Ist-Monate der Entity (Faktor > 3 → Hinweis).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import statistics
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(BASE_DIR))

from pipeline._paths import tenant_dir, tenant_susa_root  # noqa: E402
from pipeline.position_mapper import apply_mapping  # noqa: E402
from pipeline.susa_fetch import SUSA_FILENAME_RE  # noqa: E402
from pipeline.susa_reader import read_susa_file  # noqa: E402
from pipeline.tenant_config import TenantConfigError, load_tenant  # noqa: E402

BACKUP_DIRNAME = "susa_import_backups"
CENT = 0.005
OUTLIER_FACTOR = 3.0


# ── Dateiname / Kopf ──────────────────────────────────────────────────


@dataclass
class SusaName:
    berater: str
    mandant: str
    wj_start: str  # YYYYMMDD
    month: int
    proforma: bool

    @classmethod
    def parse(cls, name: str) -> SusaName | None:
        if not SUSA_FILENAME_RE.match(name):
            return None
        parts = name[: -len(".csv")].split("_")
        return cls(parts[1], parts[2], parts[3], int(parts[4]), len(parts) > 5)

    @property
    def wj_key(self) -> tuple[str, str]:
        return (self.mandant, self.wj_start)


def _read_header(path: Path) -> dict:
    lines = path.read_text("utf-8-sig").splitlines()
    out = {"title": lines[0].strip() if lines else ""}
    if len(lines) > 1:
        cols = [c.strip().strip('"') for c in lines[1].split(";")]
        out.update(
            firma=cols[0],
            berater=cols[1] if len(cols) > 1 else "",
            mandant=cols[2] if len(cols) > 2 else "",
        )
    if len(lines) > 4:
        cols = [c.strip() for c in lines[4].split(";")]
        out.update(wj=cols[1] if len(cols) > 1 else "", zeitraum=cols[2] if len(cols) > 2 else "")
    return out


def _is_sachkonto(konto: str) -> bool:
    return len(konto.split()[0]) <= 4


def _signed(acc: dict, soll: str, haben: str) -> float:
    return acc.get(soll, 0.0) - acc.get(haben, 0.0)


# Kumulierter Verkehr (Spalten "Januar - M") wird vom Reader nicht gelesen;
# für die Kettenprüfung leiten wir ihn aus Saldo − EB her, was bei
# zeilenweise stimmiger Datei identisch ist (Zeilenprüfung läuft vorher).
def _cum(acc: dict) -> float:
    return _signed(acc, "saldo_soll", "saldo_haben") - _signed(acc, "eb_soll", "eb_haben")


def _raw_rows(path: Path) -> dict[str, list[float]]:
    """Konto → [EB S, EB H, Monat S, Monat H, kum S, kum H, Saldo S, Saldo H]."""

    def num(s: str) -> float:
        s = s.strip().strip('"').strip()
        return float(s.replace(".", "").replace(",", ".")) if s else 0.0

    rows: dict[str, list[float]] = {}
    for line in path.read_text("utf-8-sig").splitlines()[7:]:
        parts = line.split(";")
        if len(parts) < 10:
            continue
        konto = " ".join(parts[0].strip().strip('"').split())
        if not konto[:1].isdigit():
            continue
        vals = [num(x) for x in parts[2:10]]
        rows[konto] = [a + b for a, b in zip(rows.get(konto, [0.0] * 8), vals)]
    return rows


# ── Befunde ───────────────────────────────────────────────────────────


@dataclass
class Item:
    src: Path
    name: SusaName
    entity: str | None = None
    target: Path | None = None
    action: str = ""  # neu | ersetzt | unveraendert
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    supersedes: list[Path] = field(default_factory=list)


def build_mandant_map(tenant, susa_root: Path, overrides: dict[str, str]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for ent in tenant.entities:
        mand = str(ent.get("susa_mandant") or "").strip()
        if mand:
            mapping[mand] = ent["id"]
    for ent in tenant.entities:
        for p in sorted((susa_root / ent["id"]).glob("SUSA_*.csv")):
            n = SusaName.parse(p.name)
            if n and n.mandant not in mapping:
                mapping[n.mandant] = ent["id"]
    for mand, eid in overrides.items():
        if eid not in tenant.entity_ids():
            raise SystemExit(f"--map {mand}={eid}: Entity unbekannt ({tenant.entity_ids()})")
        mapping[mand] = eid
    return mapping


def _check_file(item: Item) -> None:
    n, path = item.name, item.src
    head = _read_header(path)
    if "Summen- und Saldenliste" not in head.get("title", ""):
        item.errors.append("Kopf 'Summen- und Saldenliste' fehlt")
        return
    if (head.get("berater"), head.get("mandant")) != (n.berater, n.mandant):
        item.errors.append(
            f"Kopf nennt Berater/Mandant {head.get('berater')}/{head.get('mandant')}, "
            f"Dateiname {n.berater}/{n.mandant}"
        )
    wj = head.get("wj", "")
    if wj.replace(".", "") != n.wj_start[6:] + n.wj_start[4:6] + n.wj_start[:4]:
        item.errors.append(f"Wirtschaftsjahr im Kopf {wj} ≠ Dateiname {n.wj_start}")
    parsed = read_susa_file(path)
    if parsed["month"] != n.month:
        item.errors.append(f"Kopf-Zeitraum {head.get('zeitraum')} ≠ Monat {n.month} im Dateinamen")

    rows = _raw_rows(path)
    if not rows:
        # Platzhalter für Gesellschaften ohne Buchhaltung (z. B. OPD vor dem Closing)
        item.notes.append("keine Kontenzeilen — Platzhalter ohne Buchungen")
        return
    sach = {k: v for k, v in rows.items() if _is_sachkonto(k)}
    for i, label in ((0, "EB"), (2, "Monat"), (4, "kumuliert"), (6, "Saldo")):
        delta = sum(v[i] - v[i + 1] for v in sach.values())
        if abs(delta) > CENT:
            item.errors.append(f"Sachkonten {label}: Soll − Haben = {delta:,.2f}")
    bad = [k for k, v in rows.items() if abs((v[0] - v[1] + v[4] - v[5]) - (v[6] - v[7])) > CENT]
    if bad:
        item.errors.append(f"EB + Verkehr ≠ Saldo bei {len(bad)} Konten: {', '.join(bad[:5])}")
    n_pers = len(rows) - len(sach)
    if n_pers:
        item.notes.append(f"{n_pers} Personenkonten (über Sammelkonten bereits enthalten)")
    item.notes.append(f"{head.get('firma')}, {head.get('zeitraum')}, {len(rows)} Konten")


def _deltas(diffs: dict[str, float]) -> str:
    """Abweichungen je Konto, Erfolgskonten zuerst, mit Betrag (Soll positiv)."""
    hits = {k: v for k, v in diffs.items() if abs(v) > CENT}
    guv = sorted(
        (k for k in hits if _is_sachkonto(k) and 4000 <= int(k.split()[0]) <= 8999),
        key=lambda k: -abs(hits[k]),
    )
    rest = sorted((k for k in hits if k not in guv), key=lambda k: -abs(hits[k]))
    parts = []
    if guv:
        parts.append("GuV " + ", ".join(f"{k} {hits[k]:+,.2f}" for k in guv))
    if rest:
        parts.append("Bilanz/Personen " + ", ".join(f"{k} {hits[k]:+,.2f}" for k in rest))
    return " · ".join(parts)


def _chain(items_by_key: dict, existing_by_key: dict) -> None:
    """Kettenprüfung je (Mandant, WJ) über neue und vorhandene Ist-Dateien."""
    for key, new in items_by_key.items():
        files: dict[int, tuple[Path, Item | None]] = {
            m: (p, None) for m, p in existing_by_key.get(key, {}).items()
        }
        for it in new:
            files[it.name.month] = (it.src, it)
        months = sorted(files)
        parsed = {m: read_susa_file(files[m][0])["accounts"] for m in months}
        for prev, cur in zip(months, months[1:]):
            item = files[cur][1]
            prev_item = files[prev][1]
            if item is None and prev_item is None:
                continue  # Bestand gegen Bestand interessiert hier nicht
            target = item or prev_item
            a, b = parsed[prev], parsed[cur]
            eb_diff = {
                k: _signed(b.get(k, {}), "eb_soll", "eb_haben")
                - _signed(a.get(k, {}), "eb_soll", "eb_haben")
                for k in set(a) | set(b)
            }
            if any(abs(v) > CENT for v in eb_diff.values()):
                target.errors.append(
                    f"EB weicht zwischen Monat {prev} und {cur} ab: {_deltas(eb_diff)}"
                )
            if cur == prev + 1:
                # Δ = was in Monaten ≤ prev nachgebucht wurde, seit die
                # Vormonatsdatei exportiert ist (Soll positiv)
                broken = {
                    k: _cum(b.get(k, {}))
                    - _signed(b.get(k, {}), "period_soll", "period_haben")
                    - _cum(a.get(k, {}))
                    for k in set(a) | set(b)
                }
                if any(abs(v) > CENT for v in broken.values()):
                    target.errors.append(
                        f"Kette Monat {prev}→{cur} bricht (rückwirkend gebucht?): {_deltas(broken)}"
                    )
            else:
                gap = [
                    (
                        k,
                        _cum(b.get(k, {}))
                        - _cum(a.get(k, {}))
                        - _signed(b.get(k, {}), "period_soll", "period_haben"),
                    )
                    for k in set(a) | set(b)
                ]
                moved = [(k, v) for k, v in gap if abs(v) > CENT]
                missing = ", ".join(str(m) for m in range(prev + 1, cur))
                if moved:
                    target.errors.append(
                        f"Monat {missing} fehlt und hatte Buchungen auf {len(moved)} Konten "
                        f"({', '.join(k for k, _ in sorted(moved)[:5])})"
                    )
                else:
                    target.notes.append(
                        f"Monat {missing} fehlt; laut Kette ohne Buchungen — der Monat "
                        "fällt im Dashboard auf Plan/_pf zurück"
                    )


def _pl_summary(tenant, entity: str, accounts: dict, year: int, month: int) -> dict:
    return apply_mapping(
        accounts,
        entity,
        year,
        month,
        tenant.guv_positions,
        tenant.balance_sheet_positions,
        tenant.legacy_overrides,
    )


def plan(tenant_id: str, src: Path, overrides: dict[str, str], supersede: bool) -> list[Item]:
    tenant = load_tenant(tenant_id)
    susa_root = tenant_susa_root(tenant_id)
    mapping = build_mandant_map(tenant, susa_root, overrides)
    multi = len(tenant.entity_ids()) > 1

    items: list[Item] = []
    for path in sorted(src.glob("*.csv")) if src.is_dir() else [src]:
        n = SusaName.parse(path.name)
        if n is None:
            print(f"  ⏭  {path.name}: kein SuSa-Dateiname, übersprungen")
            continue
        it = Item(src=path, name=n)
        items.append(it)
        _check_file(it)
        it.entity = mapping.get(n.mandant)
        if it.entity is None:
            it.errors.append(
                f"Mandant {n.mandant} keiner Entity zugeordnet — tenant.json susa_mandant "
                f"pflegen oder --map {n.mandant}=<ENTITY>"
            )
            continue
        ent_dir = susa_root / it.entity if multi else susa_root
        it.target = ent_dir / path.name
        if not it.target.exists():
            it.action = "neu"
        elif it.target.read_bytes() == path.read_bytes():
            it.action = "unveraendert"
        else:
            it.action = "ersetzt"

    # Bestand je Entity einlesen (nur Ist)
    existing_ist: dict[str, list[tuple[Path, SusaName]]] = {}
    for eid in {it.entity for it in items if it.entity}:
        ent_dir = susa_root / eid if multi else susa_root
        existing_ist[eid] = [
            (p, n)
            for p in sorted(ent_dir.glob("SUSA_*.csv"))
            if (n := SusaName.parse(p.name)) and not n.proforma
        ]

    # Konflikte: andere Ist-Datei derselben Entity + Periode
    for it in items:
        if not it.entity or it.name.proforma:
            continue
        year = read_susa_file(it.src)["year"]
        for p, n in existing_ist[it.entity]:
            if p.name == it.src.name or n.month != it.name.month:
                continue
            if read_susa_file(p)["year"] != year:
                continue
            if supersede:
                it.supersedes.append(p)
                it.notes.append(f"löst {p.name} ab (wird gesichert und entfernt)")
            else:
                it.errors.append(
                    f"{p.name} belegt dieselbe Periode — der Reader würde addieren "
                    "(--supersede entfernt die alte Datei)"
                )

    # Restbestand eines abgelösten Mandanten ohne Nachfolgedatei
    if supersede:
        for eid, files in existing_ist.items():
            new_mands = {it.name.mandant for it in items if it.entity == eid}
            covered = {p for it in items for p in it.supersedes}
            for p, n in files:
                if n.mandant not in new_mands and p not in covered:
                    host = next(it for it in items if it.entity == eid)
                    host.errors.append(
                        f"{p.name} (Mandant {n.mandant}) bliebe ohne Nachfolger neben "
                        f"Mandant {host.name.mandant} stehen — klären, ob löschen oder behalten"
                    )

    # Kette
    by_key: dict[tuple[str, str], list[Item]] = {}
    for it in items:
        if it.entity and not it.name.proforma:
            by_key.setdefault(it.name.wj_key, []).append(it)
    existing_by_key: dict[tuple[str, str], dict[int, Path]] = {}
    for files in existing_ist.values():
        for p, n in files:
            existing_by_key.setdefault(n.wj_key, {})[n.month] = p
    _chain(by_key, existing_by_key)

    # Mapping, Ersatz-Differenz, Ausreißer
    for it in items:
        if not it.entity:
            continue
        parsed = read_susa_file(it.src)
        res = _pl_summary(tenant, it.entity, parsed["accounts"], parsed["year"], parsed["month"])
        # Im selben Monat gebucht und storniert → keine GuV-Wirkung, nur Hinweis
        unmapped = res["unmapped_accounts"]
        wirksam = [a for a in unmapped if abs(a["period_soll"] - a["period_haben"]) > CENT]
        neutral = [a for a in unmapped if a not in wirksam]
        if wirksam:
            konten = ", ".join(
                f"{a['nr']} {a['name'][:25]} ({a['period_soll'] - a['period_haben']:+,.2f})"
                for a in wirksam[:6]
            )
            it.errors.append(f"{len(wirksam)} Erfolgskonten ohne Position: {konten}")
        if neutral:
            konten = ", ".join(f"{a['nr']} {a['name'][:25]}" for a in neutral)
            it.notes.append(f"ohne Position, aber im Monat ausgeglichen: {konten}")
        summ = res["summary"]
        ert, auf = summ.get("total_ertraege_eur", 0.0), summ.get("total_aufwendungen_eur", 0.0)
        it.notes.append(f"Erträge {ert:,.2f} · Aufwendungen {auf:,.2f}")

        if it.action == "ersetzt":
            old = read_susa_file(it.target)
            old_res = _pl_summary(tenant, it.entity, old["accounts"], old["year"], old["month"])
            o = old_res["summary"]
            it.notes.append(
                f"ersetzt Bestand: Erträge {o.get('total_ertraege_eur', 0):,.2f} → {ert:,.2f}, "
                f"Aufwendungen {o.get('total_aufwendungen_eur', 0):,.2f} → {auf:,.2f}"
            )

        hist = []
        for p, n in existing_ist.get(it.entity, []):
            if p in it.supersedes or n.mandant != it.name.mandant:
                continue
            h = read_susa_file(p)
            s = _pl_summary(tenant, it.entity, h["accounts"], h["year"], h["month"])["summary"]
            hist.append((s.get("total_ertraege_eur", 0.0), s.get("total_aufwendungen_eur", 0.0)))
        if len(hist) >= 3:
            for label, val, med in (
                ("Erträge", ert, statistics.median(h[0] for h in hist)),
                ("Aufwendungen", auf, statistics.median(h[1] for h in hist)),
            ):
                if med and (
                    abs(val) > OUTLIER_FACTOR * abs(med) or abs(val) * OUTLIER_FACTOR < abs(med)
                ):
                    it.notes.append(f"⚠ {label} {val:,.2f} weit weg vom Median {med:,.2f}")
    return items


def print_plan(items: list[Item]) -> int:
    n_err = 0
    for it in items:
        mark = "✗" if it.errors else "✓"
        print(f"\n{mark} {it.src.name} → {it.entity or '?'} [{it.action or '-'}]")
        for e in it.errors:
            print(f"    FEHLER  {e}")
        for n in it.notes:
            print(f"    hinweis {n}")
        n_err += bool(it.errors)
    counts = {a: sum(1 for i in items if i.action == a) for a in ("neu", "ersetzt", "unveraendert")}
    removed = sum(len(i.supersedes) for i in items)
    print(
        f"\n{len(items)} Dateien: {counts['neu']} neu, {counts['ersetzt']} ersetzt, "
        f"{counts['unveraendert']} unverändert, {removed} abgelöst · {n_err} mit Fehlern"
    )
    return n_err


# ── apply / rollback ─────────────────────────────────────────────────


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def apply(tenant_id: str, items: list[Item], actor: str) -> Path:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    root = tenant_dir(tenant_id)
    backup = root / BACKUP_DIRNAME / ts
    (backup / "files").mkdir(parents=True)
    manifest = {"tenant": tenant_id, "created_at": ts, "actor": actor, "changes": []}

    def save_original(p: Path) -> str:
        rel = p.relative_to(root)
        dst = backup / "files" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dst)
        return str(rel)

    # Erst komplett sichern, dann schreiben — bricht etwas ab, ist die
    # Sicherung trotzdem vollständig.
    for it in items:
        if it.action == "unveraendert":
            continue
        entry = {
            "path": str(it.target.relative_to(root)),
            "action": it.action,
            "new_sha256": _sha(it.src),
        }
        if it.action == "ersetzt":
            entry["old_sha256"] = _sha(it.target)
            save_original(it.target)
        manifest["changes"].append(entry)
        for p in it.supersedes:
            manifest["changes"].append(
                {
                    "path": str(p.relative_to(root)),
                    "action": "entfernt",
                    "old_sha256": _sha(p),
                    "superseded_by": it.src.name,
                }
            )
            save_original(p)
    (backup / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False))

    for it in items:
        if it.action == "unveraendert":
            continue
        it.target.parent.mkdir(parents=True, exist_ok=True)
        tmp = it.target.with_suffix(".csv.tmp")
        shutil.copyfile(it.src, tmp)
        tmp.replace(it.target)
        for p in it.supersedes:
            p.unlink(missing_ok=True)
    return backup


def rollback(tenant_id: str, backup: Path, force: bool) -> int:
    root = tenant_dir(tenant_id)
    manifest = json.loads((backup / "manifest.json").read_text())
    if manifest["tenant"] != tenant_id:
        raise SystemExit(f"Sicherung gehört zu Tenant {manifest['tenant']}, nicht {tenant_id}")

    # Vorab prüfen, ob seit dem Import jemand die Dateien angefasst hat
    drift = []
    for ch in manifest["changes"]:
        p = root / ch["path"]
        if ch["action"] in ("neu", "ersetzt"):
            if not p.exists() or _sha(p) != ch["new_sha256"]:
                drift.append(f"{ch['path']} wurde seit dem Import geändert oder gelöscht")
        elif ch["action"] == "entfernt" and p.exists():
            drift.append(f"{ch['path']} existiert wieder")
    if drift and not force:
        for d in drift:
            print(f"  ⚠ {d}")
        print("Abbruch. Mit --force trotzdem zurückrollen (überschreibt diese Änderungen).")
        return 1

    for ch in reversed(manifest["changes"]):
        p = root / ch["path"]
        if ch["action"] == "neu":
            p.unlink(missing_ok=True)
            print(f"  − {ch['path']}")
        else:
            shutil.copy2(backup / "files" / ch["path"], p)
            print(f"  ↺ {ch['path']}")
    (backup / "ROLLED_BACK").write_text(datetime.now(timezone.utc).isoformat())
    return 0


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


def leermonat(src: Path, month: int, out_dir: Path) -> Path:
    """Ersatz-SuSa für einen Monat ohne Buchungen aus der Vormonatsdatei.

    DATEV liefert für Monate ohne Buchungen keine SuSa; ohne Ist-Datei fällt
    der Monat aufs Planfile zurück und die Konsolidierung wird für alle
    Gesellschaften zur Prognose. Kumulierte Werte und Salden bleiben stehen,
    die Monatsspalten werden geleert, Kopf und Spaltennamen umbenannt.
    """
    n = SusaName.parse(src.name)
    if n is None or n.proforma:
        raise SystemExit(f"{src.name}: keine Ist-SuSa")
    if month != n.month + 1:
        raise SystemExit(f"{src.name}: Monat {month} folgt nicht auf {n.month}")
    alt, neu = MONATE[n.month - 1], MONATE[month - 1]
    text = src.read_bytes().decode("utf-8-sig")
    eol = "\r\n" if "\r\n" in text else "\n"  # DATEV: CRLF, Platzhalter teils LF
    lines = text.split(eol)
    lines[0] = lines[0].replace(f"{alt} ", f"{neu} ")
    cols = lines[1].split(";")
    cols[3] = datetime.now().strftime("%d.%m.%Y %H:%M") + " Uhr"
    lines[1] = ";".join(cols)
    lines[4] = lines[4].replace(f";{alt} ", f";{neu} ")
    head = lines[6].split(";")
    von = head[6].split(" - ")[0]
    head[4:10] = [
        f"{neu} Soll",
        f"{neu} Haben",
        f"{von} - {neu} Soll",
        f"{von} - {neu} Haben",
        f"Saldo per {neu} Soll",
        f"Saldo per {neu} Haben",
    ]
    lines[6] = ";".join(head)
    for i in range(7, len(lines)):
        c = lines[i].split(";")
        if len(c) >= 10:
            c[4] = c[5] = ""
            lines[i] = ";".join(c)
    if neu not in lines[0] or neu not in lines[4]:
        raise SystemExit(f"{src.name}: Kopf ließ sich nicht umbenennen")
    dst = out_dir / src.name.replace(f"_{n.month}.csv", f"_{month}.csv")
    dst.write_bytes(("\ufeff" + eol.join(lines)).encode("utf-8"))
    return dst


def _trigger(url: str, tenant_id: str) -> None:
    import urllib.request

    req = urllib.request.Request(
        url,
        data=json.dumps({"source": "susa-bulk-import", "tenant": tenant_id}).encode(),
        headers={"content-type": "application/json"},
        method="POST",
    )
    try:
        urllib.request.urlopen(req, timeout=5)
        print(f"Rebuild angestoßen: {url}")
    except OSError as exc:
        print(f"⚠ Rebuild-Trigger fehlgeschlagen ({exc}) — manuell anstoßen")


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("plan", "apply"):
        p = sub.add_parser(name)
        p.add_argument("--tenant", required=True)
        p.add_argument("--src", required=True, help="Ordner oder einzelne CSV")
        p.add_argument("--map", action="append", default=[], metavar="MANDANT=ENTITY")
        p.add_argument(
            "--supersede",
            action="store_true",
            help="andere Ist-Dateien derselben Entity+Periode ablösen",
        )
    ap_apply = sub.choices["apply"]
    ap_apply.add_argument("--actor", default="susa_bulk_import")
    ap_apply.add_argument("--trigger-url", default="", help="Worker-/trigger-URL für den Rebuild")
    lm = sub.add_parser("leermonat", help="Ersatz-SuSa für einen Monat ohne Buchungen")
    lm.add_argument("--from", dest="src", required=True, help="Ist-SuSa des Vormonats")
    lm.add_argument("--month", type=int, required=True)
    lm.add_argument("--out", default=".", help="Zielordner")
    rb = sub.add_parser("rollback")
    rb.add_argument("--tenant", required=True)
    rb.add_argument("--backup", required=True, help="Pfad der Sicherung aus apply")
    rb.add_argument("--force", action="store_true")
    rb.add_argument("--trigger-url", default="")
    args = ap.parse_args()

    try:
        if args.cmd == "leermonat":
            print(leermonat(Path(args.src), args.month, Path(args.out)))
            return 0
        if args.cmd == "rollback":
            rc = rollback(args.tenant, Path(args.backup), args.force)
            if rc == 0 and args.trigger_url:
                _trigger(args.trigger_url, args.tenant)
            return rc

        overrides = dict(m.split("=", 1) for m in args.map)
        items = plan(args.tenant, Path(args.src).expanduser(), overrides, args.supersede)
        n_err = print_plan(items)
        if args.cmd == "plan":
            return 1 if n_err else 0
        if n_err:
            print("\nNichts geschrieben: erst die Fehler klären.")
            return 1
        backup = apply(args.tenant, items, args.actor)
        print(f"\nGeschrieben. Sicherung: {backup}")
        print(f"Rückweg: susa_bulk_import.py rollback --tenant {args.tenant} --backup {backup}")
        if args.trigger_url:
            _trigger(args.trigger_url, args.tenant)
        return 0
    except TenantConfigError as exc:
        print(f"Tenant-Fehler: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
