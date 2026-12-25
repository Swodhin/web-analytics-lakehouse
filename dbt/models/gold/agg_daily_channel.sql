{#
  agg_daily_channel: one row per date, channel grouping and device category.
  Counts and sums only. Rates such as bounce rate are worked out from these
  later, because daily rates cannot be added or averaged.
#}
select
    s.session_date,
    c.channel_grouping,
    d.device_category,
    count(*) filter (s.is_counted_session)              as sessions,
    count(*) filter (s.is_counted_session and s.is_bounce)
                                                        as bounced_sessions,
    count(*) filter (s.is_counted_session and s.transactions > 0)
                                                        as sessions_with_transaction,
    cast(sum(s.pageviews) as bigint)                    as pageviews,
    cast(sum(s.transactions) as bigint)                 as transactions,
    cast(sum(s.revenue_usd) as decimal(18, 2))          as revenue_usd
from {{ ref('fct_sessions') }} as s
inner join {{ ref('dim_channel') }} as c using (channel_key)
inner join {{ ref('dim_device') }} as d using (device_key)
group by s.session_date, c.channel_grouping, d.device_category
