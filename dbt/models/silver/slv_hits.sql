{#
  slv_hits: one row per hit (page view, event, ...) - guide section 5.1.

  Each bronze session row holds a list of hits. This model unnests that list
  one level, so every hit becomes a row that points back to its session
  (session_key). Products inside each hit are unnested one level further in
  slv_hit_products.

  Reruns are safe the same way as slv_sessions: whole dates are replaced
  (delete+insert on session_date), and only dates with a newer bronze load
  are rebuilt (macro bronze_sessions).

  Trap (guide 5.6): unnesting multiplies rows. Never sum session totals after
  joining sessions to hits.
#}
{{
    config(
        unique_key='session_date',
        incremental_strategy='delete+insert',
    )
}}

with sessions as (

    {{ bronze_sessions() }}

),

hits as (

    select
        session_key,
        "date"                      as session_date,
        to_timestamp(visitStartTime) as visit_start_at,
        _source_table,
        _batch_id,
        _ingested_at,
        unnest(hits)                as hit
    from sessions

)

select
    md5(concat_ws('|', session_key, cast(hit.hitNumber as varchar)))
                                                        as hit_key,
    session_key,
    session_date,
    hit.hitNumber                                       as hit_number,
    {{ clean_text('hit.type') }}                        as hit_type,

    -- when. hit.time is milliseconds since the session started.
    coalesce(hit.time, 0)                               as hit_time_ms,
    visit_start_at + to_milliseconds(coalesce(hit.time, 0))
                                                        as hit_at,            -- UTC
    hit.hour                                            as hit_hour,          -- property time zone
    hit.minute                                          as hit_minute,

    -- flags (NULL in the source means false)
    coalesce(hit.isInteraction, false)                  as is_interaction,
    coalesce(hit.isEntrance, false)                     as is_entrance,
    coalesce(hit.isExit, false)                         as is_exit,

    -- page
    {{ clean_text('hit.page.hostname') }}               as hostname,
    {{ clean_text('hit.page.pagePath') }}               as page_path,
    {{ clean_text('hit.page.pagePathLevel1') }}         as page_path_level1,
    {{ clean_text('hit.page.pageTitle') }}              as page_title,

    -- ecommerce action: a code as text ('0' none, '2' product view, '3' add
    -- to cart, '5' checkout, '6' purchase). Gold's dim_ecommerce_action names them.
    coalesce(nullif(trim(hit.eCommerceAction.action_type), ''), '0')
                                                        as ecommerce_action_type,
    hit.eCommerceAction.step                            as ecommerce_action_step,

    -- transaction: filled only on purchase hits. One ID in a session is
    -- one order. It can be on several hits: a repeated confirmation page (no
    -- revenue), or several purchases in the same order.
    -- An ID is not a label, so a missing one stays NULL (not 'Unknown').
    nullif(trim(hit.transaction.transactionId), '')     as transaction_id,
    {{ micros_to_usd('hit.transaction.transactionRevenue') }}
                                                        as transaction_revenue_usd,
    {{ micros_to_usd('hit.transaction.transactionTax') }}
                                                        as transaction_tax_usd,
    {{ micros_to_usd('hit.transaction.transactionShipping') }}
                                                        as transaction_shipping_usd,
    {{ clean_text('hit.transaction.currencyCode') }}    as currency_code,

    coalesce(len(hit.product), 0)                       as product_count,

    -- lineage: which bronze load this row came from
    _source_table                                       as _source_table,
    _batch_id                                           as _bronze_batch_id,
    _ingested_at                                        as _bronze_ingested_at

from hits
