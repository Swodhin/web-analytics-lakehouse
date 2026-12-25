"""Check the silver tables against the real source, BigQuery, before gold is built.

The dbt tests compare silver with bronze, our own copy. This script goes back
to BigQuery itself, so a mistake made while loading bronze is caught too. It
only reads: nothing in BigQuery, bronze or silver changes.

    1. relationships  every session, hit and product row, compared one by one
    2. orders         one order ID in a session is one order, with all its purchases
    3. revenue        session, order and product revenue in dollars

Each check prints PASS or FAIL. Lines marked INFO describe the data and cannot
fail. The exit code is 1 if any check failed.

Usage (needs GCP_PROJECT and a Google login, like bronze --source bigquery)
-----
    python -m ingestion.validate_silver --start 2016-12-01 --end 2016-12-07
"""

# ruff: noqa: S608 (the SQL is built from constants in this file, never from user input)
from __future__ import annotations

import argparse
import sys
from datetime import date

import duckdb

SOURCE = "`bigquery-public-data.google_analytics_sample.ga_sessions_*`"
WHERE = "_TABLE_SUFFIX BETWEEN @start AND @end"
# Stop a query that would read more than this (the sandbox allows 1 TB a month).
MAX_BYTES = 5 * 10**9

# Written separately from sql/ga_sessions_day.sql on purpose: sharing that
# query would hide its mistakes. Money stays in micros here.
SOURCE_QUERIES = {
    "src_sessions": f"""
        SELECT PARSE_DATE('%Y%m%d', date) AS session_date, fullVisitorId AS visitor, visitId AS visit_id,
               IFNULL(totals.visits, 0) AS visits, IFNULL(totals.hits, 0) AS hits,
               IFNULL(totals.pageviews, 0) AS pageviews, IFNULL(totals.transactions, 0) AS transactions,
               IFNULL(totals.totalTransactionRevenue, 0) AS revenue,
               ARRAY_LENGTH(hits) AS hit_rows
        FROM {SOURCE} WHERE {WHERE}""",
    "src_hits": f"""
        SELECT PARSE_DATE('%Y%m%d', date) AS session_date, fullVisitorId AS visitor, visitId AS visit_id,
               h.hitNumber AS hit_number, h.type AS hit_type,
               IFNULL(h.eCommerceAction.action_type, '0') AS action,
               h.transaction.transactionId AS order_id, h.transaction.transactionRevenue AS revenue,
               h.transaction.transactionTax AS tax, h.transaction.transactionShipping AS shipping,
               ARRAY_LENGTH(h.product) AS products,
               (SELECT COUNTIF(p.isImpression) FROM UNNEST(h.product) AS p) AS impressions,
               (SELECT IFNULL(SUM(p.productQuantity), 0) FROM UNNEST(h.product) AS p) AS quantity,
               (SELECT IFNULL(SUM(p.productRevenue), 0) FROM UNNEST(h.product) AS p) AS product_revenue
        FROM {SOURCE}, UNNEST(hits) AS h WHERE {WHERE}""",
    "src_sold": f"""
        SELECT PARSE_DATE('%Y%m%d', date) AS session_date, fullVisitorId AS visitor, visitId AS visit_id,
               h.hitNumber AS hit_number, h.transaction.transactionId AS order_id, i + 1 AS product_index,
               p.productSKU AS sku, p.productPrice AS price, p.productQuantity AS quantity,
               p.productRevenue AS revenue
        FROM {SOURCE}, UNNEST(hits) AS h, UNNEST(h.product) AS p WITH OFFSET AS i
        WHERE {WHERE} AND h.eCommerceAction.action_type = '6'""",
}

