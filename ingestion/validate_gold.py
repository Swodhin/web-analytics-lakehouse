"""Check the gold tables against the real source, BigQuery.

The dbt tests compare gold with silver. This script goes back to BigQuery and
works out the same numbers there, with its own SQL, so a mistake made in any
layer is caught. It only reads: nothing in BigQuery or the lake changes.

    1. totals     sessions, users, transactions, revenue, hits and product rows per day
    2. summaries  agg_daily_channel, agg_funnel_daily and agg_product_daily, row by row
    3. orders     every row of fct_transactions

Each check prints PASS or FAIL. The exit code is 1 if any check failed.

Usage (needs GCP_PROJECT and a Google login, like bronze --source bigquery)
-----
    python -m ingestion.validate_gold --start 2016-12-01 --end 2016-12-07
"""

# ruff: noqa: S608 (the SQL is built from constants in this file, never from user input)
from __future__ import annotations

import argparse
import sys
from datetime import date

import duckdb

from ingestion.validate_silver import SOURCE, WHERE, attach_silver, read_source

DAY = "PARSE_DATE('%Y%m%d', date) AS session_date"


def has_action(code: str) -> str:
    """BigQuery SQL: 1 when the session has a hit with this ecommerce action code, else 0."""
    return f"IF(EXISTS(SELECT 1 FROM UNNEST(hits) AS h WHERE h.eCommerceAction.action_type = '{code}'), 1, 0)"


# Money stays in micros here; it is divided once, when it is compared.
SOURCE_QUERIES = {
    "src_days": f"""
        SELECT {DAY}, SUM(totals.visits) AS sessions, COUNT(DISTINCT fullVisitorId) AS users,
               SUM(IFNULL(totals.transactions, 0)) AS transactions,
               SUM(IFNULL(totals.totalTransactionRevenue, 0)) AS revenue,
               SUM(ARRAY_LENGTH(hits)) AS hits,
               SUM((SELECT SUM(ARRAY_LENGTH(h.product)) FROM UNNEST(hits) AS h)) AS product_rows
        FROM {SOURCE} WHERE {WHERE} GROUP BY 1""",
    "src_users": f"SELECT COUNT(DISTINCT fullVisitorId) AS users FROM {SOURCE} WHERE {WHERE}",
    "src_groups": f"""
        SELECT {DAY}, channelGrouping AS channel, device.deviceCategory AS device,
               COUNT(*) AS sessions, SUM(IFNULL(totals.bounces, 0)) AS bounces,
               SUM(IFNULL(totals.pageviews, 0)) AS pageviews,
               SUM(IFNULL(totals.transactions, 0)) AS transactions,
               SUM(IFNULL(totals.totalTransactionRevenue, 0)) AS revenue,
               SUM({has_action("2")}) AS product_view, SUM({has_action("3")}) AS cart,
               SUM({has_action("5")}) AS checkout, COUNTIF(totals.transactions > 0) AS purchase
        FROM {SOURCE} WHERE {WHERE} AND totals.visits = 1 GROUP BY 1, 2, 3""",
    "src_products": f"""
        SELECT {DAY}, p.productSKU AS sku, COUNTIF(h.eCommerceAction.action_type = '2') AS views,
               COUNTIF(h.eCommerceAction.action_type = '3') AS adds,
               SUM(IF(h.eCommerceAction.action_type = '6', IFNULL(p.productQuantity, 0), 0)) AS units,
               SUM(IFNULL(p.productRevenue, 0)) AS revenue, COUNT(*) AS source_rows
        FROM {SOURCE}, UNNEST(hits) AS h, UNNEST(h.product) AS p
        WHERE {WHERE} AND p.isImpression IS NOT TRUE AND h.eCommerceAction.action_type IN ('2', '3', '6')
        GROUP BY 1, 2""",
    "src_orders": f"""
        SELECT {DAY}, fullVisitorId AS visitor, visitId AS visit_id,
               h.transaction.transactionId AS order_id, COUNT(*) AS purchases,
               SUM(h.transaction.transactionRevenue) AS revenue,
               SUM(IFNULL(h.transaction.transactionTax, 0)) AS tax,
               SUM(IFNULL(h.transaction.transactionShipping, 0)) AS shipping
        FROM {SOURCE}, UNNEST(hits) AS h
        WHERE {WHERE} AND h.transaction.transactionId IS NOT NULL
              AND h.transaction.transactionRevenue IS NOT NULL
        GROUP BY 1, 2, 3, 4""",
}

