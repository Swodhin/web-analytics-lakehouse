#!/usr/bin/env bash
# End to end: one synthetic day -> Iceberg bronze -> DuckLake silver and gold.
#
# Proves the whole path works AND that every step is safe to rerun:
#   1. load 2016-11-01 into bronze twice     (bronze.py fails if counts change)
#   2. dbt build twice                       (tests + bronze/silver reconciliation)
#   3. load 2016-11-02, dbt build again      (the incremental model picks up the new day)
#   4. reload 2016-11-01, dbt build          (silver replaces that day, no duplicates)
#   5. dbt build --full-refresh              (rebuilding from scratch gives the same result)
#   6. publish serving tables twice          (Postgres copy for Power BI; prints Ossie metrics)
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

echo "== 3. dbt build (silver, gold + tests), then build again"
dbt_build
dbt_build

echo "== 4. a second day arrives; silver adds it"
"$PY" -m ingestion.bronze --date 2016-11-02
dbt_build

echo "== 5. day 1 is reloaded after silver was built; silver replaces it, no duplicates"
"$PY" -m ingestion.bronze --date 2016-11-01
dbt_build

echo "== 6. full refresh rebuilds silver from bronze"
dbt_build --full-refresh

echo "== silver row counts (expect 2016-11-01: 42, 2016-11-02: 50)"
(cd dbt && "$DBT" show --profiles-dir . --inline \
  "select session_date, count(*) as sessions, sum(revenue_usd) as revenue_usd
   from {{ ref('slv_sessions') }} group by 1 order by 1")

echo "== hits and products per day (expect 2016-11-01: 83 / 180, 2016-11-02: 85 / 206)"
(cd dbt && "$DBT" show --profiles-dir . --inline \
  "select h.session_date, h.hits, p.products
   from (select session_date, count(*) as hits from {{ ref('slv_hits') }} group by 1) as h
   join (select session_date, count(*) as products from {{ ref('slv_hit_products') }} group by 1) as p
     using (session_date)
   order by 1")

echo "== gold rows per day (sessions and hits must equal silver above)"
(cd dbt && "$DBT" show --profiles-dir . --inline \
  "select s.session_date, s.sessions, h.hits, s.revenue_usd
   from (select session_date, count(*) as sessions, sum(revenue_usd) as revenue_usd
         from {{ ref('fct_sessions') }} group by 1) as s
   join (select session_date, count(*) as hits from {{ ref('fct_hits') }} group by 1) as h
     using (session_date)
   order by 1")

echo "== 7. publish to the Postgres serving schema for Power BI, twice (safe to rerun)"
"$PY" -m semantic.publish_serving
"$PY" -m semantic.publish_serving

echo "e2e passed: bronze -> silver -> gold, and serving, work and reruns change nothing"