# Silver, with the visitor and visit IDs put back on every row, so rows are
# matched on the source's own IDs and not on our hashed keys.
SILVER_VIEWS = """
create temp view s_sessions as
    select * from lake.silver.slv_sessions where session_date between $start and $end;
create temp view s_hits as
    select h.*, s.full_visitor_id, s.visit_id
    from lake.silver.slv_hits as h left join lake.silver.slv_sessions as s using (session_key)
    where h.session_date between $start and $end;
create temp view s_products as
    select * from lake.silver.slv_hit_products where session_date between $start and $end;
create temp view s_products_per_hit as
    select hit_key, count(*) as products, count(*) filter (is_impression) as impressions,
           sum(product_quantity) as quantity, sum(product_revenue_usd) as revenue_usd
    from s_products group by hit_key;
-- A purchase is a hit with an order ID and revenue. The confirmation page is often
-- recorded a second time, with the ID but without revenue; that is not a purchase.
create temp view s_purchases as
    select * from s_hits where transaction_id is not null and transaction_revenue_usd is not null;
-- An order is one order ID in a session. It can contain several purchases.
create temp view s_orders as
    select session_key, session_date, full_visitor_id, visit_id, transaction_id,
           count(transaction_revenue_usd) as purchases, sum(transaction_revenue_usd) as revenue_usd
    from s_hits where transaction_id is not null
    group by all;
-- The same orders worked out from the source alone, in micros.
create temp view src_orders as
    select session_date, visitor, visit_id, trim(order_id) as order_id, count(*) as hits,
           count(*) filter (revenue > 0) as hits_with_revenue,
           sum(revenue) as revenue
    from src_hits where nullif(trim(order_id), '') is not null
    group by all;
"""

SAME_SESSION = "s.session_date = b.session_date and s.full_visitor_id = b.visitor and s.visit_id = b.visit_id"

# (section, name, query). A check passes when its query returns no rows.
CHECKS = [
    (
        "relationships",
        "a session appears once per date in the source",
        """select session_date, visitor, visit_id, count(*) as copies
           from src_sessions group by all having count(*) > 1""",
    ),
    (
        "relationships",
        "a hit number appears once per session in the source",
        """select session_date, visitor, visit_id, hit_number, count(*) as copies
           from src_hits group by all having count(*) > 1""",
    ),
    (
        "relationships",
        "every session matches BigQuery (visits, hits, pageviews, transactions, revenue)",
        f"""select b.*, s.session_key, s.revenue_usd
            from src_sessions as b full join s_sessions as s on {SAME_SESSION}
            where b.visitor is null or s.session_key is null
               or s.is_counted_session <> (b.visits = 1) or s.hits <> b.hits or s.pageviews <> b.pageviews
               or s.transactions <> b.transactions or s.revenue_usd <> round(b.revenue / 1e6, 2)""",
    ),
    (
        "relationships",
        "every hit matches BigQuery (session, type, action, order ID, order money)",
        f"""select b.*, s.hit_key, s.transaction_id, s.transaction_revenue_usd
            from src_hits as b full join s_hits as s on {SAME_SESSION} and s.hit_number = b.hit_number
            where b.visitor is null or s.hit_key is null
               or s.hit_type is distinct from b.hit_type or s.ecommerce_action_type <> b.action
               or s.transaction_id is distinct from nullif(trim(b.order_id), '')
               or s.transaction_revenue_usd is distinct from round(b.revenue / 1e6, 2)
               or s.transaction_tax_usd is distinct from round(b.tax / 1e6, 2)
               or s.transaction_shipping_usd is distinct from round(b.shipping / 1e6, 2)""",
    ),
    (
        "relationships",
        "every hit has the same products as BigQuery (count, impressions, quantity, revenue)",
        f"""select b.*, p.products as silver_products, p.revenue_usd as silver_revenue_usd
            from src_hits as b join s_hits as s on {SAME_SESSION} and s.hit_number = b.hit_number
            left join s_products_per_hit as p using (hit_key)
            where coalesce(p.products, 0) <> b.products or coalesce(p.impressions, 0) <> b.impressions
               or coalesce(p.quantity, 0) <> b.quantity
               -- each product is rounded to a cent, so allow half a cent for each
               or abs(coalesce(p.revenue_usd, 0) - b.product_revenue / 1e6) > 0.005 * b.products + 1e-6""",
    ),
    (
        "relationships",
        "every hit belongs to a session",
        "select hit_key from s_hits where full_visitor_id is null",
    ),
    (
        "relationships",
        "every product belongs to a hit",
        "select hit_product_key from s_products anti join s_hits using (hit_key)",
    ),
    (
        "relationships",
        "each hit and product has the same date as its session",
        """select h.hit_key from s_hits as h join s_sessions as s using (session_key)
           where h.session_date <> s.session_date
           union all
           select p.hit_key from s_products as p join s_hits as h using (hit_key)
           where p.session_date <> h.session_date or p.session_key <> h.session_key""",
    ),
    (
        "orders",
        "an order ID is never used by two different sessions",
        """select transaction_id, count(distinct session_key) as sessions
           from s_hits where transaction_id is not null
           group by all having count(distinct session_key) > 1""",
    ),
    (
        "orders",
        "every order has a purchase with revenue",
        "select * from src_orders where hits_with_revenue = 0",
    ),
    (
        "orders",
        "every order matches BigQuery (purchases, revenue added up)",
        f"""select b.*, s.transaction_id, s.purchases, s.revenue_usd
            from src_orders as b full join s_orders as s
                 on {SAME_SESSION} and s.transaction_id = b.order_id
            where b.visitor is null or s.session_key is null
               or s.purchases <> b.hits_with_revenue
               or s.revenue_usd is distinct from round(b.revenue / 1e6, 2)""",
    ),
    (
        "orders",
        "each session has as many purchases as totals.transactions says",
        """select s.session_date, s.full_visitor_id, s.visit_id, s.transactions, count(p.hit_key) as purchases
           from s_sessions as s left join s_purchases as p using (session_key)
           group by all having s.transactions <> count(p.hit_key)""",
    ),
    (
        "revenue",
        "a session with one purchase has the revenue of that purchase",
        """select s.session_date, s.full_visitor_id, s.visit_id, s.revenue_usd,
                  coalesce(sum(p.transaction_revenue_usd), 0) as purchases_usd
           from s_sessions as s left join s_purchases as p using (session_key)
           where s.transactions <= 1
           group by all having s.revenue_usd <> coalesce(sum(p.transaction_revenue_usd), 0)""",
    ),
]

