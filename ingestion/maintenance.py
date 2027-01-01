"""Weekly cleanup of the lakehouse (guide section 7): bronze (Iceberg) and lake (DuckLake).

Three steps per layer, in this order:

    merge    join many small files into fewer big ones. Rows do not change.
    expire   forget versions (snapshots) older than KEEP_VERSIONS_DAYS. The
             current version always stays. Time travel to an expired version
             is no longer possible.
    clean    delete files that no remaining version uses, once they are older
             than KEEP_FILES_DAYS. A file that a running job has just written is
             not in the table yet, so it looks unused. The waiting time protects it.

Every step reads all current rows before and after (row count plus a checksum
of the content) and fails if anything differs. A failed step stops the next one,
so files are never deleted after a bad merge.

The ages are counted from --as-of, which the DAG sets to the time of its run.
A retry therefore removes the same things as the first try.

    python -m ingestion.maintenance clean bronze --dry-run     # only list, change nothing
    python -m ingestion.maintenance merge lake
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta

from ingestion.bronze import AUDIT_TABLE, SESSIONS_TABLE
from ingestion.settings import iceberg_catalog, lake_connection, load_env

KEEP_VERSIONS_DAYS = 7
KEEP_FILES_DAYS = 3  # tasks are stopped after 30 minutes, so 3 days is far longer than any write
MIN_FILES = 5  # merge a bronze month (or an unpartitioned table) only from this many files

BRONZE_TABLES = (SESSIONS_TABLE, AUDIT_TABLE)
LAKE_SCHEMAS = ("silver", "gold")

Fingerprint = dict[str, tuple[int, int]]  # table -> (rows, checksum)


class DataChangedError(RuntimeError):
    """The rows of a table are not the same after a maintenance step."""


def check_same(before: Fingerprint, after: Fingerprint) -> None:
    """Raise if any table has other rows than before."""
    changed = [t for t in sorted(before.keys() | after.keys()) if before.get(t) != after.get(t)]
    if changed:
        detail = ", ".join(f"{t}: {before.get(t)} -> {after.get(t)}" for t in changed)
        raise DataChangedError(f"(rows, checksum) changed in {detail}")
    print(f"same rows before and after in {len(after)} tables, {sum(r for r, _ in after.values()):,} rows")


def checksum_sql(source: str) -> str:
    """Row count and a checksum that does not depend on the order of the rows."""
    return f"SELECT count(*), coalesce(sum(hash(t)::HUGEINT), 0) FROM {source} AS t"


def mb(size: int) -> str:
    return f"{size / 1_000_000:,.1f} MB"


# ---- bronze (Iceberg) ----


def month_start(months_since_1970: int) -> date:
    """Iceberg stores a month partition as the number of months since January 1970."""
    return date(1970 + months_since_1970 // 12, months_since_1970 % 12 + 1, 1)


def bronze_fingerprint(catalog) -> Fingerprint:
    import duckdb

    result = {}
    for name in BRONZE_TABLES:
        rows = catalog.load_table(name).scan().to_arrow_batch_reader()
        con = duckdb.connect()
        con.register("bronze_rows", rows)
        result[name] = con.execute(checksum_sql("bronze_rows")).fetchone()
    return result


def merge_bronze(catalog, dry_run: bool) -> None:
    """Rewrite each month that has many files. One month is one atomic commit."""
    from pyiceberg.expressions import AlwaysTrue, And, GreaterThanOrEqual, LessThan

    for name in BRONZE_TABLES:
        table = catalog.load_table(name)
        files = Counter(p.get("date_month") for p in table.inspect.files()["partition"].to_pylist())
        for month, count in sorted(files.items(), key=lambda item: item[0] or 0):
            label = name if month is None else f"{name} {month_start(month):%Y-%m}"
            if count < MIN_FILES:
                print(f"{label}: {count} files, nothing to merge")
                continue
            print(f"{label}: merging {count} files")
            if dry_run:
                continue
            rows_filter = (
                AlwaysTrue()
                if month is None
                else And(
                    GreaterThanOrEqual("date", month_start(month).isoformat()),
                    LessThan("date", month_start(month + 1).isoformat()),
                )
            )
            rows = table.scan(row_filter=rows_filter).to_arrow()
            table.overwrite(rows, overwrite_filter=rows_filter, snapshot_properties={"maintenance": "merge"})
        if not dry_run:
            print(f"{name}: {len(table.inspect.files())} files now")


def expire_bronze(catalog, older_than: datetime, dry_run: bool) -> None:
    for name in BRONZE_TABLES:
        table = catalog.load_table(name)
        current = table.metadata.current_snapshot_id
        limit_ms = older_than.timestamp() * 1000
        old = [s for s in table.metadata.snapshots if s.timestamp_ms < limit_ms and s.snapshot_id != current]
        print(f"{name}: {len(old)} of {len(table.metadata.snapshots)} versions are old and will be expired")
        if old and not dry_run:
            table.maintenance.expire_snapshots().older_than(older_than).commit()


def used_files(table) -> set[str]:
    """Every file that the table still needs, for all versions it still has."""
    metadata = table.metadata
    used = {table.metadata_location, *(entry.metadata_file for entry in metadata.metadata_log)}
    used |= {s.statistics_path for s in (*metadata.statistics, *metadata.partition_statistics)}
    manifests = {}
    for snapshot in metadata.snapshots:
        used.add(snapshot.manifest_list)
        manifests |= {m.manifest_path: m for m in snapshot.manifests(table.io)}
    for path, manifest in manifests.items():
        used.add(path)
        used |= {e.data_file.file_path for e in manifest.fetch_manifest_entry(table.io, discard_deleted=True)}
    return used


def unused_files(
    stored: dict[str, tuple[datetime, int]], used: Iterable[str], older_than: datetime
) -> dict[str, int]:
    """Stored files that no version uses and that are old enough. Returns path -> size.

    `stored` is path -> (last modified, size). If a file the table needs is not
    in `stored`, the listing or the path format is wrong, so nothing may be deleted.
    """
    used = set(used)
    if missing := used - stored.keys():
        raise RuntimeError(f"{len(missing)} files in use were not found in storage, e.g. {min(missing)}")
    return {
        path: size for path, (modified, size) in stored.items() if path not in used and modified < older_than
    }


def clean_bronze(catalog, env: dict[str, str], older_than: datetime, dry_run: bool) -> None:
    import s3fs

    s3 = s3fs.S3FileSystem(
        key=env["MINIO_ROOT_USER"],
        secret=env["MINIO_ROOT_PASSWORD"],
        endpoint_url=env.get("S3_ENDPOINT", f"http://localhost:{env.get('MINIO_API_PORT', '9000')}"),
        use_listings_cache=False,
    )
    for name in BRONZE_TABLES:
        location = catalog.load_table(name).location()
        # List storage first and read the table second: a file written in between
        # is then not in the list, so it cannot be deleted.
        stored = {
            f"s3://{path}": (info["LastModified"], info["size"])
            for path, info in s3.find(f"{location.rstrip('/')}/", detail=True).items()
        }
        unused = unused_files(stored, used_files(catalog.load_table(name)), older_than)
        kinds = Counter("data" if "/data/" in path else "metadata" for path in unused)
        print(
            f"{name}: {len(unused)} of {len(stored)} files are unused and will be deleted "
            f"({kinds['data']} data, {kinds['metadata']} metadata, {mb(sum(unused.values()))})"
        )
        if dry_run:
            for path in sorted(unused):
                print(f"  {path}")
        else:
            for path in unused:
                s3.rm_file(path)


# ---- lake (DuckLake: silver and gold) ----


def lake_tables(con) -> list[str]:
    return [
        f"{schema}.{table}"
        for schema, table in con.execute(
            "SELECT schema_name, table_name FROM duckdb_tables() WHERE database_name = 'lake' ORDER BY ALL"
        ).fetchall()
        if schema in LAKE_SCHEMAS
    ]


def lake_fingerprint(con) -> Fingerprint:
    return {t: con.execute(checksum_sql(f"lake.{t}")).fetchone() for t in lake_tables(con)}


def lake_files(con) -> tuple[int, int]:
    return con.execute(
        "SELECT sum(file_count)::BIGINT, sum(file_size_bytes)::BIGINT FROM ducklake_table_info('lake')"
    ).fetchone()


def merge_lake(con, dry_run: bool) -> None:
    """DuckLake joins files that follow each other. Old versions stay readable."""
    count, size = lake_files(con)
    print(f"lake: {count} files, {mb(size)}")
    if dry_run:
        return
    con.execute("CALL ducklake_merge_adjacent_files('lake')")
    count, size = lake_files(con)
    print(f"lake: {count} files now, {mb(size)}")


def expire_lake(con, older_than: datetime, dry_run: bool) -> None:
    total = con.execute("SELECT count(*) FROM lake.snapshots()").fetchone()[0]
    old = con.execute(
        "SELECT snapshot_id FROM ducklake_expire_snapshots('lake', older_than => ?, dry_run => ?)",
        [older_than, dry_run],
    ).fetchall()
    print(f"lake: {len(old)} of {total} versions are old and {'would be' if dry_run else 'were'} expired")


def clean_lake(con, older_than: datetime, dry_run: bool) -> None:
    """Delete files DuckLake no longer needs, then files it never knew about."""
    for function, what in (
        ("ducklake_cleanup_old_files", "replaced or expired"),
        ("ducklake_delete_orphaned_files", "orphaned"),
    ):
        files = con.execute(
            f"SELECT * FROM {function}('lake', older_than => ?, dry_run => ?)", [older_than, dry_run]
        ).fetchall()
        print(f"lake: {len(files)} {what} files {'would be' if dry_run else 'were'} deleted")
        if dry_run:
            for file in files:
                print(f"  {file[0]}")


# ---- command line ----


def run(step: str, layer: str, as_of: datetime, dry_run: bool, env: dict[str, str]) -> None:
    keep_versions = as_of - timedelta(days=KEEP_VERSIONS_DAYS)
    keep_files = as_of - timedelta(days=KEEP_FILES_DAYS)
    if layer == "bronze":
        catalog = iceberg_catalog(env)
        fingerprint = lambda: bronze_fingerprint(catalog)  # noqa: E731
        steps = {
            "merge": lambda: merge_bronze(catalog, dry_run),
            "expire": lambda: expire_bronze(catalog, keep_versions, dry_run),
            "clean": lambda: clean_bronze(catalog, env, keep_files, dry_run),
        }
    else:
        con = lake_connection(env, read_only=False)  # DuckLake needs this for a dry run too
        fingerprint = lambda: lake_fingerprint(con)  # noqa: E731
        steps = {
            "merge": lambda: merge_lake(con, dry_run),
            "expire": lambda: expire_lake(con, keep_versions, dry_run),
            "clean": lambda: clean_lake(con, keep_files, dry_run),
        }
    before = fingerprint()
    steps[step]()
    check_same(before, fingerprint())


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Weekly cleanup of bronze (Iceberg) and lake (DuckLake).")
    parser.add_argument("step", choices=["merge", "expire", "clean"])
    parser.add_argument("layer", choices=["bronze", "lake"])
    parser.add_argument("--as-of", type=datetime.fromisoformat, default=None, help="default: now")
    parser.add_argument("--dry-run", action="store_true", help="show what would happen, change nothing")
    args = parser.parse_args(argv)
    as_of = args.as_of or datetime.now(UTC)
    if as_of.tzinfo is None:
        parser.error("--as-of needs a time zone, e.g. 2027-01-03T00:00:00+00:00")
    run(args.step, args.layer, as_of, args.dry_run, load_env())


if __name__ == "__main__":
    main()
