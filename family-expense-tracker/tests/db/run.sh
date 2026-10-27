#!/bin/bash
# Applies every migration to a throwaway local Postgres (plus the Supabase stub) twice —
# proving they are re-runnable — then runs test_overrides.sql.
# Usage: tests/db/run.sh                 (needs initdb/pg_ctl/psql on PATH, Postgres >= 15)
#        DB="postgresql://..." tests/db/run.sh   (use an existing empty database)
set -euo pipefail
cd "$(dirname "$0")"
MIG=../../supabase/migrations
if [ -z "${DB:-}" ]; then
  BIN=$(dirname "$(command -v pg_ctl || ls /usr/lib/postgresql/*/bin/pg_ctl /opt/homebrew/opt/postgresql@*/bin/pg_ctl 2>/dev/null | tail -1)")
  [ -x "$BIN/pg_ctl" ] || { echo "SKIP: no local Postgres (pg_ctl) found"; exit 0; }
  TMP=$(mktemp -d); PORT=$((20000 + RANDOM % 20000))
  if [ "$(id -u)" = 0 ]; then RUN=(runuser -u postgres --); chown postgres "$TMP"; else RUN=(); fi
  "${RUN[@]}" "$BIN/initdb" -D "$TMP/data" -A trust -U postgres >/dev/null
  "${RUN[@]}" "$BIN/pg_ctl" -D "$TMP/data" -o "-p $PORT -k $TMP -c listen_addresses=''" -l "$TMP/log" start >/dev/null
  trap '"${RUN[@]}" "$BIN/pg_ctl" -D "$TMP/data" stop -m fast >/dev/null 2>&1; rm -rf "$TMP"' EXIT
  DB="postgresql://postgres@/postgres?host=$TMP&port=$PORT"
  sleep 1
fi
q() { psql "$DB" -X -q -v ON_ERROR_STOP=1 "$@"; }
q -f supabase_stub.sql
for pass in 1 2; do
  for f in "$MIG"/0*.sql; do
    # 0001-0009 predate the idempotency convention (plain CREATE POLICY); apply them once.
    if [ "$pass" = 2 ] && [[ "$(basename "$f")" < "0010" ]]; then continue; fi
    q -f "$f" >/dev/null
  done
done
echo "migrations applied (0010+ twice)"
q -f test_overrides.sql