INFO = [
    (
        "per day: BigQuery (bq) next to silver (slv)",
        """select b.*, s.* exclude (session_date) from (
               select session_date, count(*) as bq_sessions, sum(visits) as bq_visits,
                      sum(hit_rows) as bq_hits,
                      sum(transactions) as bq_purchases, round(sum(revenue) / 1e6, 2) as bq_revenue
               from src_sessions group by 1) as b
           full join (
               select session_date, count(*) as slv_sessions,
                      count(*) filter (is_counted_session) as slv_visits,
                      sum(hits) as slv_hits, sum(transactions) as slv_purchases,
                      sum(revenue_usd) as slv_revenue
               from s_sessions group by 1) as s using (session_date)
           order by 1""",
    ),
    (
        "rows in the source and in silver",
        """select (select count(*) from src_hits) as bq_hits, (select count(*) from s_hits) as slv_hits,
                  (select sum(products) from src_hits) as bq_products,
                  (select count(*) from s_products) as slv_products""",
    ),
    (
        "hits and purchases per order",
        """select hits, hits_with_revenue as purchases, count(*) as orders,
                  round(sum(revenue) / 1e6, 2) as revenue
           from src_orders group by all order by all""",
    ),
    (
        "purchase hits (action 6) and order IDs",
        """select action = '6' as is_purchase_hit, nullif(trim(order_id), '') is not null as has_order_id,
                  revenue is not null as has_revenue, product_revenue > 0 as has_product_revenue,
                  hit_type, count(*) as hits
           from src_hits where action = '6' or order_id is not null group by all order by all""",
    ),
    (
        "orders and purchases, and their revenue next to session revenue",
        """select (select sum(revenue_usd) from s_sessions) as session_revenue,
                  (select sum(revenue_usd) from s_orders) as order_revenue,
                  (select count(*) from s_hits where transaction_id is not null) as order_hits,
                  (select count(*) from s_purchases) as purchases,
                  (select count(*) from s_orders) as orders,
                  (select sum(product_revenue_usd) from s_products) as product_revenue""",
    ),
    (
        "sessions with several purchases: they can add up to more than the session",
        """select s.session_date, s.visit_id, s.transactions as purchases,
                  count(distinct p.transaction_id) as orders, s.revenue_usd as session_revenue,
                  sum(p.transaction_revenue_usd) as purchases_added_up,
                  sum(p.transaction_revenue_usd) - s.revenue_usd as difference
           from s_sessions as s join s_purchases as p using (session_key)
           where s.transactions > 1
           group by s.session_date, s.visit_id, s.transactions, s.revenue_usd order by 1, 2""",
    ),
    (
        "sessions that continue after midnight (same visitor and visit ID on two dates)",
        """select count(*) as visits, sum(transactions) as purchases, sum(revenue) / 1e6 as revenue
           from (select visitor, visit_id, sum(transactions) as transactions, sum(revenue) as revenue
                 from src_sessions group by all having count(distinct session_date) > 1)""",
    ),
    (
        "purchase revenue and product revenue: what do they include?",
        """with sold as (
               select session_date, visitor, visit_id, hit_number, count(*) as products,
                      sum(revenue) as product_revenue, sum(price * quantity) as items
               from src_sold where revenue is not null group by all)
           select sold.products > 1 as several_products, count(*) as purchases,
                  count(*) filter (abs(sold.product_revenue - revenue) < 10000) as equals_purchase_total,
                  count(*) filter (abs(sold.product_revenue - items) < 10000) as equals_price_x_quantity,
                  count(*) filter (abs(revenue - items - coalesce(tax, 0) - coalesce(shipping, 0)) < 10000)
                      as total_is_items_tax_shipping,
                  round(sum(revenue) / 1e6, 2) as purchase_total,
                  round(sum(sold.product_revenue) / 1e6, 2) as product_revenue,
                  round(sum(items) / 1e6, 2) as price_x_quantity,
                  round(sum(coalesce(tax, 0) + coalesce(shipping, 0)) / 1e6, 2) as tax_and_shipping
           from src_hits join sold using (session_date, visitor, visit_id, hit_number)
           group by 1 order by 1""",
    ),
    (
        "purchases with several products: how is the extra (revenue - price x quantity) shared?",
        """with sold as (
               select *, revenue - price * quantity as extra,
                      sum(revenue - price * quantity) over o as purchase_extra,
                      count(*) over o as n, sum(quantity) over o as purchase_quantity,
                      sum(price * quantity) over o as purchase_items
               from src_sold where revenue is not null
               window o as (partition by session_date, visitor, visit_id, hit_number))
           select count(*) as product_rows,
                  count(*) filter (abs(extra - purchase_extra / n) < 10000) as same_for_each_product,
                  count(*) filter (abs(extra - purchase_extra * quantity / purchase_quantity) < 10000)
                      as by_quantity,
                  count(*) filter (
                      abs(extra - purchase_extra * price * quantity / nullif(purchase_items, 0)) < 10000)
                      as by_value
           from sold where n > 1 and purchase_extra > 10000""",
    ),
    (
        "example purchases with several products",
        """select visit_id, hit_number, order_id, product_index as i, sku, price / 1e6 as price, quantity,
                  revenue / 1e6 as revenue, (revenue - price * quantity) / 1e6 as extra
           from src_sold where revenue is not null
           qualify count(*) over (partition by visitor, visit_id, hit_number) between 2 and 4
           order by visit_id, hit_number, i limit 12""",
    ),
    (
        "cents lost by rounding each product to two decimals",
        """select round((select sum(revenue) from src_sold) / 1e6, 4) as bq_product_revenue,
                  (select sum(product_revenue_usd) from s_products) as slv_product_revenue,
                  (select count(*) from src_sold where revenue % 10000 <> 0) as products_with_part_cents""",
    ),
    (
        "the order checked by hand (visit 1480642110)",
        """select hit_number, hit_type, action, order_id, revenue / 1e6 as revenue, tax / 1e6 as tax,
                  shipping / 1e6 as shipping, quantity, product_revenue / 1e6 as product_revenue
           from src_hits where visit_id = 1480642110 and (action = '6' or order_id is not null) order by 1""",
    ),
]


