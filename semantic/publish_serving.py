"""Copy the tables Power BI needs from the lake into PostgreSQL ("serving").

Power BI has no DuckLake connector, but it can read PostgreSQL (guide v3,
section 10). So this script reads the lake with DuckDB and writes plain
tables into the `serving` schema of the `ducklake` Postgres database:

    serving.sessions   one row per session per date (from silver slv_sessions)
    serving.dates      one row per day between the first and last session date

Then it prints every metric in the Ossie model, computed with the metric's SQL
expression on those tables. Those numbers are what Power BI must show.

Week-1 spike: the source is silver. Once gold exists, this copies gold.
Safe to rerun: each table is replaced in one transaction.

Run (stack up, silver built):
    python -m semantic.publish_serving          # macOS / Linux / CI
    .\\.venv\\Scripts\\python.exe -m semantic.publish_serving   # Windows PowerShell
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

from ingestion.settings import ROOT, load_env

OSSIE_MODEL = ROOT / "semantic" / "ga_analytics.ossie.yaml"

# Silver columns Power BI needs. Lineage columns (_bronze_*) stay in the lake.
SESSIONS_SQL = """
    SELECT session_key, session_date, is_counted_session,
           channel_grouping, device_category, country
    FROM lake.silver.slv_sessions
"""

# A plain calendar: every day from the first to the last session date.
DATES_SQL = """
    SELECT d::DATE                    AS date,
           year(d)::INTEGER           AS year,
           month(d)::INTEGER          AS month_number,
           strftime(d, '%Y-%m')       AS year_month
    FROM (SELECT min(session_date) AS lo, max(session_date) AS hi FROM lake.silver.slv_sessions),
         generate_series(lo, hi, INTERVAL 1 DAY) AS t(d)
"""


def connect(env: dict[str, str]):
    """In-memory DuckDB with the lake (read-only) and Postgres attached."""
    import duckdb

    con = duckdb.connect()
    for ext in ("ducklake", "postgres", "httpfs"):
        con.install_extension(ext)
        con.load_extension(ext)
    con.execute(
        """
        CREATE SECRET minio (TYPE s3, KEY_ID ?, SECRET ?, REGION 'us-east-1',
                             ENDPOINT ?, URL_STYLE 'path', USE_SSL false)
        """,
        [
            env["MINIO_ROOT_USER"],
            env["MINIO_ROOT_PASSWORD"],
            f"localhost:{env.get('MINIO_API_PORT', '9000')}",
        ],
    )
    pg = (
        f"dbname=ducklake host=localhost port={env.get('POSTGRES_PORT', '5432')} "
        f"user={env['DUCKLAKE_DB_USER']} password={env['DUCKLAKE_DB_PASSWORD']}"
    )
    bucket = env.get("S3_BUCKET_DUCKLAKE", "ducklake")
    con.execute(f"ATTACH 'ducklake:postgres:{pg}' AS lake (DATA_PATH 's3://{bucket}/', READ_ONLY)")
    con.execute(f"ATTACH '{pg}' AS pg (TYPE postgres)")
    return con


def publish(con) -> dict[str, int]:
    """Replace serving.sessions and serving.dates. Returns row counts."""
    con.execute("CREATE SCHEMA IF NOT EXISTS pg.serving")
    counts = {}
    for table, sql in (("sessions", SESSIONS_SQL), ("dates", DATES_SQL)):
        con.execute("BEGIN")
        con.execute(f"DROP TABLE IF EXISTS pg.serving.{table}")
        con.execute(f"CREATE TABLE pg.serving.{table} AS {sql}")
        con.execute("COMMIT")
        counts[table] = con.execute(f"SELECT count(*) FROM pg.serving.{table}").fetchone()[0]
    return counts


def metric_queries(model: dict) -> dict[str, str]:
    """One SQL query per Ossie metric, using the metric's own `sql` expression.

    Each dataset is aliased by its Ossie name, so `sessions.is_counted_session`
    in a metric resolves against the table in `source`. Spike scope: every
    metric here reads a single dataset, so there are no joins to build yet.
    """
    sources = {d["name"]: d["source"] for d in model["datasets"]}
    queries = {}
    for metric in model.get("metrics", []):
        sql = metric["expression"]["sql"]
        used = [name for name in sources if f"{name}." in sql]
        if len(used) != 1:
            raise ValueError(f"metric {metric['name']}: expected one dataset, found {used}")
        name = used[0]
        queries[metric["name"]] = f"SELECT {sql} FROM {sources[name]} AS {name}"
    return queries


def main() -> int:
    env = load_env()
    con = connect(env)
    counts = publish(con)
    for table, n in counts.items():
        print(f"serving.{table}: {n} rows")
    in_lake = con.execute("SELECT count(*) FROM lake.silver.slv_sessions").fetchone()[0]
    if counts["sessions"] != in_lake:
        print(f"ERROR: serving.sessions has {counts['sessions']} rows, silver has {in_lake}")
        return 1

    model = yaml.safe_load(Path(OSSIE_MODEL).read_text(encoding="utf-8"))
    print("\nMetrics from the Ossie SQL expressions (Power BI must show the same):")
    for name, sql in metric_queries(model).items():
        value = con.execute(sql.replace("FROM serving.", "FROM pg.serving.")).fetchone()[0]
        print(f"  {name} = {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
