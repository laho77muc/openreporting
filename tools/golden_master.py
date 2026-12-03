#!/usr/bin/env python3
"""
golden_master.py
----------------
Referenzstand der Reporting-Ergebnisse einfrieren und spätere Code-Stände
dagegen prüfen. Abnahme für jeden Umbau der Pipeline (OpenReporting-Migration):
gleiche Eingangsdaten + neuer Code ⇒ dieselben Zahlen, auf den Cent.

Drei Schritte:

    # 1. Eingangsdaten einfrieren (tenant.json, Overrides, staff/drivers, SuSa)
    python tools/golden_master.py snapshot --ssh user@<host> --container reporting-api

    # 2. Mit einem Code-Stand bauen und Ergebnisse ablegen
    python tools/golden_master.py run --label ref
    python tools/golden_master.py run --label kandidat --code /pfad/zu/anderem/reporting-pipeline

    # 3. Vergleichen (Exit-Code 1 bei Abweichung)
    python tools/golden_master.py compare ref kandidat

Was verglichen wird:

  • ``json/``   — alle Pipeline-Ausgaben (data/guv, data/personnel,
                  reporting_validation.json), Zahlen mit Toleranz (Default 0,005 €).
  • ``render/`` — jedes Dashboard headless in Chrome gerendert, für jedes Jahr
                  und (falls vorhanden) GKV und UKV; alle Tabellen Zelle für Zelle.
                  Deckt Bilanz und Cashflow ab, die erst im Browser-JS entstehen.

Isolation: Der Build läuft in einer Kopie des Codes und der Eingangsdaten.
Kein Netzzugriff (REPORTING_LOCAL_MODE und REPORTING_SSH_HOST werden entfernt,
der Pexcom-Live-Abgleich ist abgeschaltet), keine Schreibzugriffe auf das Repo
oder auf Mandantendaten. Uhrzeiten im Dashboard sind auf ``--freeze-date``
eingefroren.

Ablage: ``$OPENREPORTING_GOLDEN_DIR`` (Default ``~/.local/share/openreporting/golden``),
Rechte 0700. Enthält echte Finanzdaten — nie in ein Repo legen.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

# Bis die Pipeline in dieses Repo gezogen ist (Phase 1), zeigt --code bzw.
# $OPENREPORTING_CODE auf den bisherigen Code-Stand. Danach ist die Repo-Wurzel
# der Default.
REPO_ROOT = Path(__file__).resolve().parent.parent
GOLDEN_ROOT = Path(
    os.environ.get(
        "OPENREPORTING_GOLDEN_DIR",
        str(Path.home() / ".local" / "share" / "openreporting" / "golden"),
    )
)
DEFAULT_FREEZE = "2026-11-22T12:00:00"

# Schlüssel, die sich bei jedem Lauf ändern und nichts über die Zahlen sagen.
VOLATILE_KEYS = {"generated_at", "finished_at"}
# Was beim Einfrieren der Eingangsdaten nicht mitkommt.
SNAPSHOT_EXCLUDES = [
    "./reporting",
    "*/backups",
    "*/susa_import_backups",
    "*.bak*",
    "*/build_status.json",
]
CODE_DIRS = ["pipeline", "scripts", "dashboard"]
# Seit 26.11.2026 dabei; ältere Code-Stände (Referenzläufe) haben es nicht.
OPTIONAL_CODE_DIRS = ["reporting_store"]

CHROME_CANDIDATES = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser"]


# ─── Hilfen ─────────────────────────────────────────────────────────────────


def _private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git_rev(code: Path) -> str:
    try:
        rev = subprocess.check_output(
            ["git", "-C", str(code), "rev-parse", "--short", "HEAD"], text=True
        ).strip()
        dirty = subprocess.check_output(
            ["git", "-C", str(code), "status", "--porcelain", "--", "."], text=True
        ).strip()
        return rev + ("-dirty" if dirty else "")
    except (subprocess.CalledProcessError, FileNotFoundError):
        return "unbekannt"


def _set_dir(name: str, need_inputs: bool = True) -> Path:
    """Set-Ordner. ``run`` braucht eingefrorene Eingänge, ``compare`` nur
    Läufe — etwa zwei Live-Mitschnitte ohne eigenen Snapshot."""
    d = GOLDEN_ROOT / name
    if need_inputs and not (d / "inputs").is_dir():
        raise SystemExit(f"❌ Kein Snapshot unter {d} — erst `snapshot` ausführen")
    if not need_inputs and not (d / "runs").is_dir():
        raise SystemExit(f"❌ Keine Läufe unter {d}")
    return d


def _latest_set() -> str:
    sets = sorted(p.name for p in GOLDEN_ROOT.glob("*") if (p / "inputs").is_dir())
    if not sets:
        raise SystemExit(f"❌ Keine Snapshots unter {GOLDEN_ROOT}")
    return sets[-1]


# ─── snapshot ───────────────────────────────────────────────────────────────


def cmd_snapshot(args) -> None:
    name = args.name or datetime.now().strftime("%Y-%m-%d")
    target = GOLDEN_ROOT / name
    if target.exists():
        raise SystemExit(f"❌ {target} existiert schon — anderen --name wählen")
    _private_dir(GOLDEN_ROOT)
    _private_dir(target)
    inputs = _private_dir(target / "inputs")

    excludes = " ".join(f"--exclude='{e}'" for e in SNAPSHOT_EXCLUDES)
    if args.ssh:
        remote = f"docker exec {args.container} tar -C /data {excludes} -cf - ."
        cmd = ["ssh", "-o", "BatchMode=yes", args.ssh, remote]
    elif args.from_dir:
        cmd = ["sh", "-c", f"tar -C '{args.from_dir}' {excludes} -cf - ."]
    else:
        raise SystemExit("❌ --ssh oder --from-dir angeben")

    tar = subprocess.run(cmd, check=True, capture_output=True).stdout
    subprocess.run(["tar", "-C", str(inputs), "-xf", "-"], input=tar, check=True)

    files = sorted(p for p in inputs.rglob("*") if p.is_file())
    manifest = {
        "created": datetime.now().isoformat(timespec="seconds"),
        "source": args.ssh or args.from_dir,
        "container": args.container if args.ssh else None,
        "files": {str(p.relative_to(inputs)): _sha256(p) for p in files},
    }
    (target / "inputs.manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    tenants = sorted({p.relative_to(inputs).parts[0] for p in files})
    csvs = sum(1 for p in files if p.suffix.lower() == ".csv")
    print(
        f"✓ Snapshot {name}: {len(files)} Dateien, {csvs} SuSa-CSVs, Mandanten: {', '.join(tenants)}"
    )
    print(f"  {target}")


# ─── run ────────────────────────────────────────────────────────────────────

_RUNNER = r"""
import sys
sys.path.insert(0, sys.argv[1])
import scripts.build_all_tenants as b
b._sync_pexcom = lambda *a, **k: print(f"  → {a[0]}: pexcom-sync (golden: aus)")
sys.argv = ["build_all_tenants"]
try:
    b.main()
