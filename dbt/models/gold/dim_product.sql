{#
  dim_product: one row per product code (SKU).

  A product is shown under several categories, and its name can change. We keep
  the latest name, category and brand that is not Unknown.

  Size and colour: the source has one text for both, product_variant, such as
  " LG" or " BLUE". It fills it only on checkout and purchase rows, so a code
  that was never in a checkout has size and colour Unknown. A text that is not
  in the list of colours below is a size. The test on product_size has the list
  of sizes we know, so a new colour cannot slip in as a size.

  Product group: a T-shirt is viewed under one code and sold under a different code
  for each size. They have the same name, so the name is the group. We tidy it
  first: "&quot;" becomes a real quote mark, double spaces become one, and the
  product's own size or colour is taken out ("Yoga Mat Blue" -> "Yoga Mat").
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

    select
        *,
        upper(trim(product_variant))                    as variant,     -- the source has a space in front
        trim(regexp_replace(
            replace(replace(product_name, '&quot;', '"'), '&amp;', '&'),
            '\s+', ' ', 'g'
        ))                                              as tidy_name
    from latest

),

without_variant as (

    -- Take the size or colour out of the name, only as a whole word.
    -- Names without it stay the same.
    select
        *,
        regexp_replace(tidy_name, '\s' || regexp_escape(variant) || '(\s|$)', '\1', 'i')
                                                        as short_name
    from variants

)

select
    {{ dim_key(['product_sku']) }}                      as product_key,
    product_sku,
    product_name,
    -- Codes that were never bought have no size or colour to take out. The
    -- shortest version per name gives every code with that name the same group.
    arg_min(short_name, length(short_name)) over (partition by tidy_name)
                                                        as product_group,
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
from without_variant
