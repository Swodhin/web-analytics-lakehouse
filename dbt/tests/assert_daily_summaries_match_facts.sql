{#
  The three daily summaries must add up to the facts, for every date. Returns
  one row per date and number that disagrees.
#}
with facts as (
    select
        session_date,
        count(*) filter (is_counted_session)                          as sessions,
        count(*) filter (is_counted_session and is_bounce)            as bounced,
        count(*) filter (is_counted_session and reached_product_view) as product_view,
        count(*) filter (is_counted_session and reached_cart)         as cart,
        count(*) filter (is_counted_session and reached_checkout)     as checkout,
        count(*) filter (is_counted_session and reached_purchase)     as purchase,
        sum(pageviews)                                                as pageviews,
        sum(transactions)                                             as transactions,
        sum(revenue_usd)                                              as revenue
    from {{ ref('fct_sessions') }}
    group by 1
),

channel as (
    select session_date, sum(sessions) as sessions, sum(bounced_sessions) as bounced,
           sum(sessions_with_transaction) as purchase, sum(pageviews) as pageviews,
           sum(transactions) as transactions, sum(revenue_usd) as revenue
    from {{ ref('agg_daily_channel') }}
    group by 1
),

funnel as (
    select session_date, sum(sessions) as sessions, sum(sessions_product_view) as product_view,
           sum(sessions_cart) as cart, sum(sessions_checkout) as checkout, sum(sessions_purchase) as purchase
    from {{ ref('agg_funnel_daily') }}
    group by 1
),

product_facts as (
    select session_date, sum(product_revenue_usd) as revenue
    from {{ ref('fct_product_events') }}
    group by 1
),

product as (
    select session_date, sum(product_revenue_usd) as revenue
    from {{ ref('agg_product_daily') }}
    group by 1
)

select session_date, 'agg_daily_channel' as summary
from facts as f full outer join channel as a using (session_date)
where (f.sessions, f.bounced, f.purchase, f.pageviews, f.transactions, f.revenue)
      is distinct from (a.sessions, a.bounced, a.purchase, a.pageviews, a.transactions, a.revenue)

union all

select session_date, 'agg_funnel_daily'
from facts as f full outer join funnel as a using (session_date)
where (coalesce(f.sessions, 0), coalesce(f.product_view, 0), coalesce(f.cart, 0), coalesce(f.checkout, 0), coalesce(f.purchase, 0))
      <> (coalesce(a.sessions, 0), coalesce(a.product_view, 0), coalesce(a.cart, 0), coalesce(a.checkout, 0), coalesce(a.purchase, 0))

union all

select session_date, 'agg_product_daily'
from product_facts as f full outer join product as a using (session_date)
where coalesce(f.revenue, 0) <> coalesce(a.revenue, 0)
