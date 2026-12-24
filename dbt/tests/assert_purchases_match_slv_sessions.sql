{#
  A purchase is a hit that has an order ID and revenue. Each session must have
  as many purchases as its own total says (totals.transactions).

  Purchases are not orders. An order is one order ID in a session, and it can
  contain several purchases, so count orders by order ID.

  Where a session has one purchase, its revenue must also equal the session's.
  With several purchases the sum can be a few dollars higher than the session
  revenue, so total revenue always comes from slv_sessions.
#}
with purchases as (
    select
        session_key,
        count(*)                     as purchases,
        sum(transaction_revenue_usd) as revenue_usd
    from {{ ref('slv_hits') }}
    where transaction_id is not null
      and transaction_revenue_usd is not null
    group by session_key
)

select
    s.session_key,
    s.transactions             as session_purchases,
    coalesce(p.purchases, 0)   as hit_purchases,
    s.revenue_usd              as session_revenue_usd,
    coalesce(p.revenue_usd, 0) as hit_revenue_usd
from {{ ref('slv_sessions') }} as s
left join purchases as p using (session_key)
where s.transactions <> coalesce(p.purchases, 0)
   or (s.transactions <= 1 and s.revenue_usd <> coalesce(p.revenue_usd, 0))
