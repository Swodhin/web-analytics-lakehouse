{#
  fct_hits: one row per hit (page view or event).

  The visitor, channel, device and geography keys are copied from the hit's
  session. A session has one row in fct_sessions, so the join adds no rows.
  Session totals such as revenue are left out on purpose: they would repeat on
  every hit.
#}
{{
    config(
        materialized='incremental',
        unique_key='session_date',
        incremental_strategy='delete+insert',
        on_schema_change='fail',
    )
}}

with hits as (

    select *
    from {{ ref('slv_hits') }}
    where {{ gold_dates_to_build(ref('slv_hits')) }}

)

select
    h.hit_key,
    h.session_key,
    h.hit_number,

    -- keys to the dimensions
    h.session_date,                                     -- -> dim_date
    s.visitor_key,
    s.channel_key,
    s.device_key,
    s.geography_key,
    {{ dim_key(['h.hostname', 'h.page_path']) }}        as page_key,
    {{ dim_key(['h.ecommerce_action_type']) }}          as ecommerce_action_key,

    h.hit_type,
    h.hit_at,                                           -- UTC
    h.hit_time_ms,
    h.is_interaction,
    h.is_entrance,
    h.is_exit,

    -- lineage: which bronze load this row came from
    h._bronze_batch_id,
    h._bronze_ingested_at

from hits as h
left join {{ ref('fct_sessions') }} as s using (session_key)
