#!/usr/bin/env bash
# Week-1 spike, end to end: one synthetic day -> Iceberg bronze -> DuckLake silver.
#
# Proves the whole path works AND that every step is safe to rerun:
#   1. load 2016-11-01 into bronze twice     (bronze.py fails if counts change)
#   2. dbt build twice                       (tests + bronze/silver reconciliation)
#   3. load 2016-11-02, dbt build again      (the incremental model picks up the new day)
#   4. dbt build --full-refresh              (rebuilding from scratch gives the same result)
#
# Needs the stack running (`make up`) and the Python tools (`make install`).
# Run it with `make spike`. Safe to run any number of times.
set -euo pipefail
cd "$(dirname "$0")/.."

# Override with PY=python DBT=dbt when the tools are not in .venv (as in CI).
PY=${PY:-$PWD/.venv/bin/python}
DBT=${DBT:-$PWD/.venv/bin/dbt}

set -a; [ -f .env ] && . ./.env; set +a   # dbt reads passwords from the environment

dbt_build() { (cd dbt && "$DBT" build --profiles-dir . "$@"); }

echo "== 1. synthetic sample for 2016-11-01 and 2016-11-02"
"$PY" -m ingestion.synthetic.generate_ga_sessions --start 2016-11-01 --end 2016-11-02

echo "== 2. load one day into bronze, then load it again"
"$PY" -m ingestion.bronze --date 2016-11-01
"$PY" -m ingestion.bronze --date 2016-11-01

echo "== 3. dbt build (silver + tests), then build again"
dbt_build
dbt_build

echo "== 4. a second day arrives; silver adds it"
"$PY" -m ingestion.bronze --date 2016-11-02
dbt_build

echo "== 5. full refresh rebuilds silver from bronze"
dbt_build --full-refresh

echo "e2e passed: bronze -> silver works and reruns change nothing"
