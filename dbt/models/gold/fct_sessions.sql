{#
  fct_sessions: one row per visit per date. Total revenue always comes from
  here, never from hits, products or orders.

  The reached_ flags say which funnel steps the visit reached, even if it
  skipped an earlier one. "Purchase" means at least one transaction, the same
  rule the conversion rate uses.

  Loads by date: only dates that changed in silver are deleted and written
  again, so a rerun changes nothing.
#}
{{
    config(
        materialized='incremental',
        unique_key='session_date',
        incremental_strategy='delete+insert',
        on_schema_change='fail',
    )
}}

with sessions as (

    select *
    from {{ ref('slv_sessions') }}
    where {{ gold_dates_to_build(ref('slv_sessions')) }}

),

-- One row per session BEFORE joining, so the join cannot multiply sessions.
session_hits as (

    select
        session_key,
        bool_or(ecommerce_action_type = '2')            as reached_product_view,
        bool_or(ecommerce_action_type = '3')            as reached_cart,
        bool_or(ecommerce_action_type = '5')            as reached_checkout,
        arg_min(hostname, hit_number) filter (is_entrance)  as landing_hostname,
        arg_min(page_path, hit_number) filter (is_entrance) as landing_page_path
    from {{ ref('slv_hits') }}
    where session_date in (select session_date from sessions)
    group by session_key

)

select
    s.session_key,

    -- keys to the dimensions
    s.session_date,                                     -- -> dim_date
    {{ dim_key(['s.full_visitor_id']) }}                as visitor_key,
    {{ dim_key(['s.channel_grouping', 's.traffic_source', 's.traffic_medium', 's.campaign', 's.keyword', 's.ad_content']) }}
                                                        as channel_key,
    {{ dim_key(['s.device_category', 's.browser', 's.operating_system']) }}
                                                        as device_key,
    {{ dim_key(['s.country', 's.region', 's.metro', 's.city']) }}
                                                        as geography_key,
    {{ dim_key(["coalesce(h.landing_hostname, 'Unknown')", "coalesce(h.landing_page_path, 'Unknown')"]) }}
                                                        as landing_page_key,    -- -> dim_page

    s.visit_number,
    s.visit_start_at,                                   -- UTC

    -- flags
    s.is_counted_session,
    s.is_bounce,
    s.is_new_visit,
    coalesce(h.reached_product_view, false)             as reached_product_view,
    coalesce(h.reached_cart, false)                     as reached_cart,
    coalesce(h.reached_checkout, false)                 as reached_checkout,
    s.transactions > 0                                  as reached_purchase,

    -- numbers
    s.hits,
    s.pageviews,
    s.time_on_site_seconds,
    s.transactions,
    s.revenue_usd,

    -- lineage: which bronze load this row came from
    s._bronze_batch_id,
    s._bronze_ingested_at

from sessions as s
left join session_hits as h using (session_key)
