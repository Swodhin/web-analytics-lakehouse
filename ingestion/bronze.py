"""Load one day of GA sessions into the bronze Iceberg table.

Bronze rules (guide section 3): no business logic, keep the nesting, partition
by session date with a month transform, and add three lineage columns:
`_ingested_at`, `_source_table` and `_batch_id`.

The one change we make to the data is the guide's date note (section 4): the
source `date` is text like '20161101', and Iceberg can only partition by month
on a real date, so we convert it to DATE before writing.

Reruns are safe. A load replaces every bronze row of that date in one Iceberg
commit (delete the old rows, add the new ones), so loading the same day twice
leaves the same rows, not twice as many. After writing, we count the rows of
that date in the table, record the counts in an audit table, and fail if they
differ from the source (guide section 4, step 4).

Usage
-----
    python -m ingestion.bronze --date 2016-11-01                 # synthetic sample
    python -m ingestion.bronze --date 2016-11-01 --source-dir data/synthetic
"""

from __future__ import annotations

import argparse
import uuid
import warnings
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

NAMESPACE = "ga"
SESSIONS_TABLE = f"{NAMESPACE}.ga_sessions"
AUDIT_TABLE = f"{NAMESPACE}.load_audit"

AUDIT_SCHEMA = pa.schema(
    [
        ("batch_id", pa.string()),
        ("source_table", pa.string()),
        ("load_date", pa.date32()),
        ("source_rows", pa.int64()),
        ("loaded_rows", pa.int64()),
        ("status", pa.string()),
        ("ingested_at", pa.timestamp("us", tz="UTC")),
    ]
)


class LoadMismatchError(RuntimeError):
    """The table holds a different number of rows for the date than the source sent."""


@dataclass(frozen=True)
class LoadResult:
    batch_id: str
    source_table: str
    load_date: date
    source_rows: int
    loaded_rows: int


def source_table_name(day: date) -> str:
    """The BigQuery daily table this day comes from, e.g. ga_sessions_20161101."""
    return f"ga_sessions_{day:%Y%m%d}"


def to_bronze(raw: pa.Table, day: date, source_table: str, batch_id: str, ingested_at: datetime) -> pa.Table:
    """Turn one source day into bronze rows: text date -> DATE, plus lineage columns.

    Everything else (names, nesting, micros, placeholders) stays as received.
    Raises ValueError if any row belongs to another date, because the load
    replaces exactly one date and must not touch or create other dates.
    """
    as_ts = pc.strptime(raw["date"], format="%Y%m%d", unit="s", error_is_null=True)
    as_date = pc.cast(as_ts, pa.date32())
    # A row is good only if its date parsed AND equals the day we are loading.
    good = pc.fill_null(pc.equal(as_date, pa.scalar(day, pa.date32())), False)
    bad = len(raw) - pc.sum(pc.cast(good, pa.int64())).as_py() if len(raw) else 0
    if bad:
        raise ValueError(f"{bad} of {len(raw)} rows in {source_table} are not dated {day.isoformat()}")

    table = raw.set_column(raw.schema.get_field_index("date"), pa.field("date", pa.date32()), as_date)
    n = len(table)
    return (
        table.append_column(
            pa.field("_ingested_at", pa.timestamp("us", tz="UTC")),
            pa.array([ingested_at] * n, pa.timestamp("us", tz="UTC")),
        )
        .append_column(pa.field("_source_table", pa.string()), pa.array([source_table] * n, pa.string()))
        .append_column(pa.field("_batch_id", pa.string()), pa.array([batch_id] * n, pa.string()))
    )


def ensure_tables(catalog, sessions_schema: pa.Schema):
    """Create the namespace, the sessions table (partitioned by month) and the audit table.

    Safe to call every time: existing tables are returned unchanged.
    """
    from pyiceberg.exceptions import NamespaceAlreadyExistsError
    from pyiceberg.transforms import MonthTransform

    try:
        catalog.create_namespace(NAMESPACE)
    except NamespaceAlreadyExistsError:
        pass

    if not catalog.table_exists(SESSIONS_TABLE):
        # Create the table and its partition spec in one commit, so the table
        # never exists without its month partitioning.
        with catalog.create_table_transaction(SESSIONS_TABLE, schema=sessions_schema) as tx:
            with tx.update_spec() as spec:
                spec.add_field("date", MonthTransform(), "date_month")
    if not catalog.table_exists(AUDIT_TABLE):
        catalog.create_table(AUDIT_TABLE, schema=AUDIT_SCHEMA)
    return catalog.load_table(SESSIONS_TABLE), catalog.load_table(AUDIT_TABLE)