IN_RANGE = "session_date between $start and $end"
GOLD_VIEWS = f"""
create temp view g_days as
    select * from (
        select session_date, count(*) filter (is_counted_session) as sessions,
               count(distinct visitor_key) as users, sum(transactions) as transactions,
               sum(revenue_usd) as revenue_usd
        from lake.gold.fct_sessions where {IN_RANGE} group by 1)
    left join (select session_date, count(*) as hits from lake.gold.fct_hits group by 1) using (session_date)
    left join (select session_date, count(*) as product_rows
               from lake.gold.fct_product_events group by 1) using (session_date);
create temp view g_channel as select * from lake.gold.agg_daily_channel where {IN_RANGE};
create temp view g_funnel as select * from lake.gold.agg_funnel_daily where {IN_RANGE};
create temp view g_products as
    select a.*, p.product_sku
    from lake.gold.agg_product_daily as a join lake.gold.dim_product as p using (product_key)
    where {IN_RANGE};
create temp view g_orders as
    select t.*, v.full_visitor_id, s.visit_id
    from lake.gold.fct_transactions as t
    join lake.gold.dim_visitor as v using (visitor_key)
    join lake.silver.slv_sessions as s using (session_key)
    where t.session_date between $start and $end;
"""

SAME_GROUP = """g.session_date = b.session_date and g.channel_grouping = b.channel
                and g.device_category = b.device"""

# (section, name, query). A check passes when its query returns no rows.
CHECKS = [
    (
        "totals",
        "BigQuery returned every day asked for",
        """select d::date as missing_day
           from generate_series($start::timestamp, $end::timestamp, interval 1 day) as t(d)
           where d::date not in (select session_date from src_days)""",
    ),
    (
        "totals",
        "every day matches (sessions, users, transactions, revenue, hits, product rows)",
        """select b.*, g.* from src_days as b full join g_days as g using (session_date)
           where (b.sessions, b.users, b.transactions, b.hits, b.product_rows)
                 is distinct from (g.sessions, g.users, g.transactions, g.hits, g.product_rows)
              or round(b.revenue / 1e6, 2) is distinct from g.revenue_usd::double""",
    ),
    (
        "totals",
        "the number of different users over all days matches",
        """select b.users, g.users as gold_users from src_users as b,
                  (select count(distinct visitor_key) as users from lake.gold.fct_sessions
                   where session_date between $start and $end) as g
           where b.users <> g.users""",
    ),
    (
        "summaries",
        "every row of agg_daily_channel matches",
        f"""select b.*, g.* from src_groups as b full join g_channel as g on {SAME_GROUP}
            where (b.sessions, b.bounces, b.purchase, b.pageviews, b.transactions)
                  is distinct from
                  (g.sessions, g.bounced_sessions, g.sessions_with_transaction, g.pageviews, g.transactions)
               or round(b.revenue / 1e6, 2) is distinct from g.revenue_usd::double""",
    ),
    (
        "summaries",
        "every row of agg_funnel_daily matches",
        f"""select b.*, g.* from src_groups as b full join g_funnel as g on {SAME_GROUP}
            where (b.sessions, b.product_view, b.cart, b.checkout, b.purchase)
                  is distinct from (g.sessions, g.sessions_product_view, g.sessions_cart,
                                    g.sessions_checkout, g.sessions_purchase)""",
    ),
    (
        "summaries",
        "every row of agg_product_daily matches",
        """select b.*, g.* from src_products as b
           full join g_products as g on g.session_date = b.session_date and g.product_sku = b.sku
           where (b.views, b.adds, b.units) is distinct from (g.product_views, g.adds_to_cart, g.units_sold)
              -- silver rounds each product row to a cent, so allow half a cent for each
              or abs(b.revenue / 1e6 - g.product_revenue_usd::double) > 0.005 * b.source_rows + 1e-6""",
    ),
    (
        "orders",
        "every row of fct_transactions matches (purchases, revenue, tax, shipping)",
        """select b.*, g.* from src_orders as b
           full join g_orders as g on g.session_date = b.session_date and g.full_visitor_id = b.visitor
                and g.visit_id = b.visit_id and g.transaction_id = trim(b.order_id)
           where b.purchases is distinct from g.purchases
              or round(b.revenue / 1e6, 2) is distinct from g.order_revenue_usd::double
              or round(b.tax / 1e6, 2) is distinct from g.order_tax_usd::double
              or round(b.shipping / 1e6, 2) is distinct from g.order_shipping_usd::double""",
    ),
]

