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

  Product category: the source has one clean category on purchase rows
  ("Drinkware"), but the menu path of the page on the others
  ("Home/Drinkware/Mugs and Cups/"). We take the first of these that exists:
    1. the category on the product's own purchase rows. The latest one, because
       the shop moved some products to another category in March 2017
    2. the purchase category of another code in the same product group
    3. the main part of the menu path seen most often for the group
    4. Unknown
  "Shop by Brand" is a menu, not a category, so it is skipped. "Wearables" is
  another name for Apparel in the menu.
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
        p.ecommerce_action_type,
        row(h.hit_at, p.hit_key, p.product_index) as seen_order
    from {{ ref('slv_hit_products') }} as p
    inner join {{ ref('slv_hits') }} as h using (hit_key)
    where {{ in_gold_range('p.session_date') }}

    union all

    select 'Unknown', 'Unknown', 'Unknown', 'Unknown', 'Unknown', '0',
           row(timestamptz '1900-01-01 00:00:00+00', '', 0)

),

latest as (

    select
        product_sku,
        arg_max(product_category, seen_order) filter (
            ecommerce_action_type = '6' and product_category <> 'Unknown'
        )                                               as purchase_category,
        {%- for column in ['product_name', 'product_brand', 'product_variant'] %}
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

),

grouped as (

    -- Codes that were never bought have no size or colour to take out. The
    -- shortest version per name gives every code with that name the same group.
    select
        *,
        arg_min(short_name, length(short_name)) over (partition by tidy_name)
                                                        as product_group
    from without_variant

),

menu_categories as (

    select
        g.product_group,
        split_part(regexp_replace(p.product_category, '^Home/', ''), '/', 1)
                                                        as menu_category,
        count(*)                                        as times_seen
    from products as p
    inner join grouped as g using (product_sku)
    where p.product_category like '%/%'
    group by 1, 2

),

group_menu_category as (

    select
        product_group,
        arg_max(menu_category, row(times_seen, menu_category)) as menu_category
    from menu_categories
    where menu_category <> 'Shop by Brand'
    group by product_group

)

select
    {{ dim_key(['product_sku']) }}                      as product_key,
    product_sku,
    product_name,
    product_group,
    coalesce(
        purchase_category,
        max(purchase_category) over (partition by product_group),
        if(menu_category = 'Wearables', 'Apparel', menu_category),
        'Unknown'
    )                                                   as product_category,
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
from grouped
left join group_menu_category using (product_group)
