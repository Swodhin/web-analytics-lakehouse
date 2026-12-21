{#
  slv_hit_products: one row per product per hit - guide section 5.1.

  Each hit holds a list of products. This model unnests sessions -> hits ->
  products, one level at a time, and keys each product by its place in the
  hit's list (product_index, 1 = first). productListPosition from the source
  is kept too, but it is often empty, so it cannot be part of the key.

  Reruns are safe the same way as slv_sessions: whole dates are replaced
  (delete+insert on session_date), and only dates with a newer bronze load
  are rebuilt (macro bronze_sessions).

  Trap (guide 5.6): a product IMPRESSION (is_impression = true) means the
  product was only shown in a list. It is not a view or a sale, so gold must
  leave these rows out of funnel and revenue measures.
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
        "date"          as session_date,
        _source_table,
        _batch_id,
        _ingested_at,
        unnest(hits)    as hit
    from sessions

),

products as (

    -- Two unnests in one SELECT walk the list in step, so product_index is
    -- the position of each product in the hit's list.
    select
        session_key,
        session_date,
        hit.hitNumber                               as hit_number,
        hit.type                                    as hit_type,
        hit.eCommerceAction.action_type             as action_type,
        _source_table,
        _batch_id,
        _ingested_at,
        unnest(hit.product)                         as product,
        unnest(generate_series(1, len(hit.product))) as product_index
    from hits
    where len(hit.product) > 0

)

select
    md5(concat_ws('|', session_key, cast(hit_number as varchar), cast(product_index as varchar)))
                                                        as hit_product_key,
    md5(concat_ws('|', session_key, cast(hit_number as varchar)))
                                                        as hit_key,           -- -> slv_hits
    session_key,
    session_date,
    hit_number,
    product_index,
    {{ clean_text('hit_type') }}                        as hit_type,
    coalesce(nullif(trim(action_type), ''), '0')        as ecommerce_action_type,

    -- product
    {{ clean_text('product.productSKU') }}              as product_sku,
    {{ clean_text('product.v2ProductName') }}           as product_name,
    {{ clean_text('product.v2ProductCategory') }}       as product_category,
    {{ clean_text('product.productBrand') }}            as product_brand,
    {{ clean_text('product.productVariant') }}          as product_variant,
    {{ clean_text('product.productListName') }}         as product_list_name,
    product.productListPosition                         as product_list_position,

    -- money and amounts. NULL in the source means none, so they become 0.
    {{ micros_to_usd('product.productPrice') }}         as product_price_usd,
    coalesce(product.productQuantity, 0)                as product_quantity,
    {{ micros_to_usd('coalesce(product.productRevenue, 0)') }}
                                                        as product_revenue_usd,

    -- impression = only shown in a list; click = clicked in that list
    coalesce(product.isImpression, false)               as is_impression,
    coalesce(product.isClick, false)                    as is_click,

    -- lineage: which bronze load this row came from
    _source_table                                       as _source_table,
    _batch_id                                           as _bronze_batch_id,
    _ingested_at                                        as _bronze_ingested_at

from products
