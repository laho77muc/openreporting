#!/usr/bin/env python3
"""
ingest_susa.py
--------------
Routet lose abgelegte SuSa-CSVs in den korrekten Entity-Ordner eines
Multi-Entity-Tenants — anhand der **Mandantennummer** im Dateinamen.

Hintergrund / Root Cause
========================
Die Pipeline liest SuSa-CSVs pro Entity aus ``Tenants/<tid>/susa/<entity>/``.
Welche Mandantennummer (2. Feld im Dateinamen ``SUSA_<berater>_<mandant>_…``)
zu welcher Entity gehört, war bisher *nirgends explizit* hinterlegt — die
Zuordnung steckte nur implizit darin, in welchem Ordner Bestandsdateien
zufällig lagen. Wer neue SuSa woanders ablegt (z. B. ~/Downloads), dessen
Dateien wurden von nichts einsortiert und tauchten im Dashboard nie auf.

Dieses Script macht die Zuordnung deterministisch:
  • Primärquelle: ``tenant.json::entities[].susa_mandant`` (SSoT).
  • Fallback: aus vorhandenen ``susa/<entity>/SUSA_*``-Dateien gelernt
    (jeder Entity-Ordner enthält genau eine Mandantennummer).

Aufruf
======
    # Default: ~/Downloads, mit Dry-Run vorab
    python scripts/ingest_susa.py --tenant <mandant> --dry-run
    python scripts/ingest_susa.py --tenant <mandant>

    # Andere Quelle (Datei oder Verzeichnis)
    python scripts/ingest_susa.py --tenant <mandant> --src ~/Downloads
    python scripts/ingest_susa.py --tenant <mandant> --src ./SUSA_10000_1_20260101_4.csv

Verhalten
=========
  • Nur Dateinamen, die ``SUSA_FILENAME_RE`` matchen, werden betrachtet.
  • Header-Check ("Summen- und Saldenliste") wie im Upload-Endpoint.
  • Unbekannte Mandantennummer → übersprungen + Warnung (nie raten).
  • Idempotent: identische Zieldatei → skip; abweichend → ersetzt (mit Hinweis).
  • Move (nicht Copy), damit die Quelle (Downloads) nicht zumüllt; mit
    ``--keep`` wird kopiert.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

BASE_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(BASE_DIR))

from pipeline._paths import tenant_susa_root  # noqa: E402
from pipeline.susa_fetch import SUSA_FILENAME_RE  # noqa: E402
from pipeline.tenant_config import TenantConfigError, load_tenant  # noqa: E402

SUSA_HEADER = "Summen- und Saldenliste"


def _mandant_from_name(name: str) -> str | None:
    """``SUSA_<berater>_<mandant>_<date>_<month>[ _pf].csv`` → mandant."""
    if not SUSA_FILENAME_RE.match(name):
        return None
    return name.split("_")[2]


def build_mandant_map(tenant) -> dict[str, str]:
    """mandant → entity_id. SSoT (tenant.json) zuerst, dann aus Dateien gelernt."""
    mapping: dict[str, str] = {}
    for ent in tenant.entities:
        mand = str(ent.get("susa_mandant") or "").strip()
        if mand:
            mapping[mand] = ent["id"]

    # Fallback/Ergänzung: aus vorhandenen Entity-Ordnern lernen.
    susa_root = tenant_susa_root(tenant.tenant_id)
    for ent in tenant.entities:
        ent_dir = susa_root / ent["id"]
        if not ent_dir.is_dir():
            continue
        for p in ent_dir.glob("SUSA_*.csv"):
            mand = _mandant_from_name(p.name)
            if mand and mand not in mapping:
                mapping[mand] = ent["id"]
    return mapping


def _looks_like_susa(path: Path) -> bool:
    try:
        head = path.read_bytes()[:512].decode("utf-8-sig", errors="replace")
    except OSError:
        return False
    return SUSA_HEADER in head


def _iter_sources(src: Path):
    if src.is_dir():
        yield from sorted(src.glob("SUSA_*.csv"))
    elif src.is_file():
        yield src


def ingest(tenant_id: str, src: Path, *, dry_run: bool, keep: bool) -> dict:
    tenant = load_tenant(tenant_id)
    mapping = build_mandant_map(tenant)
    susa_root = tenant_susa_root(tenant_id)

    stats = {"moved": 0, "unchanged": 0, "replaced": 0, "skipped": 0}
    for path in _iter_sources(src):
        name = path.name
        mand = _mandant_from_name(name)
        if mand is None:
            print(f"  ⏭  {name}: kein gültiges SuSa-Schema — übersprungen")
            stats["skipped"] += 1
            continue
        if not _looks_like_susa(path):
            print(f"  ⏭  {name}: Header '{SUSA_HEADER}' fehlt — übersprungen")
            stats["skipped"] += 1
            continue
        entity = mapping.get(mand)
        if entity is None:
            print(
                f"  ⚠  {name}: Mandant {mand} unbekannt — kein Entity-Mapping "
                f"(in tenant.json susa_mandant ergänzen). Übersprungen."
            )
            stats["skipped"] += 1
            continue

        dst_dir = susa_root / entity
        dst = dst_dir / name
        existed = dst.exists()
        if existed and dst.read_bytes() == path.read_bytes():
            print(f"  =  {name}: bereits in {entity}/ (identisch)")
            stats["unchanged"] += 1
            continue
        verb = "ersetzt" if existed else "→"
        print(f"  {verb}  {name}: Mandant {mand} → {entity}/")
        if not dry_run:
            dst_dir.mkdir(parents=True, exist_ok=True)
            if keep:
                shutil.copy2(path, dst)
            else:
                shutil.move(str(path), str(dst))
        stats["replaced" if existed else "moved"] += 1

    action = "Würde einsortieren" if dry_run else "Einsortiert"
    print(
        f"\n{action}: {stats['moved']} neu, {stats['replaced']} ersetzt, "
        f"{stats['unchanged']} unverändert, {stats['skipped']} übersprungen."
    )
    return stats


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--tenant", required=True, help="Mandanten-ID (z. B. demo-gmbh)")
    ap.add_argument(
        "--src",
        default=str(Path.home() / "Downloads"),
        help="Quell-Verzeichnis oder einzelne CSV (default: ~/Downloads)",
    )
    ap.add_argument("--dry-run", action="store_true", help="Nur anzeigen, nichts verschieben")
    ap.add_argument("--keep", action="store_true", help="Quelle kopieren statt verschieben")
    args = ap.parse_args()

    src = Path(args.src).expanduser()
    if not src.exists():
        print(f"Quelle nicht gefunden: {src}", file=sys.stderr)
        return 2
    try:
        ingest(args.tenant, src, dry_run=args.dry_run, keep=args.keep)
    except TenantConfigError as exc:
        print(f"Tenant-Fehler: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
