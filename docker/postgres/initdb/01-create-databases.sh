#!/bin/sh
# Runs once, the first time the Postgres volume is created.
# One server, three databases, each with its own login role, so that a
# problem in one tool (or a leaked password) cannot touch the others.
#   airflow  -> Airflow metadata (DAG runs, task state, connections)
#   ducklake -> DuckLake catalog for the silver and gold layers
#   polaris  -> Apache Polaris metadata for the Iceberg bronze catalog
set -eu

create_db() {
  db="$1"; user="$2"; password="$3"
  echo "creating role ${user} and database ${db}"
  psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<SQL
CREATE ROLE "${user}" LOGIN PASSWORD '${password}';
CREATE DATABASE "${db}" OWNER "${user}";
REVOKE ALL ON DATABASE "${db}" FROM PUBLIC;
SQL
}

create_db airflow  "$AIRFLOW_DB_USER"  "$AIRFLOW_DB_PASSWORD"
create_db ducklake "$DUCKLAKE_DB_USER" "$DUCKLAKE_DB_PASSWORD"
create_db polaris  "$POLARIS_DB_USER"  "$POLARIS_DB_PASSWORD"

# Polaris connects with currentSchema=POLARIS_SCHEMA (Postgres folds it to
# lowercase) and expects that schema to exist already.
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname polaris \
  -c "CREATE SCHEMA polaris_schema AUTHORIZATION \"${POLARIS_DB_USER}\";"