except SystemExit as e:
    sys.exit(e.code or 0)
"""


def copy_code(code: Path, work: Path) -> None:
    """Code-Stand nach ``work`` kopieren (auch von tools/check_demo.py genutzt)."""
    for d in CODE_DIRS + [d for d in OPTIONAL_CODE_DIRS if (code / d).is_dir()]:
        shutil.copytree(code / d, work / d, ignore=shutil.ignore_patterns("__pycache__", "_out"))


def _build(code: Path, inputs: Path, work: Path) -> subprocess.CompletedProcess:
    copy_code(code, work)
    docs = code / "docs"
    if docs.is_dir():  # Schema-Dokus werden teils gelesen; staff.json (Legacy) bleibt draußen
        shutil.copytree(docs, work / "docs", ignore=shutil.ignore_patterns("staff.json"))
    shutil.copytree(inputs, work / "tenants")

    env = {k: v for k, v in os.environ.items() if not k.startswith("REPORTING_")}
    env.update(
        REPORTING_TENANTS_ROOT=str(work / "tenants"),
        REPORTING_TENANTS_LAYOUT="flat",
        REPORTING_OUT=str(work / "_out"),
        REPORTING_ADMIN_SRC=str(work / "dashboard" / "admin"),
        PYTHONDONTWRITEBYTECODE="1",
    )
    return subprocess.run(
        [sys.executable, "-c", _RUNNER, str(work)],
        cwd=str(work),
        env=env,
        capture_output=True,
        text=True,
    )


def _normalize(obj):
    if isinstance(obj, dict):
        return {k: _normalize(v) for k, v in sorted(obj.items()) if k not in VOLATILE_KEYS}
    if isinstance(obj, list):
        return [_normalize(v) for v in obj]
    return obj


def _collect_json(work: Path, dest: Path) -> int:
    n = 0
    sources = list((work / "data").rglob("*.json")) + list(
        (work / "_out").rglob("reporting_validation.json")
    )
    for src in sources:
        rel = src.relative_to(work)
        if any(part.startswith("_") and part != "_out" for part in rel.parts):
            continue  # Varianten-Builds (_next/ …) gehören nicht zur Referenz
        if rel.parts[:2] == ("data", "dashboard"):
            continue  # Kopie von dashboard.json für die API; der Render-Vergleich deckt sie ab
        out = dest / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        data = _normalize(json.loads(src.read_text(encoding="utf-8")))
        out.write_text(
            json.dumps(data, indent=1, ensure_ascii=False, sort_keys=True), encoding="utf-8"
        )
        n += 1
    return n


def _freeze_script(freeze: str) -> str:
    return (
        "<script>(function(){const F=Date.parse('" + freeze + "');const D=Date;"
        "class FD extends D{constructor(...a){a.length?super(...a):super(F)}static now(){return F}}"
        "window.Date=FD;try{localStorage.clear()}catch(e){}})();</script>"
    )


_HARNESS = r"""<script>
(function () {
  function cells(t) {
    return [...t.rows].map(r => [...r.cells].map(c => c.textContent.replace(/\s+/g, ' ').trim()));
  }
  function snap() {
    const tables = {};
    document.querySelectorAll('table').forEach((t, i) => {
      const host = t.id || (t.closest('[id]') || {}).id || 'table';
      tables[host + '#' + i] = cells(t);
    });
    return tables;
  }
  function dump() {
    const out = {};
    const years = (typeof DATA !== 'undefined' && DATA.years) || [];
    const ukv = (typeof UKV_AVAILABLE !== 'undefined' && UKV_AVAILABLE);
    const modes = ukv ? ['GKV', 'UKV'] : ['-'];
    for (const y of years) {
      for (const m of modes) {
        const key = y + '|' + m;
        try {
          activeYear = y;
          if (m !== '-') showUKV = (m === 'UKV');
          renderAll();
          out[key] = snap();
        } catch (e) {
          out[key] = {error: String(e)};
        }
      }
    }
    const pre = document.createElement('pre');
    pre.id = 'golden-dump';
    pre.textContent = JSON.stringify(out);
    document.body.appendChild(pre);
  }
  window.addEventListener('load', () => setTimeout(dump, 0));
})();
</script>"""

_DUMP_RE = re.compile(r'<pre id="golden-dump">(.*?)</pre>', re.S)


def _chrome() -> str | None:
    for c in CHROME_CANDIDATES:
        p = shutil.which(c)
        if p:
            return p
    return None


def _render(work: Path, dest: Path, freeze: str) -> tuple[int, list[str]]:
    chrome = _chrome()
    if not chrome:
        return 0, ["kein Chrome/Chromium gefunden — Render-Vergleich übersprungen"]
    problems: list[str] = []
    n = 0
    pages = sorted((work / "_out").rglob("index.html"))
    for page in pages:
        rel = page.relative_to(work / "_out")
        parts = rel.parts
        # Nur Entity-Dashboards: <srv>/reporting/<entity>/index.html
        if len(parts) != 4 or parts[2] == "admin" or parts[2].startswith("_"):
            continue
        src = page.read_text(encoding="utf-8")
        payload = page.with_name("dashboard.json")
        if "__OPENREPORTING_PAYLOAD__" in src and payload.is_file():
            # Statisches Frontend: Daten vorgeben, statt sie per fetch zu laden
            # (file:// kennt kein fetch). Der Lader startet app.js dann sofort.
            preset = payload.read_text(encoding="utf-8").replace("</", "<\\/")
            src = src.replace(
                "<head>",
                "<head><script>window.__OPENREPORTING_PAYLOAD__ = JSON.parse("
                + json.dumps(preset)
                + ");</script>",
                1,
            )
        elif "renderAll" not in src:
            continue
        src = src.replace("<head>", "<head>" + _freeze_script(freeze), 1)
        src = src.replace("</body>", _HARNESS + "</body>", 1)
        probe = page.with_name("golden-probe.html")
        probe.write_text(src, encoding="utf-8")
        with tempfile.TemporaryDirectory() as profile:
            res = subprocess.run(
                [
                    chrome,
                    "--headless=new",
                    "--disable-gpu",
                    "--no-first-run",
                    "--allow-file-access-from-files",
                    f"--user-data-dir={profile}",
                    "--virtual-time-budget=20000",
                    "--dump-dom",
                    probe.as_uri(),
                ],
                capture_output=True,
                text=True,
                timeout=120,
            )
        m = _DUMP_RE.search(res.stdout)
        label = "/".join(parts[:3])
        if not m:
            problems.append(f"{label}: kein Render-Ergebnis (Chrome rc={res.returncode})")
            continue
        data = json.loads(html.unescape(m.group(1)))
        errors = [k for k, v in data.items() if isinstance(v, dict) and "error" in v]
        if errors:
            problems.append(f"{label}: JS-Fehler in {', '.join(errors)}")
        out = dest / (label.replace("/", "__") + ".json")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(data, indent=1, ensure_ascii=False, sort_keys=True), encoding="utf-8"
        )
        n += 1
    return n, problems


def cmd_run(args) -> None:
    gset = _set_dir(args.set or _latest_set())
    code_arg = args.code or os.environ.get("OPENREPORTING_CODE")
    code = Path(code_arg).resolve() if code_arg else REPO_ROOT
    missing = [d for d in CODE_DIRS if not (code / d).is_dir()]
    if missing:
        raise SystemExit(
            f"❌ {code} ist kein Pipeline-Stand (fehlt: {', '.join(missing)}) — --code angeben"
        )
    run_dir = gset / "runs" / args.label
    if run_dir.exists():
        if not args.force:
            raise SystemExit(f"❌ {run_dir} existiert schon — --force zum Überschreiben")
        shutil.rmtree(run_dir)
    _private_dir(run_dir)

    with tempfile.TemporaryDirectory(prefix="golden-work-", dir=gset) as tmp:
        work = Path(tmp)
        os.chmod(work, 0o700)
        print(f"Baue mit Code {code} ({_git_rev(code)}) auf Snapshot {gset.name} …")
        res = _build(code, gset / "inputs", work)
        (run_dir / "build.log").write_text(
            res.stdout + "\n--- stderr ---\n" + res.stderr, encoding="utf-8"
        )
        n_json = _collect_json(work, run_dir / "json")
        n_render, problems = _render(work, run_dir / "render", args.freeze_date)

    failed = [
        line.strip() for line in res.stdout.splitlines() if "❌" in line or "fehlgeschlagen" in line
    ]
    manifest = {
        "label": args.label,
        "created": datetime.now().isoformat(timespec="seconds"),
        "code": str(code),
        "code_rev": _git_rev(code),
        "snapshot": gset.name,
        "freeze_date": args.freeze_date,
        "build_returncode": res.returncode,
        "build_failures": failed,
        "json_files": n_json,
        "rendered_dashboards": n_render,
        "render_problems": problems,
    }
    (run_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    print(f"✓ Lauf {args.label}: {n_json} JSON-Dateien, {n_render} Dashboards gerendert")
    for line in failed:
        print(f"  ⚠  Build: {line}")
    for p in problems:
        print(f"  ⚠  Render: {p}")
    if res.returncode != 0:
        print(f"  ⚠  Build-Exit-Code {res.returncode} — Details in {run_dir / 'build.log'}")
    print(f"  {run_dir}")


# ─── compare ────────────────────────────────────────────────────────────────


def _is_num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _diff(a, b, path: str, tol: float, out: list[str]) -> None:
    if _is_num(a) and _is_num(b):
        if abs(a - b) > tol:
            out.append(f"{path}: {a} → {b} (Δ {b - a:+.2f})")
        return
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a:
                out.append(f"{path}/{k}: neu")
            elif k not in b:
                out.append(f"{path}/{k}: fehlt")
            else:
                _diff(a[k], b[k], f"{path}/{k}", tol, out)
        return
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append(f"{path}: Länge {len(a)} → {len(b)}")
        for i, (x, y) in enumerate(zip(a, b)):
            _diff(x, y, f"{path}[{i}]", tol, out)
        return
    if a != b:
        out.append(f"{path}: {a!r} → {b!r}")


def _compare_tree(ref: Path, cand: Path, tol: float) -> tuple[int, list[str]]:
    diffs: list[str] = []
    ref_files = {p.relative_to(ref) for p in ref.rglob("*.json")} if ref.is_dir() else set()
    cand_files = {p.relative_to(cand) for p in cand.rglob("*.json")} if cand.is_dir() else set()
    for rel in sorted(ref_files - cand_files):
        diffs.append(f"{rel}: fehlt im Kandidaten")
    for rel in sorted(cand_files - ref_files):
        diffs.append(f"{rel}: nur im Kandidaten")
    for rel in sorted(ref_files & cand_files):
        a = json.loads((ref / rel).read_text(encoding="utf-8"))
        b = json.loads((cand / rel).read_text(encoding="utf-8"))
        _diff(a, b, str(rel), tol, diffs)
    return len(ref_files), diffs


def cmd_compare(args) -> None:
    gset = _set_dir(args.set or _latest_set(), need_inputs=False)
    ref, cand = gset / "runs" / args.ref, gset / "runs" / args.cand
    for r in (ref, cand):
        if not r.is_dir():
            raise SystemExit(f"❌ Lauf {r.name} fehlt unter {gset / 'runs'}")

    total = 0
    for part, tol in (("json", args.tol), ("render", 0.0)):
        n, diffs = _compare_tree(ref / part, cand / part, tol)
        status = "✓ gleich" if not diffs else f"✗ {len(diffs)} Abweichungen"
        print(f"{part:7s} {n:4d} Dateien  {status}")
        for d in diffs[: args.limit]:
            print(f"   {d}")
        if len(diffs) > args.limit:
            print(f"   … {len(diffs) - args.limit} weitere")
        total += len(diffs)
    sys.exit(1 if total else 0)


# ─── CLI ────────────────────────────────────────────────────────────────────


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("snapshot", help="Eingangsdaten einfrieren")
    s.add_argument("--ssh", help="user@host des Servers")
    s.add_argument(
        "--container", default="reporting-api", help="Container mit /data (Default reporting-api)"
    )
    s.add_argument("--from-dir", help="Stattdessen lokales Verzeichnis im /data-Layout")
    s.add_argument("--name", help="Name des Snapshots (Default: heutiges Datum)")
    s.set_defaults(func=cmd_snapshot)

    r = sub.add_parser("run", help="Mit einem Code-Stand bauen und Ergebnisse ablegen")
    r.add_argument("--label", required=True)
    r.add_argument(
        "--code", help="Pfad zum Pipeline-Code (Default: $OPENREPORTING_CODE, sonst Repo-Wurzel)"
    )
    r.add_argument("--set", help="Snapshot-Name (Default: jüngster)")
    r.add_argument(
        "--freeze-date", default=DEFAULT_FREEZE, help="Datum/Uhrzeit für das Dashboard-JS"
    )
    r.add_argument("--force", action="store_true")
    r.set_defaults(func=cmd_run)

    c = sub.add_parser("compare", help="Zwei Läufe vergleichen")
    c.add_argument("ref")
    c.add_argument("cand")
    c.add_argument("--set", help="Snapshot-Name (Default: jüngster)")
    c.add_argument(
        "--tol", type=float, default=0.005, help="Toleranz für JSON-Zahlen in € (Default 0,005)"
    )
    c.add_argument("--limit", type=int, default=30, help="Max. angezeigte Abweichungen je Teil")
    c.set_defaults(func=cmd_compare)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
