{#
  dim_product: one row per product code (SKU).

  A product is shown under several categories, and its name can change. We keep
  the latest name, category and brand that is not Unknown.

  Size and colour: the source has one text for both, product_variant, such as
  " LG" or " BLUE". It fills it only on checkout and purchase rows, so a code
  that was never in a checkout has size and colour Unknown. A text that is not
  in the list of colours below is a size. The test on product_size has the list
  of sizes we know, so a new colour cannot slip in as a size.
#}
{% set colors = [
    'BLACK', 'BLUE', 'BROWN', 'CHARCOAL', 'GREEN', 'LIGHT GREEN',
    'PINK', 'PURPLE', 'RED', 'SILVER', 'YELLOW',
] %}

with products as (

    select
        p.product_sku,
        p.product_name,
        p.product_category,
        p.product_brand,
        p.product_variant,
        row(h.hit_at, p.hit_key, p.product_index) as seen_order
    from {{ ref('slv_hit_products') }} as p
    inner join {{ ref('slv_hits') }} as h using (hit_key)
    where {{ in_gold_range('p.session_date') }}

    union all

    select 'Unknown', 'Unknown', 'Unknown', 'Unknown', 'Unknown',
           row(timestamptz '1900-01-01 00:00:00+00', '', 0)

),

latest as (

    select
        product_sku,
        {%- for column in ['product_name', 'product_category', 'product_brand', 'product_variant'] %}
        coalesce(
            arg_max({{ column }}, seen_order) filter ({{ column }} <> 'Unknown'),
            'Unknown'
        )                                               as {{ column }}{{ "," if not loop.last }}
        {%- endfor %}
    from products
    group by product_sku

),

variants as (

    select *, upper(trim(product_variant)) as variant   -- the source has a space in front
    from latest

)

select
    {{ dim_key(['product_sku']) }}                      as product_key,
    product_sku,
    product_name,
    product_category,
    product_brand,
    case
        when variant = 'UNKNOWN' then 'Unknown'
        when variant = 'SINGLE OPTION ONLY' then 'No choice'
        when variant in ('{{ colors | join("', '") }}') then 'No choice'
        else variant
    end                                                 as product_size,
    case
        when variant = 'UNKNOWN' then 'Unknown'
        when variant in ('{{ colors | join("', '") }}') then variant
        else 'No choice'
    end                                                 as product_color
from variants
