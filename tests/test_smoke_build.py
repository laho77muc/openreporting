"""End-to-End-Smoke-Test: kompletter Build der Beispiel-Mandanten aus
``examples/``. Schützt gegen Regressionen, die nur beim Zusammenspiel
mehrerer Module sichtbar werden (z. B. tenant_config + susa_reader +
build_dashboard). Läuft auch in der CI.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _has_susa_data(tenants_root: Path, tid: str) -> bool:
    """Hat dieser Tenant überhaupt SuSa-CSVs auf der Platte?"""
    susa = tenants_root / tid / "susa"
    if not susa.is_dir():
        return False
    for path in susa.rglob("SUSA_*.csv"):
        return True
    return False


EXAMPLES = REPO_ROOT / "examples"


@pytest.mark.parametrize("tenant_id", sorted(p.parent.name for p in EXAMPLES.glob("*/tenant.json")))
def test_build_all_tenants_only(tmp_path, tenant_id):
    """`scripts.build_all_tenants --only <tid>` läuft fehlerfrei durch und
    schreibt mindestens ein index.html."""
    assert _has_susa_data(EXAMPLES, tenant_id), f"keine SuSa-Daten für {tenant_id}"

    env = {k: v for k, v in os.environ.items() if not k.startswith("REPORTING_")}
    env["REPORTING_OUT"] = str(tmp_path)
    env["REPORTING_TENANTS_ROOT"] = str(EXAMPLES)
    env["REPORTING_TENANTS_LAYOUT"] = "flat"

    res = subprocess.run(
        [sys.executable, "-m", "scripts.build_all_tenants", "--only", tenant_id],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert res.returncode == 0, f"build failed: {res.stdout}\n{res.stderr}"

    index_files = list(tmp_path.rglob("index.html"))
    assert index_files, f"kein index.html erzeugt unter {tmp_path}"
    # mindestens das Tenant-Root-Redirect + ein Entity-Dashboard
    assert len(index_files) >= 2
