"""End-to-end smoke test for the local Docker stack.

Run it after `docker compose up -d --wait` (or `make smoke`). It proves that
the pieces the pipeline needs can talk to each other, from your laptop:

1. Airflow   - the API server reports a healthy metadata DB and scheduler.
2. Iceberg   - PyIceberg asks Polaris (REST catalog) to create a table, writes
               3 rows to MinIO, reads them back, then drops everything.
3. DuckLake  - DuckDB attaches a DuckLake whose catalog is in Postgres and whose
               data files go to MinIO, writes and reads a table, then drops it.

Everything it creates lives in a throwaway "_smoke" namespace/schema and is
removed at the end, so it is safe to run any number of times.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_env(path: Path = ROOT / ".env") -> dict[str, str]:
    """Read KEY=VALUE lines from .env; real environment variables win."""
    values: dict[str, str] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip()
    values.update({k: v for k, v in os.environ.items() if k in values})
    return values


def check_airflow(env: dict[str, str]) -> None:
    url = f"http://localhost:{env.get('AIRFLOW_PORT', '8080')}/api/v2/monitor/health"
    with urllib.request.urlopen(url, timeout=10) as resp:
        health = json.load(resp)
    for part in ("metadatabase", "scheduler"):
        status = health[part]["status"]
        assert status == "healthy", f"Airflow {part} is {status}"
    print("  airflow: metadatabase and scheduler healthy")


def check_iceberg(env: dict[str, str]) -> None:
    import pyarrow as pa
    from pyiceberg.catalog import load_catalog

    catalog = load_catalog(
        "bronze",
        type="rest",
        uri=f"http://localhost:{env.get('POLARIS_PORT', '8181')}/api/catalog",
        warehouse=env["ICEBERG_CATALOG_NAME"],
        credential=f"{env['POLARIS_ROOT_CLIENT_ID']}:{env['POLARIS_ROOT_CLIENT_SECRET']}",
        scope="PRINCIPAL_ROLE:ALL",
        **{
            "s3.endpoint": f"http://localhost:{env.get('MINIO_API_PORT', '9000')}",
            "s3.access-key-id": env["MINIO_ROOT_USER"],
            "s3.secret-access-key": env["MINIO_ROOT_PASSWORD"],
            "s3.region": "us-east-1",
            "s3.path-style-access": "true",
            # PyIceberg asks the catalog for temporary S3 credentials by
            # default. MinIO has no STS, so we send our own keys instead.
            "header.X-Iceberg-Access-Delegation": "",
        },
    )
    ns, ident = "_smoke", "_smoke.ping"
    if catalog.table_exists(ident):
        catalog.drop_table(ident)
    if ns not in [n[0] for n in catalog.list_namespaces()]:
        catalog.create_namespace(ns)

    rows = pa.table({"id": pa.array([1, 2, 3], pa.int64()), "msg": ["a", "b", "c"]})
    table = catalog.create_table(ident, schema=rows.schema)
    table.append(rows)
    count = table.scan().to_arrow().num_rows
    location = table.location()
    catalog.purge_table(ident)
    catalog.drop_namespace(ns)
    assert count == 3, f"expected 3 rows back from Iceberg, got {count}"
    print(f"  iceberg: wrote and read 3 rows at {location}")


def check_ducklake(env: dict[str, str]) -> None:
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
    con.execute(f"ATTACH 'ducklake:postgres:{pg}' AS lake (DATA_PATH 's3://{env['S3_BUCKET_DUCKLAKE']}/')")
    con.execute("CREATE SCHEMA IF NOT EXISTS lake._smoke")
    con.execute("CREATE OR REPLACE TABLE lake._smoke.ping AS SELECT range AS id FROM range(3)")
    count = con.execute("SELECT count(*) FROM lake._smoke.ping").fetchone()[0]
    con.execute("DROP TABLE lake._smoke.ping")
    con.execute("DROP SCHEMA lake._smoke")
    assert count == 3, f"expected 3 rows back from DuckLake, got {count}"
    print("  ducklake: wrote and read 3 rows (catalog in Postgres, files in MinIO)")


def main() -> int:
    env = load_env()
    failed = False
    for name, check in (
        ("Airflow", check_airflow),
        ("Iceberg via Polaris", check_iceberg),
        ("DuckLake", check_ducklake),
    ):
        print(f"checking {name} ...")
        try:
            check(env)
        except Exception as exc:  # report every failure, not just the first
            failed = True
            print(f"  FAILED: {type(exc).__name__}: {exc}")
    print("smoke test FAILED" if failed else "smoke test passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
