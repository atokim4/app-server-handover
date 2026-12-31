#!/bin/bash
# Fetches what the bench needs into $LAB (default: ../lab next to the repo): PG17+PostGIS, Redis, Node 24, Hylo at a pinned
# commit, and a database filled with Hylo's own made-up seed. No root, no Docker, localhost only. Starts no app.
set -euo pipefail
L=${LAB:-$(cd "$(dirname "$0")/../.." && pwd)/lab}; mkdir -p "$L"; cd "$L"
export MAMBA_ROOT_PREFIX=$L/mamba PATH=$L/node24/bin:$L/env/bin:$PATH YARN_ENABLE_SCRIPTS=0
PGP=${PGP:-55492} RP=56392
[ -x micromamba ] || { curl -sfL -m 90 -o micromamba https://github.com/mamba-org/micromamba-releases/releases/latest/download/micromamba-linux-64; chmod +x micromamba; }
[ -x env/bin/postgres ] || ./micromamba create -y -q -p "$L/env" -c conda-forge postgresql=17 postgis redis-server
[ -x node24/bin/node ] || ./micromamba create -y -q -p "$L/node24" -c conda-forge nodejs=24
if [ ! -d hylo ]; then git init -q hylo; git -C hylo fetch -q --depth 1 https://github.com/Hylozoic/hylo.git 4b8b133b14b4b737ccd6a369df86250137238910; git -C hylo checkout -q FETCH_HEAD; fi
Y="npx -y @yarnpkg/cli-dist@4.9.2"
if [ ! -f hylo/.bench-ok ]; then (cd hylo; $Y workspaces focus backend; $Y workspace @hylo/shared build; $Y workspace @hylo/navigation build; touch .bench-ok) > install.log 2>&1; fi
new=; [ -d data ] || { initdb -D data -U postgres -A trust >/dev/null; new=1; }
pg_ctl -D data status >/dev/null || pg_ctl -D data -o "-p $PGP -c listen_addresses=127.0.0.1 -k $L" -l pg.log -w start >/dev/null
cd hylo/apps/backend
export DATABASE_URL=postgres://postgres@127.0.0.1:$PGP/hylo REDIS_URL=redis://127.0.0.1:$RP STRIPE_SECRET_KEY=sk_test_placeholder
rm -f .env   # every server in the bench gets its settings from its own env file, never from the checkout
if [ -n "$new" ]; then
  createdb -h 127.0.0.1 -p $PGP -U postgres hylo
  psql -h 127.0.0.1 -p $PGP -U postgres hylo -q -f migrations/schema.sql > "$L/schema.log" 2>&1
  { node node_modules/.bin/knex seed:run; NODE_ENV=dummy HYLO_SEED=small HYLO_SEED_CONFIRM=yes node node_modules/.bin/knex seed:run; node migrations/scripts/updateMigrationsTable.js; node node_modules/.bin/knex migrate:latest; } > "$L/seed.log" 2>&1
fi
pg_ctl -D "$L/data" -m fast stop >/dev/null
echo "fetched: $L"
