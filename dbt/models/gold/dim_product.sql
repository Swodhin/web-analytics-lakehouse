{#
  dim_product: one row per product code (SKU).

  A product is shown under several categories, and its name can change. We keep
  the latest name, category and brand that is not Unknown.
#}
with products as (

    select
        p.product_sku,
        p.product_name,
        p.product_category,
        p.product_brand,
        row(h.hit_at, p.hit_key, p.product_index) as seen_order
    from {{ ref('slv_hit_products') }} as p
    inner join {{ ref('slv_hits') }} as h using (hit_key)
    where {{ in_gold_range('p.session_date') }}

    union all

    select 'Unknown', 'Unknown', 'Unknown', 'Unknown',
           row(timestamptz '1900-01-01 00:00:00+00', '', 0)

)

select
    {{ dim_key(['product_sku']) }}                      as product_key,
    product_sku,
    {%- for column in ['product_name', 'product_category', 'product_brand'] %}
    coalesce(
        arg_max({{ column }}, seen_order) filter ({{ column }} <> 'Unknown'),
        'Unknown'
    )                                                   as {{ column }}{{ "," if not loop.last }}
    {%- endfor %}
from products
group by product_sku