INFO = [
    (
        "per day: BigQuery (bq) next to gold",
        """select session_date, b.sessions as bq_sessions, g.sessions as gold_sessions,
                  b.transactions as bq_transactions, g.transactions as gold_transactions,
                  round(b.revenue / 1e6, 2) as bq_revenue, g.revenue_usd as gold_revenue
           from src_days as b full join g_days as g using (session_date) order by 1""",
    ),
    (
        "all days together",
        """select sum(g.sessions) as sessions, sum(g.transactions) as transactions,
                  sum(g.revenue_usd) as session_revenue,
                  (select count(*) from g_orders) as orders,
                  (select sum(order_revenue_usd) from g_orders) as order_revenue,
                  sum(g.hits) as hits, sum(g.product_rows) as product_rows from g_days as g""",
    ),
    (
        "funnel, all days together",
        """select sum(sessions) as sessions, sum(sessions_product_view) as product_view,
                  sum(sessions_cart) as cart, sum(sessions_checkout) as checkout,
                  sum(sessions_purchase) as purchase from g_funnel""",
    ),
]


def run_checks(con, start: date, end: date) -> int:
    """Print every check and info table. Returns the number of failed checks."""

    def dates(sql: str) -> str:
        return sql.replace("$start", f"date '{start}'").replace("$end", f"date '{end}'")

    con.execute(dates(GOLD_VIEWS))
    failed = 0
    for section, name, sql in CHECKS:
        rows = con.sql(dates(sql))
        bad = len(rows.fetchall())
        print(f"{'PASS' if bad == 0 else 'FAIL'}  {section}: {name}" + (f": {bad} rows" if bad else ""))
        if bad:
            failed += 1
            con.sql(dates(sql)).limit(5).show(max_width=220)
    for name, sql in INFO:
        print(f"INFO  {name}")
        con.sql(sql).show(max_width=220, max_rows=40)
    print(f"{len(CHECKS) - failed} of {len(CHECKS)} checks passed")
    return failed


def main(argv: list[str] | None = None) -> int:
    from ingestion.settings import load_env

    parser = argparse.ArgumentParser(description="Compare gold with BigQuery.")
    parser.add_argument("--start", type=date.fromisoformat, required=True, help="e.g. 2016-12-01")
    parser.add_argument("--end", type=date.fromisoformat, required=True, help="e.g. 2016-12-07")
    args = parser.parse_args(argv)

    env = load_env()
    con = duckdb.connect()
    attach_silver(con, env)
    read_source(con, env["GCP_PROJECT"], args.start, args.end, SOURCE_QUERIES)
    return 1 if run_checks(con, args.start, args.end) else 0


if __name__ == "__main__":
    sys.exit(main())