def read_source(con, project: str, start: date, end: date, queries: dict[str, str] | None = None) -> None:
    """Copy the source queries from BigQuery into temporary DuckDB tables.

    validate_gold.py passes its own queries; by default these are silver's.
    """
    from google.cloud import bigquery

    client = bigquery.Client(project=project)
    config = bigquery.QueryJobConfig(
        maximum_bytes_billed=MAX_BYTES,
        query_parameters=[
            bigquery.ScalarQueryParameter("start", "STRING", f"{start:%Y%m%d}"),
            bigquery.ScalarQueryParameter("end", "STRING", f"{end:%Y%m%d}"),
        ],
    )
    for name, sql in (queries or SOURCE_QUERIES).items():
        job = client.query(sql, job_config=config)
        rows = job.result().to_arrow(create_bqstorage_client=False)
        con.register("rows_in", rows)
        con.execute(f"create temp table {name} as select * from rows_in")
        con.unregister("rows_in")
        print(f"BigQuery -> {name}: {len(rows)} rows, {job.total_bytes_processed / 1e6:.0f} MB read")


def attach_silver(con, env: dict[str, str]) -> None:
    """Attach the DuckLake read-only (the same settings as dbt/profiles.yml)."""
    for extension in ("httpfs", "ducklake", "postgres"):
        con.execute(f"install {extension}; load {extension}")
    endpoint = f"{env.get('MINIO_HOST', 'localhost')}:{env.get('MINIO_API_PORT', '9000')}"
    con.execute(
        f"""create secret minio (type s3, key_id '{env["MINIO_ROOT_USER"]}',
            secret '{env["MINIO_ROOT_PASSWORD"]}', region 'us-east-1', endpoint '{endpoint}',
            url_style 'path', use_ssl false)"""
    )
    con.execute(
        f"""attach 'ducklake:postgres:dbname=ducklake host={env.get("POSTGRES_HOST", "localhost")}
            port={env.get("POSTGRES_PORT", "5432")} user={env["DUCKLAKE_DB_USER"]}
            password={env["DUCKLAKE_DB_PASSWORD"]}' as lake (read_only)"""
    )


