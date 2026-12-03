#!/usr/bin/env bash
# Prüft, dass kein verbotener Begriff (Mandantennamen u. Ä.) in versionierten
# Dateien steht. Die Liste kommt aus $FORBIDDEN_TERMS (ein Begriff pro Zeile,
# in der CI ein Actions-Secret), damit sie selbst nichts preisgibt.
#
# Ausgabe nur Datei und Trefferzahl, nie die Fundstelle: CI-Logs werden
# öffentlich, sobald das Repo es ist.
set -euo pipefail

if [[ -z "${FORBIDDEN_TERMS:-}" ]]; then
  echo "❌ FORBIDDEN_TERMS ist leer — Secret fehlt oder ist nicht freigegeben." >&2
  exit 2
fi

pattern=""
while IFS= read -r term; do
  term="${term//$'\r'/}"
  [[ -z "${term// /}" ]] && continue
  escaped=$(printf '%s' "$term" | sed 's/[][\.*^$?+(){}|/]/\\&/g')
  pattern+="${pattern:+|}${escaped}"
done <<< "$FORBIDDEN_TERMS"

if hits=$(git grep -I -i -c -E "(^|[^[:alnum:]])(${pattern})([^[:alnum:]]|$)" -- . ':!tools/check_forbidden_terms.sh'); then
  echo "❌ Verbotene Begriffe gefunden (Datei:Treffer):"
  echo "$hits"
  exit 1
fi
echo "✓ Keine verbotenen Begriffe in $(git ls-files | wc -l) Dateien."
