{#
  The purchases inside a session's orders must add up to the session's own
  count (totals.transactions). Returns the sessions that disagree.
#}
with orders as (
    select session_key, sum(purchases) as purchases
    from {{ ref('fct_transactions') }}
    group by session_key
)

select s.session_key, s.transactions, coalesce(o.purchases, 0) as order_purchases
from {{ ref('fct_sessions') }} as s
left join orders as o using (session_key)
where s.transactions <> coalesce(o.purchases, 0)
