{#
  agg_funnel_daily: one row per date, channel grouping and device category,
  with how many sessions reached each step. A session counts for every step it
  reached, even if it skipped an earlier one, so a later step can be larger.
#}
select
    s.session_date,
    c.channel_grouping,
    d.device_category,
    count(*)                                            as sessions,
    count(*) filter (s.reached_product_view)            as sessions_product_view,
    count(*) filter (s.reached_cart)                    as sessions_cart,
    count(*) filter (s.reached_checkout)                as sessions_checkout,
    count(*) filter (s.reached_purchase)                as sessions_purchase
from {{ ref('fct_sessions') }} as s
inner join {{ ref('dim_channel') }} as c using (channel_key)
inner join {{ ref('dim_device') }} as d using (device_key)
where s.is_counted_session
group by s.session_date, c.channel_grouping, d.device_category
