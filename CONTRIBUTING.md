# Mitwirken an OpenReporting

Danke, dass du mitmachst. Hier steht, wie ein Beitrag vom Branch bis `main`
kommt und was er vorher bestehen muss.

## Einrichten

```bash
git clone git@github.com:laho77muc/openreporting.git && cd openreporting
uv venv && uv pip install -e '.[dev]'      # oder: pip install -e '.[dev]'
python -m pytest -q tests                 # Pipeline, API, MCP, Demo-Durchstich
python tools/check_demo.py                # Demo bauen und in Chrome rendern
docker compose -f deploy/docker-compose.yml up -d --build   # alles lokal
```

## Ablauf

1. Kurzer Branch von `main`, ein Thema pro Pull Request.
2. Jeder Commit trägt ein `Signed-off-by` (`git commit -s`). Damit bestätigst
   du das [Developer Certificate of Origin](https://developercertificate.org/):
   Du darfst den Beitrag unter AGPL-3.0 einbringen. Einen CLA gibt es nicht.
   Die CI prüft das für jeden Commit im Pull Request.
3. Pull Request mit der Vorlage öffnen. Gemergt wird nach Review durch eine
   Maintainerin oder einen Maintainer, die oder der nicht Autor des PR ist.
4. Die CI muss grün sein: Lint (`ruff check`, `ruff format --check`), Tests,
   Demo-Prüfung, Begriffs- und Secret-Scan.

## Was ein Beitrag einhalten muss

- **Kein Mandant im Code.** Keine Firmennamen, Kontonummern, Personen oder
  Beträge aus echten Buchhaltungen, auch nicht in Tests, Kommentaren oder
  Commit-Texten. Beispiele nur mit der Demo GmbH (`examples/demo-gmbh`) oder
  synthetischen Daten. Mandantenbesonderheiten gehören in `tenant.json`,
  nie als `if tenant == …`.
- **Zahlen bleiben gleich.** Wer Pipeline oder Dashboard ändert, zeigt im PR,
  dass bestehende Ausgaben gleich bleiben oder warum sie sich ändern. Für die
  Demo reicht `tools/check_demo.py`. Betreiber mit echten Mandanten prüfen
  zusätzlich mit `tools/golden_master.py` (Daten bleiben außerhalb des Repos).
- **Neue Fachlogik hinter einen Schalter** in `tenant.json.features`, bis sie
  für alle Mandanten stimmt. Default aus, damit bestehende Mandanten sich
  nicht ändern.
- **Schema-Änderungen an `tenant.json`** sind eine Major-Version (SemVer) und
  kommen mit Migrationsskript und Eintrag in `docs/tenant-schema.md`.
- **Grundsatzfragen** (Methode, z. B. GKV gegen UKV oder Cashflow-Herleitung)
  als Architecture Decision Record unter `docs/adr/` vorschlagen.

## Sicherheit

Lücken bitte nicht als öffentliches Issue melden, sondern direkt an die
Maintainer (siehe `MAINTAINERS.md`).
