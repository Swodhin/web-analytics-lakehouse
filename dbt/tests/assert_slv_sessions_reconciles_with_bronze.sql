{#
  Reconciliation: for every date in bronze, silver must have the same number
  of sessions and the same revenue. Returns one row per date that disagrees,
  so an empty result means the test passes.
#}
with bronze as (
    select
        "date"                                                        as session_date,
        count(*)                                                      as sessions,
        sum(coalesce(totals.totalTransactionRevenue, 0)) / 1000000.0  as revenue_usd
    from {{ source('bronze', 'ga_sessions') }}
    group by 1
),

silver as (
    select
        session_date,
        count(*)          as sessions,
        sum(revenue_usd)  as revenue_usd
    from {{ ref('slv_sessions') }}
    group by 1
)

select
    coalesce(b.session_date, s.session_date) as session_date,
    b.sessions     as bronze_sessions,
    s.sessions     as silver_sessions,
    b.revenue_usd  as bronze_revenue_usd,
    s.revenue_usd  as silver_revenue_usd
from bronze as b
full outer join silver as s using (session_date)
where b.sessions is distinct from s.sessions
   or abs(coalesce(b.revenue_usd, 0) - coalesce(s.revenue_usd, 0)) >= 0.01
