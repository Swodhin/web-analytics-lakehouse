{#
  fct_transactions: one row per order. An order is one order ID in a session.

  One order can have several purchase hits, so their revenue, tax and shipping
  are added up. A hit with the order ID but no revenue is a repeated
  confirmation page, so it is left out. Two purchases with the same items and
  amount both count: the customer went through checkout again (see ADR-011).

  Orders can add up to a little more than session revenue. Use fct_sessions
  for total revenue, and this table to look at single orders.
#}
{{
    config(
        materialized='incremental',
        unique_key='session_date',
        incremental_strategy='delete+insert',
        on_schema_change='fail',
    )
}}

with purchases as (

    select *
    from {{ ref('slv_hits') }}
    where transaction_id is not null
      and transaction_revenue_usd is not null
      and {{ gold_dates_to_build(ref('slv_hits')) }}

),

orders as (

    select
        session_key,
        session_date,
        transaction_id,
        count(*)                                        as purchases,
        sum(transaction_revenue_usd)                    as order_revenue_usd,
        sum(coalesce(transaction_tax_usd, 0))           as order_tax_usd,
        sum(coalesce(transaction_shipping_usd, 0))      as order_shipping_usd,
        max(_bronze_batch_id)                           as _bronze_batch_id,
        max(_bronze_ingested_at)                        as _bronze_ingested_at
    from purchases
    group by session_key, session_date, transaction_id

)

select
    {{ dim_key(['o.session_key', 'o.transaction_id']) }} as order_key,
    o.session_key,
    o.transaction_id,

    -- keys to the dimensions
    o.session_date,                                     -- -> dim_date
    s.visitor_key,
    s.channel_key,
    s.device_key,
    s.geography_key,

    o.purchases,
    cast(o.order_revenue_usd as decimal(18, 2))         as order_revenue_usd,
    cast(o.order_tax_usd as decimal(18, 2))             as order_tax_usd,
    cast(o.order_shipping_usd as decimal(18, 2))        as order_shipping_usd,

    -- lineage: which bronze load this row came from
    o._bronze_batch_id,
    o._bronze_ingested_at

from orders as o
left join {{ ref('fct_sessions') }} as s using (session_key)
