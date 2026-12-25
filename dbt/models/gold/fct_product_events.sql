{#
  fct_product_events: one row per product per hit.

  Trap (guide 5.6): is_impression = true means the product was only shown in a
  list. Leave those rows out of views, carts and sales.
  Units sold is the sum of product_quantity on purchase rows, not a row count.
#}
{{
    config(
        materialized='incremental',
        unique_key='session_date',
        incremental_strategy='delete+insert',
        on_schema_change='fail',
    )
}}

with products as (

    select *
    from {{ ref('slv_hit_products') }}
    where {{ gold_dates_to_build(ref('slv_hit_products')) }}

)

select
    p.hit_product_key,
    p.hit_key,
    p.session_key,
    p.hit_number,
    p.product_index,

    -- keys to the dimensions. All but the product come from the hit.
    p.session_date,                                     -- -> dim_date
    h.visitor_key,
    h.channel_key,
    h.device_key,
    h.geography_key,
    h.page_key,
    h.ecommerce_action_key,
    {{ dim_key(['p.product_sku']) }}                    as product_key,

    p.is_impression,
    p.is_click,
    p.product_quantity,
    p.product_price_usd,
    p.product_revenue_usd,

    -- lineage: which bronze load this row came from
    p._bronze_batch_id,
    p._bronze_ingested_at

from products as p
left join {{ ref('fct_hits') }} as h using (hit_key)
