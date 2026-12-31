#!/bin/bash
# A scratch Postgres with the database as the repo's own schema and migrations make it, for inventory.py --expected-db.
# usage: expected-db.sh up|down [port]
set -euo pipefail
L=${LAB:-$(cd "$(dirname "$0")/../.." && pwd)/lab}; P=${2:-20995}; D=$L/expected; export PATH=$L/env/bin:$PATH LC_ALL=C.UTF-8
if [ "$1" = down ]; then pg_ctl -D "$D" -m immediate stop >/dev/null || true; rm -rf "$D"; exit 0; fi
rm -rf "$D"; cp -r "$L/template/pg-empty" "$D"; chmod 700 "$D"
pg_ctl -D "$D" -o "-p $P -c listen_addresses=127.0.0.1 -k /tmp" -l "$L/expected.log" -w start >/dev/null
createdb -h 127.0.0.1 -p "$P" -U postgres expected
sed '/^CREATE SCHEMA public;/d' "$L/template/from-migrations.sql" | psql -h 127.0.0.1 -p "$P" -U postgres expected -Xq -v ON_ERROR_STOP=1 >/dev/null
echo "postgres://postgres@127.0.0.1:$P/expected"
