{#
  dim_channel: one row per mix of channel grouping, source, medium, campaign,
  keyword and ad content.

  is_paid comes from the channel grouping and not from the medium, because in
  this data most Paid Search visits have the medium "(none)".
#}
with channels as (

    select channel_grouping, traffic_source, traffic_medium, campaign, keyword, ad_content
    from {{ ref('slv_sessions') }}
    where {{ in_gold_range() }}

    union   -- also removes duplicates

    select 'Unknown', 'Unknown', 'Unknown', 'Unknown', 'Unknown', 'Unknown'

)

select
    {{ dim_key(['channel_grouping', 'traffic_source', 'traffic_medium', 'campaign', 'keyword', 'ad_content']) }}
                                                        as channel_key,
    channel_grouping,
    traffic_source,
    traffic_medium,
    campaign,
    keyword,
    ad_content,
    channel_grouping in ('Paid Search', 'Display', 'Other Advertising')
                                                        as is_paid
from channels
