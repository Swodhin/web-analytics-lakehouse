"""Connection settings shared by the ingestion code.

Values come from `.env` (see `.env.example`), and real environment variables
win, so Airflow or CI can override any of them without editing files.
Nothing secret is written in code.
"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_env(path: Path = ROOT / ".env") -> dict[str, str]:
    """Read KEY=VALUE lines from .env, then let real environment variables win."""
    values: dict[str, str] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip()
    values.update(os.environ)
    return values


def iceberg_catalog(env: dict[str, str] | None = None):
    """Open the bronze Iceberg catalog (Apache Polaris) with PyIceberg.

    POLARIS_URI and S3_ENDPOINT default to the laptop ports. Inside Docker
    (Airflow) they would be http://polaris:8181/api/catalog and http://minio:9000.
    """
    from pyiceberg.catalog import load_catalog

    env = env if env is not None else load_env()
    return load_catalog(
        "bronze",
        type="rest",
        uri=env.get("POLARIS_URI", f"http://localhost:{env.get('POLARIS_PORT', '8181')}/api/catalog"),
        warehouse=env["ICEBERG_CATALOG_NAME"],
        credential=f"{env['POLARIS_ROOT_CLIENT_ID']}:{env['POLARIS_ROOT_CLIENT_SECRET']}",
        scope="PRINCIPAL_ROLE:ALL",
        **{
            "s3.endpoint": env.get("S3_ENDPOINT", f"http://localhost:{env.get('MINIO_API_PORT', '9000')}"),
            "s3.access-key-id": env["MINIO_ROOT_USER"],
            "s3.secret-access-key": env["MINIO_ROOT_PASSWORD"],
            "s3.region": "us-east-1",
            "s3.path-style-access": "true",
            # MinIO has no STS, so Polaris cannot hand out temporary
            # credentials (ADR-002). An empty header turns that request off.
            "header.X-Iceberg-Access-Delegation": "",
        },
    )


def lake_connection(env: dict[str, str], *, read_only: bool = True):
    """Open DuckDB in memory with the DuckLake (silver and gold) attached as `lake`.

    MINIO_HOST and POSTGRES_HOST default to the laptop. Inside Docker (Airflow)
    they are the service names, minio and postgres.
    """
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
            f"{env.get('MINIO_HOST', 'localhost')}:{env.get('MINIO_API_PORT', '9000')}",
        ],
    )
    bucket = env.get("S3_BUCKET_DUCKLAKE", "ducklake")
    mode = ", READ_ONLY" if read_only else ""
    con.execute(
        f"ATTACH 'ducklake:postgres:{ducklake_postgres(env)}' AS lake (DATA_PATH 's3://{bucket}/'{mode})"
    )
    return con


def ducklake_postgres(env: dict[str, str]) -> str:
    """Connection text for the `ducklake` Postgres database."""
    return (
        f"dbname=ducklake host={env.get('POSTGRES_HOST', 'localhost')} "
        f"port={env.get('POSTGRES_PORT', '5432')} "
        f"user={env['DUCKLAKE_DB_USER']} password={env['DUCKLAKE_DB_PASSWORD']}"
    )
