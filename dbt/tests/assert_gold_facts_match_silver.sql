{#
  Reconciliation: for every date in the gold range, each fact must hold exactly
  the rows and money that silver holds. No row may be lost or repeated by the
  joins to the dimensions. Returns one row per date and number that disagrees.
#}
with silver as (
    select session_date, 'sessions' as what, count(*) as amount from {{ ref('slv_sessions') }} group by 1
    union all
    select session_date, 'transactions', sum(transactions) from {{ ref('slv_sessions') }} group by 1
    union all
    select session_date, 'session revenue', sum(revenue_usd) from {{ ref('slv_sessions') }} group by 1
    union all
    select session_date, 'hits', count(*) from {{ ref('slv_hits') }} group by 1
    union all
    select session_date, 'product rows', count(*) from {{ ref('slv_hit_products') }} group by 1
    union all
    select session_date, 'product revenue', sum(product_revenue_usd) from {{ ref('slv_hit_products') }} group by 1
    union all
    select session_date, 'orders', count(distinct (session_key, transaction_id))
    from {{ ref('slv_hits') }} where transaction_revenue_usd is not null and transaction_id is not null group by 1
    union all
    select session_date, 'order revenue', sum(transaction_revenue_usd)
    from {{ ref('slv_hits') }} where transaction_id is not null group by 1
),

gold as (
    select session_date, 'sessions' as what, count(*) as amount from {{ ref('fct_sessions') }} group by 1
    union all
    select session_date, 'transactions', sum(transactions) from {{ ref('fct_sessions') }} group by 1
    union all
    select session_date, 'session revenue', sum(revenue_usd) from {{ ref('fct_sessions') }} group by 1
    union all
    select session_date, 'hits', count(*) from {{ ref('fct_hits') }} group by 1
    union all
    select session_date, 'product rows', count(*) from {{ ref('fct_product_events') }} group by 1
    union all
    select session_date, 'product revenue', sum(product_revenue_usd) from {{ ref('fct_product_events') }} group by 1
    union all
    select session_date, 'orders', count(*) from {{ ref('fct_transactions') }} group by 1
    union all
    select session_date, 'order revenue', sum(order_revenue_usd) from {{ ref('fct_transactions') }} group by 1
)

select session_date, what, s.amount as silver_amount, g.amount as gold_amount
from (select * from silver where {{ in_gold_range() }}) as s
full outer join gold as g using (session_date, what)
where coalesce(s.amount, 0) <> coalesce(g.amount, 0)
