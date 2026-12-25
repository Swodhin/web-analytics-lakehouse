{#
  dim_visitor: one row per visitor ID.

  "First" means first in the dates we loaded. Earlier visits are not in the
  data, so first_seen_date is not the visitor's real first visit.
  A visitor ID is never missing (tested in silver), so there is no Unknown row.
#}
select
    {{ dim_key(['full_visitor_id']) }}                  as visitor_key,
    full_visitor_id,                                    -- keep as text
    min(session_date)                                   as first_seen_date,
    max(session_date)                                   as last_seen_date,
    arg_min(channel_grouping, row(visit_start_at, session_date))
                                                        as first_channel_grouping,
    count(*) filter (is_counted_session)                as sessions,
    bool_or(transactions > 0)                           as is_purchaser
from {{ ref('slv_sessions') }}
where {{ in_gold_range() }}
group by full_visitor_id
