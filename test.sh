#!/bin/bash
# Run every test, in independent groups side by side; or only some: ./test.sh tests.test_importer
# Uses a throwaway library, never yours.
set -uo pipefail
cd "$(dirname "$0")"
PY="${ZW_PYTHON:-$HOME/Library/Application Support/Zwiesprache/venv/bin/python}"
export PYTHONDONTWRITEBYTECODE=1
if [ $# -gt 0 ]; then exec "$PY" -m unittest "$@"; fi
OUT="$(mktemp -d)"; trap 'rm -rf "$OUT"' EXIT
GROUPS_=("tests.test_importer tests.test_engine" "tests.test_translate" "tests.test_reader.English" "tests.test_reader.Shelf tests.test_reader.Position"
         "tests.test_reader.Words" "tests.test_reader.Settings" "tests.test_reader.Phone" "tests.test_mac.Window" "tests.test_mac.Scan")
PIDS=(); FAILED=0
for i in "${!GROUPS_[@]}"; do "$PY" -m unittest ${GROUPS_[$i]} >"$OUT/$i" 2>&1 & PIDS+=($!); done
for i in "${!GROUPS_[@]}"; do wait "${PIDS[$i]}" || FAILED=1; echo "▸ ${GROUPS_[$i]}"; cat "$OUT/$i"; done
[ $FAILED = 0 ] && echo "✓ all tests passed" || echo "✗ something failed"
exit $FAILED
