"""A tiny gold layer in memory, so the tests need no Docker, no lake and no language model."""

import duckdb
import pytest

from agent.lake import Lake, create_views
from agent.ossie import Ossie
from agent.tools import Analyst

# date, visitor, channel, device, place, bounced, bought, transactions, revenue
SESSIONS = [
    ("2017-02-01", "ann", "c1", "d1", "g1", False, True, 2, 30.00),
    ("2017-02-15", "bob", "c2", "d2", "g2", True, False, 0, 0.00),
    ("2017-03-01", "ann", "c1", "d1", "g1", False, True, 1, 50.00),
    ("2017-03-02", "cat", "c1", "d2", "g2", False, False, 0, 0.00),
    ("2017-03-31", "dan", "c2", "d2", "g1", False, True, 1, 10.50),
]
DIMENSIONS = {
    "dim_channel": [
        {"channel_key": "c1", "channel_grouping": "Organic Search"},
        {"channel_key": "c2", "channel_grouping": "Direct"},
    ],
    "dim_device": [
        {"device_key": "d1", "device_category": "desktop", "is_mobile": False},
        {"device_key": "d2", "device_category": "mobile", "is_mobile": True},
    ],
    "dim_geography": [
        {"geography_key": "g1", "country": "United States"},
        {"geography_key": "g2", "country": "Côte d'Ivoire"},
    ],
    "dim_product": [{"product_key": "p1", "product_name": "Mug", "product_category": "Drinkware"}],
}
TYPES = {
    "String": "VARCHAR",
    "Integer": "BIGINT",
    "Decimal": "DECIMAL(18,2)",
    "Date": "DATE",
    "Boolean": "BOOLEAN",
}


def insert(con, table: str, row: dict) -> None:
    names, marks = ", ".join(row), ", ".join("?" * len(row))
    con.execute(f"INSERT INTO gold.{table} ({names}) VALUES ({marks})", list(row.values()))


@pytest.fixture(scope="session")
def ossie() -> Ossie:
    return Ossie()


@pytest.fixture
def analyst(ossie) -> Analyst:
    con = duckdb.connect()
    con.execute("CREATE SCHEMA gold")
    for d in ossie.datasets.values():
        columns = ", ".join(f"{f.column} {TYPES[f.datatype]}" for f in d.fields.values())
        con.execute(f"CREATE TABLE gold.{d.table} ({columns})")
    for i, (day, visitor, channel, device, place, bounced, bought, count, revenue) in enumerate(SESSIONS):
        insert(
            con,
            "fct_sessions",
            {
                "session_key": str(i),
                "session_date": day,
                "visitor_key": visitor,
                "channel_key": channel,
                "device_key": device,
                "geography_key": place,
                "is_counted_session": True,
                "is_bounce": bounced,
                "reached_purchase": bought,
                "transactions": count,
                "revenue_usd": revenue,
            },
        )
    for table, rows in DIMENSIONS.items():
        for row in rows:
            insert(con, table, row)
    con.execute(
        "INSERT INTO gold.dim_date (date_day, year_month) SELECT d, strftime(d, '%Y-%m') "
        "FROM (SELECT "
        "unnest(generate_series(DATE '2017-02-01', DATE '2017-03-31', INTERVAL 1 DAY))::DATE AS d)"
    )
    insert(
        con,
        "agg_product_daily",
        {"session_date": "2017-03-01", "product_key": "p1", "units_sold": 3, "product_revenue_usd": 45},
    )
    create_views(con, ossie)
    return Analyst(ossie, Lake(ossie, con))
