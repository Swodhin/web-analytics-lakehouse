{#
  An order is a purchase hit that has revenue. Counted that way, each session
  must have as many orders as its own total says (totals.transactions).
  Counting order IDs instead would be wrong: one visit can buy twice under the
  same ID.

  Where a session has one order, its revenue must also equal the session's.
  With several orders the sum can be a few dollars higher than the session
  revenue, so total revenue always comes from slv_sessions.
#}
with orders as (
    select
        session_key,
        count(*)                     as orders,
        sum(transaction_revenue_usd) as revenue_usd
    from {{ ref('slv_hits') }}
    where transaction_id is not null
      and transaction_revenue_usd is not null
    group by session_key
)

select
    s.session_key,
    s.transactions            as session_orders,
    coalesce(o.orders, 0)     as hit_orders,
    s.revenue_usd             as session_revenue_usd,
    coalesce(o.revenue_usd, 0) as hit_revenue_usd
from {{ ref('slv_sessions') }} as s
left join orders as o using (session_key)
where s.transactions <> coalesce(o.orders, 0)
   or (s.transactions <= 1 and s.revenue_usd <> coalesce(o.revenue_usd, 0))
