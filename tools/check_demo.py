#!/usr/bin/env python3
"""
check_demo.py
-------------
Baut den Beispiel-Mandanten ``examples/demo-gmbh`` durch die ganze Kette
(SuSa → Pipeline → Dashboard), rendert das Dashboard headless in Chrome und
prüft die beiden Abstimmungszeilen:

  • Bilanz:   „Bilanz-Differenz (Aktiva − Passiva)“ ist in jedem Monat 0
  • Cashflow: „Abweichung zur Kasse“ ist in jedem Monat 0

Die Demo-Buchhaltung ist doppelt gebucht (tools/make_demo_tenant.py); jede
Abweichung ist deshalb ein Fehler in der Pipeline oder im Dashboard.

    python tools/check_demo.py          # Exit 1 bei Abweichung
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import golden_master as gm  # noqa: E402

CHECK_ROWS = ("Bilanz-Differenz", "Abweichung zur Kasse")
ZERO = {"", "–", "-", "0", "0,00", "-0,00", "−0,00"}


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="demo-") as tmp:
        work = Path(tmp)
        gm.copy_code(ROOT, work)
        shutil.copytree(ROOT / "examples", work / "tenants")
        env = {k: v for k, v in os.environ.items() if not k.startswith("REPORTING_")}
        env.update(
            REPORTING_TENANTS_ROOT=str(work / "tenants"),
            REPORTING_TENANTS_LAYOUT="flat",
            REPORTING_OUT=str(work / "_out"),
            PYTHONDONTWRITEBYTECODE="1",
        )
        res = subprocess.run(
            [sys.executable, "-c", gm._RUNNER, str(work)],
            cwd=str(work),
            env=env,
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            print(res.stdout[-3000:], res.stderr[-3000:])
            raise SystemExit("❌ Build der Demo fehlgeschlagen")
        n, problems = gm._render(work, work / "render", gm.DEFAULT_FREEZE)
        if problems or n == 0:
            raise SystemExit(f"❌ Rendern fehlgeschlagen: {problems or 'kein Dashboard'}")

        failures: list[str] = []
        checked = 0
        for f in sorted((work / "render").glob("*.json")):
            for view, tables in json.loads(f.read_text(encoding="utf-8")).items():
                if "error" in tables:
                    failures.append(f"{f.stem} {view}: JS-Fehler {tables['error']}")
                    continue
                for rows in tables.values():
                    for row in rows:
                        if row and any(row[0].startswith(c) for c in CHECK_ROWS):
                            checked += 1
                            bad = [c for c in row[1:] if c.strip() not in ZERO]
                            if bad:
                                failures.append(f"{f.stem} {view} {row[0]}: {', '.join(bad[:4])}")
        if checked < len(CHECK_ROWS):
            failures.append(
                f"nur {checked} Abstimmungszeilen gefunden, erwartet ≥ {len(CHECK_ROWS)}"
            )
        if failures:
            print("❌ Demo stimmt nicht ab:")
            for line in failures:
                print(f"   {line}")
            raise SystemExit(1)
        print(f"✓ Demo stimmt ab: {checked} Abstimmungszeilen, alle Monate 0")


if __name__ == "__main__":
    main()
