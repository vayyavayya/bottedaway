#!/bin/bash
# Runs every Hearth test that this machine can run; suites whose tools are missing say SKIP.
#   tests/run-all.sh [python-for-the-worker]     (default: /usr/bin/python3 on macOS, else python3)
set -uo pipefail
cd "$(dirname "$0")/.."
PY="${1:-$( [ -x /usr/bin/python3 ] && echo /usr/bin/python3 || command -v python3 )}"
fail=0
run() { echo "== $1"; shift; if "$@"; then echo "   ok"; else echo "   FAILED"; fail=1; fi; }
run "JS syntax (node --check)" bash -c 'for f in web/js/*.js web/sw.js; do node --check "$f" || exit 1; done'
run "Python syntax ($PY)" "$PY" -m py_compile scripts/hearth-live.py scripts/hearthctl.py
run "SQL guard" "$PY" tests/worker/test_sql_guard.py
run "Database: migrations, overrides, heartbeat" tests/db/run.sh
run "Live worker end to end" python3 tests/worker/test_hearth_live.py "$PY"
run "Installer (stand-in macOS tools)" python3 tests/worker/test_installer.py
run "Improve box in a browser" python3 tests/web/test_improve_box.py
[ "$fail" = 0 ] && echo "ALL SUITES PASSED (see SKIP lines above for any that could not run here)" || echo "SOME SUITES FAILED"
exit $fail
