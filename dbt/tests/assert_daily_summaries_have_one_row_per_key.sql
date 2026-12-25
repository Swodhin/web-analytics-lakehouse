{# Each summary has one row per date and group. Returns the repeated ones. #}
select 'agg_daily_channel' as summary, session_date, channel_grouping || ' / ' || device_category as what
from {{ ref('agg_daily_channel') }}
group by all having count(*) > 1

union all

select 'agg_funnel_daily', session_date, channel_grouping || ' / ' || device_category
from {{ ref('agg_funnel_daily') }}
group by all having count(*) > 1

union all

select 'agg_product_daily', session_date, product_key
from {{ ref('agg_product_daily') }}
group by all having count(*) > 1
