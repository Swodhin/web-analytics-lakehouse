"""Tests for the synthetic GA sessions generator.

They check the things later steps rely on: the schema matches the BigQuery
source, reruns are identical, and the modelling traps are really present.
"""

from datetime import date

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from ingestion.synthetic import generate_ga_sessions as gen

DAY = date(2016, 11, 15)


@pytest.fixture(scope="module")
def week() -> pa.Table:
    days = [date(2016, 11, d) for d in range(10, 17)]
    return pa.concat_tables(gen.day_table(d, sessions_per_day=60) for d in days)


def test_schema_matches_source_columns():
    table = gen.day_table(DAY)
    assert table.schema.equals(gen.SCHEMA)
    assert table.schema.names == [
        "fullVisitorId",
        "visitId",
        "visitNumber",
        "visitStartTime",
        "date",
        "channelGrouping",
        "totals",
        "trafficSource",
        "device",
        "geoNetwork",
        "hits",
    ]
    # fullVisitorId must stay a string; date is text like the source.
    assert table.schema.field("fullVisitorId").type == pa.string()
    assert table.schema.field("date").type == pa.string()


def test_same_day_and_seed_gives_identical_rows():
    assert gen.day_table(DAY).equals(gen.day_table(DAY))
    assert not gen.day_table(DAY, seed=1).equals(gen.day_table(DAY, seed=2))


def test_date_column_is_the_requested_day():
    dates = set(gen.day_table(DAY).column("date").to_pylist())
    assert dates == {"20161115"}


def test_midnight_sessions_appear_under_two_dates(week):
    rows = week.select(["fullVisitorId", "visitId", "date"]).to_pylist()
    dates_by_visit: dict[tuple, set] = {}
    for r in rows:
        dates_by_visit.setdefault((r["fullVisitorId"], r["visitId"]), set()).add(r["date"])
    split = [d for d in dates_by_visit.values() if len(d) > 1]
    assert split, "expected some sessions to cross midnight"
    # ...but (fullVisitorId, visitId, date) is unique: the guide's session key.
    assert len({(r["fullVisitorId"], r["visitId"], r["date"]) for r in rows}) == len(rows)


def test_transactions_match_purchase_hits(week):
    sessions = week.to_pylist()
    tx = sum(s["totals"]["transactions"] or 0 for s in sessions)
    purchase_hits = sum(
        1 for s in sessions for h in s["hits"] if h["eCommerceAction"]["action_type"] == gen.ACT_PURCHASE
    )
    assert tx == purchase_hits > 0


def test_money_is_in_micros(week):
    revenue = [
        s["totals"]["totalTransactionRevenue"]
        for s in week.to_pylist()
        if s["totals"]["totalTransactionRevenue"]
    ]
    assert revenue and all(isinstance(v, int) and v >= 1_000_000 for v in revenue)


def test_impressions_are_flagged_and_never_carry_revenue(week):
    products = [p for s in week.to_pylist() for h in s["hits"] for p in h["product"]]
    impressions = [p for p in products if p["isImpression"]]
    assert impressions
    assert all(p["productRevenue"] is None for p in impressions)


def test_placeholders_and_nulls_are_present(week):
    sessions = week.to_pylist()
    assert any(s["geoNetwork"]["city"] == gen.NA_DEMO for s in sessions)
    assert any(s["totals"]["visits"] is None for s in sessions) or len(sessions) < 200
    assert any(s["totals"]["timeOnSite"] is None for s in sessions)


def test_bounces_have_exactly_one_hit(week):
    for s in week.to_pylist():
        if s["totals"]["bounces"] == 1:
            assert len(s["hits"]) == 1


def test_write_range_writes_one_file_per_day(tmp_path):
    files = gen.write_range(date(2017, 2, 27), date(2017, 3, 1), tmp_path, sessions_per_day=5)
    assert [f.name for f in files] == [
        "ga_sessions_20170227.parquet",
        "ga_sessions_20170228.parquet",
        "ga_sessions_20170301.parquet",
    ]
    assert pq.read_schema(files[0]).equals(gen.SCHEMA)


def test_only_orders_have_a_clean_category(week):
    """Like the source: menu paths on pages, one clean name on checkout and purchase rows."""
    categories = {True: set(), False: set()}
    for s in week.to_pylist():
        for h in s["hits"]:
            in_order = h["eCommerceAction"]["action_type"] in (gen.ACT_CHECKOUT, gen.ACT_PURCHASE)
            categories[in_order].update(p["v2ProductCategory"] for p in h["product"])
    assert categories[True] and not any("/" in c for c in categories[True])
    assert any(c.startswith("Home/") for c in categories[False])