def run_checks(con, start: date, end: date) -> int:
    """Print every check and info table. Returns the number of failed checks."""
    con.execute(SILVER_VIEWS.replace("$start", f"date '{start}'").replace("$end", f"date '{end}'"))
    failed = 0
    section = None
    for group, name, sql in CHECKS:
        if group != section:
            print(f"\n== {group}")
            section = group
        rows = con.sql(sql)
        bad = rows.count("*").fetchone()[0]
        print(f"{'PASS' if bad == 0 else 'FAIL'}  {name}" + (f": {bad} rows" if bad else ""))
        if bad:
            failed += 1
            rows.limit(5).show(max_width=220)
    print("\n== about the data")
    for name, sql in INFO:
        print(f"INFO  {name}")
        con.sql(sql).show(max_width=220, max_rows=40)
    print(f"{len(CHECKS) - failed} of {len(CHECKS)} checks passed")
    return failed


def main(argv: list[str] | None = None) -> int:
    from ingestion.settings import load_env

    parser = argparse.ArgumentParser(description="Compare silver with BigQuery, row by row.")
    parser.add_argument("--start", type=date.fromisoformat, required=True, help="e.g. 2016-12-01")
    parser.add_argument("--end", type=date.fromisoformat, required=True, help="e.g. 2016-12-07")
    args = parser.parse_args(argv)

    env = load_env()
    con = duckdb.connect()
    attach_silver(con, env)
    read_source(con, env["GCP_PROJECT"], args.start, args.end)
    return 1 if run_checks(con, args.start, args.end) else 0


if __name__ == "__main__":
    sys.exit(main())