def load_day(
    catalog,
    raw: pa.Table,
    day: date,
    *,
    batch_id: str | None = None,
    ingested_at: datetime | None = None,
) -> LoadResult:
    """Replace bronze rows for `day` with `raw`, audit the counts, fail on a mismatch."""
    from pyiceberg.expressions import EqualTo

    source_table = source_table_name(day)
    batch_id = batch_id or uuid.uuid4().hex
    ingested_at = ingested_at or datetime.now(UTC)  # lineage only; never used to pick data
    rows = to_bronze(raw, day, source_table, batch_id, ingested_at)

    sessions, audit = ensure_tables(catalog, rows.schema)
    same_day = EqualTo("date", day.isoformat())
    # One atomic commit: delete this date's rows, then append the new ones.
    # On a first load there is nothing to delete; PyIceberg warns about that.
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Delete operation did not match any records")
        sessions.overwrite(rows, overwrite_filter=same_day)

    loaded = sessions.scan(row_filter=same_day, selected_fields=("_batch_id",)).to_arrow()
    result = LoadResult(batch_id, source_table, day, len(rows), len(loaded))
    ok = result.source_rows == result.loaded_rows
    audit.append(
        pa.Table.from_pylist(
            [
                {
                    "batch_id": batch_id,
                    "source_table": source_table,
                    "load_date": day,
                    "source_rows": result.source_rows,
                    "loaded_rows": result.loaded_rows,
                    "status": "ok" if ok else "mismatch",
                    "ingested_at": ingested_at,
                }
            ],
            schema=AUDIT_SCHEMA,
        )
    )
    if not ok:
        raise LoadMismatchError(
            f"{source_table}: source sent {result.source_rows} rows, bronze has {result.loaded_rows}"
        )
    return result


def read_synthetic_day(source_dir: Path, day: date) -> pa.Table:
    """Read one day of the synthetic sample (stands in for the BigQuery extract)."""
    path = source_dir / f"{source_table_name(day)}.parquet"
    if not path.exists():
        raise FileNotFoundError(f"{path} not found; run `make sample` first")
    return pq.read_table(path)


SQL_DIR = Path(__file__).parent / "sql"


def read_bigquery_day(project: str, day: date) -> pa.Table:
    """Read one day from BigQuery (the real source), shaped like the bronze table."""
    from google.cloud import bigquery

    from ingestion.synthetic.generate_ga_sessions import SCHEMA

    client = bigquery.Client(project=project)
    sql = (SQL_DIR / "ga_sessions_day.sql").read_text()
    params = [bigquery.ScalarQueryParameter("suffix", "STRING", f"{day:%Y%m%d}")]

    dry = client.query(sql, job_config=bigquery.QueryJobConfig(dry_run=True, query_parameters=params))
    print(f"BigQuery will read {dry.total_bytes_processed / 1_000_000:.1f} MB")

    job = client.query(sql, job_config=bigquery.QueryJobConfig(query_parameters=params))
    return job.result().to_arrow(create_bqstorage_client=False).cast(SCHEMA)


def main(argv: list[str] | None = None) -> None:
    from ingestion.settings import iceberg_catalog, load_env

    parser = argparse.ArgumentParser(description="Load one day of GA sessions into bronze (Iceberg).")
    parser.add_argument("--date", type=date.fromisoformat, required=True, help="e.g. 2016-11-01")
    parser.add_argument("--source", choices=["synthetic", "bigquery"], default="synthetic")
    parser.add_argument("--source-dir", type=Path, default=Path("data/synthetic"))
    args = parser.parse_args(argv)

    if args.source == "bigquery":
        raw = read_bigquery_day(load_env()["GCP_PROJECT"], args.date)
    else:
        raw = read_synthetic_day(args.source_dir, args.date)

    result = load_day(iceberg_catalog(), raw, args.date)
    print(
        f"loaded {result.loaded_rows} rows from {result.source_table} into bronze.{SESSIONS_TABLE} "
        f"(batch {result.batch_id})"
    )


if __name__ == "__main__":
    main()
