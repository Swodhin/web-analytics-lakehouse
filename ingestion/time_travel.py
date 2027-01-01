"""Show that time travel works: read old versions of the bronze, silver and gold tables.

Every change to an Iceberg or DuckLake table makes a new version (a snapshot).
The old versions stay readable until the maintenance DAG expires them. This
script reads each table as it was at the end of each day (UTC) that changed it,
and prints what it finds. It only reads.

    python -m ingestion.time_travel
"""

from __future__ import annotations

from datetime import UTC, datetime

from ingestion.bronze import SESSIONS_TABLE
from ingestion.settings import iceberg_catalog, lake_connection, load_env

# DuckLake table -> the numbers to show for each version.
LAKE_TABLES = {
    "silver.slv_sessions": "count(*), min(session_date), max(session_date), sum(revenue_usd)",
    "gold.fct_sessions": "count(*), min(session_date), max(session_date), sum(revenue_usd)",
}


def last_per_day(versions: list[tuple[int, datetime]]) -> list[tuple[int, datetime]]:
    """Keep the last version of each UTC day. `versions` is (version id, time)."""
    days = {}
    for version, at in sorted(versions, key=lambda v: v[1]):
        days[at.astimezone(UTC).date()] = (version, at)
    return list(days.values())


def show(title: str, rows: list[tuple]) -> None:
    print(f"\n{title}")
    print(f"  {'version':>20}  {'time (UTC)':<19}  {'sessions':>9}  {'first day':<10}  last day    revenue")
    for version, at, sessions, first, last, revenue in rows:
        money = "" if revenue is None else f"${revenue:,.2f}"
        when = at.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")
        print(f"  {version:>20}  {when}  {sessions:>9,}  {first}  {last}  {money}".rstrip())


def bronze_versions(catalog) -> list[tuple]:
    import pyarrow.compute as pc

    table = catalog.load_table(SESSIONS_TABLE)
    versions = [
        (s.snapshot_id, datetime.fromtimestamp(s.timestamp_ms / 1000, UTC)) for s in table.metadata.snapshots
    ]
    rows = []
    for version, at in last_per_day(versions):
        dates = table.scan(snapshot_id=version, selected_fields=("date",)).to_arrow()["date"]
        rows.append((version, at, len(dates), pc.min(dates).as_py(), pc.max(dates).as_py(), None))
    return rows


def lake_versions(con, table: str, numbers: str) -> list[tuple]:
    import duckdb

    con.execute("SET TimeZone = 'UTC'")
    versions = con.execute("SELECT snapshot_id, snapshot_time FROM lake.snapshots()").fetchall()
    rows = []
    for version, at in last_per_day(versions):
        try:
            found = con.execute(f"SELECT {numbers} FROM lake.{table} AT (VERSION => {version})").fetchone()
        except duckdb.CatalogException:
            continue  # the table did not exist yet in this version
        if found[0]:
            rows.append((version, at, *found))
    return rows


def main() -> None:
    env = load_env()
    show(f"Iceberg: bronze.{SESSIONS_TABLE}", bronze_versions(iceberg_catalog(env)))
    con = lake_connection(env)
    for table, numbers in LAKE_TABLES.items():
        show(f"DuckLake: {table}", lake_versions(con, table, numbers))


if __name__ == "__main__":
    main()
