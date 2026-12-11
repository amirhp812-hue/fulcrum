#!/usr/bin/env bash
# One command for a GitHub Codespace: offline gate, (deploy), live end-to-end run on Studionet,
# optionally commit the report. Targets Studio v0.123 (Consensus v0.6, transaction fees) and the
# GenVM v0.4 runner v0.6.0-rc16.
#
#   scripts/run_live_e2e.sh --deploy                  # deploy contracts/fulcrum.py, then run everything
#   scripts/run_live_e2e.sh --address 0xYourFulcrum   # run against a contract you already deployed
#
# Everything you pass is forwarded to scripts/live_e2e.py (for example --seal-seconds 2400).
# Environment switches:
#   SKIP_PREFLIGHT=1   skip the offline gate (lint, ABI schema, every Direct Mode test)
#   COMMIT_REPORT=1    git add / commit / push the report afterwards (default: off)
set -euo pipefail
cd "$(dirname "$0")/.."

say() { printf '\n==> %s\n' "$*"; }
die() { printf 'run_live_e2e: %s\n' "$*" >&2; exit 1; }

[ "$#" -ge 1 ] || die "pass --deploy or --address 0x... (see the header of this script)"

PYTHON="${PYTHON:-python3}"
command -v "$PYTHON" >/dev/null 2>&1 || PYTHON=python

say "Python tooling"
"$PYTHON" -m pip install --quiet -r requirements.txt
export GENVM_VERSION="${GENVM_VERSION:-v0.6.0-rc16}"

if [ "${SKIP_PREFLIGHT:-0}" != "1" ]; then
  say "Offline release gate (lint, ABI schema, every Direct Mode test)"
  "$PYTHON" scripts/preflight.py --write-schema
fi

if [[ " $* " == *" --address "* ]]; then
  say "Cheap read-only check of tooling and the deployed contract's read API"
  "$PYTHON" scripts/live_e2e.py "$@" --check-only
fi

say "Live end-to-end run (roughly 45 to 70 minutes of real Studionet time)"
set +e
"$PYTHON" scripts/live_e2e.py "$@"
status=$?
set -e

report="$(ls -t reports/live-e2e-*.md 2>/dev/null | head -1 || true)"
if [ -n "$report" ]; then
  say "Report: $report"
  head -14 "$report"
fi

if [ "${COMMIT_REPORT:-0}" = "1" ] && [ -n "$report" ]; then
  say "Committing the report"
  git add -f reports/live-e2e-*.md reports/live-e2e-*.json
  git commit -m "Live e2e report $(basename "$report" .md)" || true
  git push || printf 'push failed; the report is committed locally.\n'
fi
exit "$status"
