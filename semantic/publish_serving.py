"""Copy the gold tables Power BI needs from the lake into PostgreSQL ("serving").

Power BI has no DuckLake connector, but it can read PostgreSQL (guide v3,
section 10). So this script reads gold with DuckDB and writes plain tables
into the `serving` schema of the `ducklake` Postgres database.

The Ossie model decides what is copied: each dataset with the source
`serving.<table>` becomes a copy of `gold.<table>`, with only the columns
listed under its fields. A column that does not exist in gold stops the run
before anything is copied.

Then it prints every metric in the Ossie model, computed with the metric's SQL
expression on those tables. Those numbers are what Power BI must show.

Safe to rerun: each table is replaced in one transaction.

Run (stack up, gold built):
    python -m semantic.publish_serving          # macOS / Linux / CI
    .\\.venv\\Scripts\\python.exe -m semantic.publish_serving   # Windows PowerShell
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

from ingestion.settings import ROOT, load_env

OSSIE_MODEL = ROOT / "semantic" / "ga_analytics.ossie.yaml"


def published_tables(model: dict) -> dict[str, list[str]]:
    """Table name -> columns to copy, as listed in the Ossie datasets."""
    tables = {}
    for dataset in model["datasets"]:
        schema, table = dataset["source"].split(".")
        if schema != "serving":
            raise ValueError(f"dataset {dataset['name']}: source must be serving.<gold table>")
        tables[table] = [field["expression"]["sql"] for field in dataset["fields"]]
    return tables


def missing_columns(con, tables: dict[str, list[str]]) -> list[str]:
    """Columns named in the Ossie model that gold does not have."""
    in_gold = set(
        con.execute(
            "SELECT table_name, column_name FROM duckdb_columns() "
            "WHERE database_name = 'lake' AND schema_name = 'gold'"
        ).fetchall()
    )
    return [f"gold.{t}.{c}" for t, columns in tables.items() for c in columns if (t, c) not in in_gold]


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


def publish(con, tables: dict[str, list[str]]) -> dict[str, int]:
    """Replace each serving table with a copy of its gold table. Returns row counts."""
    con.execute("CREATE SCHEMA IF NOT EXISTS pg.serving")
    counts = {}
    for table, columns in tables.items():
        con.execute("BEGIN")
        con.execute(f"DROP TABLE IF EXISTS pg.serving.{table}")
        con.execute(f"CREATE TABLE pg.serving.{table} AS SELECT {', '.join(columns)} FROM lake.gold.{table}")
        con.execute("COMMIT")
        counts[table] = con.execute(f"SELECT count(*) FROM pg.serving.{table}").fetchone()[0]
    return counts


def metric_queries(model: dict) -> dict[str, str]:
    """One SQL query per Ossie metric, using the metric's own `sql` expression.

    Each dataset is aliased by its Ossie name, so `sessions.is_counted_session`
    in a metric resolves against the table in `source`. Every metric
    here reads a single dataset, so there are no joins to build yet.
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
    model = yaml.safe_load(Path(OSSIE_MODEL).read_text(encoding="utf-8"))
    tables = published_tables(model)
    con = connect(load_env())
    if missing := missing_columns(con, tables):
        print("ERROR: in the Ossie model but not in gold: " + ", ".join(missing))
        return 1

    for table, n in publish(con, tables).items():
        in_gold = con.execute(f"SELECT count(*) FROM lake.gold.{table}").fetchone()[0]
        print(f"serving.{table}: {n} rows")
        if n != in_gold:
            print(f"ERROR: serving.{table} has {n} rows, gold has {in_gold}")
            return 1

    print("\nMetrics from the Ossie SQL expressions (Power BI must show the same):")
    for name, sql in metric_queries(model).items():
        value = con.execute(sql.replace("FROM serving.", "FROM pg.serving.")).fetchone()[0]
        print(f"  {name} = {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
