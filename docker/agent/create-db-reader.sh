#!/bin/sh
# Creates the AI analyst's own database login. It can only read the DuckLake
# catalog (the tables in schema "public" of database "ducklake").
# Safe to rerun: a second run sets the same password and the same rights.
set -eu
: "${AGENT_DB_PASSWORD:?set AGENT_DB_PASSWORD in .env}"

psql -v ON_ERROR_STOP=1 -q -h postgres -U "$POSTGRES_USER" -d ducklake \
  -v reader="$AGENT_DB_USER" -v secret="$AGENT_DB_PASSWORD" -v owner="$DUCKLAKE_DB_USER" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN', :'reader')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'reader') \gexec

ALTER ROLE :"reader" WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE CONNECTION LIMIT 20 PASSWORD :'secret';
-- Second lock: even if a write right is granted by mistake, sessions start read-only.
ALTER ROLE :"reader" SET default_transaction_read_only = on;

GRANT CONNECT ON DATABASE ducklake TO :"reader";
GRANT USAGE ON SCHEMA public TO :"reader";
GRANT SELECT ON ALL TABLES IN SCHEMA public TO :"reader";
-- DuckLake adds catalog tables later. The reader may read those too.
ALTER DEFAULT PRIVILEGES FOR ROLE :"owner" IN SCHEMA public GRANT SELECT ON TABLES TO :"reader";
SQL
echo "database login ${AGENT_DB_USER}: read-only on the DuckLake catalog"
