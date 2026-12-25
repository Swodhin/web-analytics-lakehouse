{#
  agg_product_daily: one row per date and product that was viewed, added to a
  cart or bought that day. Products only shown in a list are left out.
#}
select
    p.session_date,
    p.product_key,
    count(*) filter (a.action_type = '2')               as product_views,
    count(*) filter (a.action_type = '3')               as adds_to_cart,
    cast(coalesce(sum(p.product_quantity) filter (a.action_type = '6'), 0) as bigint)
                                                        as units_sold,
    cast(coalesce(sum(p.product_revenue_usd) filter (a.action_type = '6'), 0) as decimal(18, 2))
                                                        as product_revenue_usd
from {{ ref('fct_product_events') }} as p
inner join {{ ref('dim_ecommerce_action') }} as a using (ecommerce_action_key)
where not p.is_impression
  and a.action_type in ('2', '3', '6')
group by p.session_date, p.product_key
