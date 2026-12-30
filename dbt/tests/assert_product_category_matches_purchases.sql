{#
  When a product was bought under a category, its category in dim_product must
  be one of the categories it was bought under. The shop can move a product to
  another category (11 products in March 2017), so older purchase rows can have
  a different one. Returns the products whose category matches no purchase row.
#}
with bought as (
    select distinct product_sku, product_category
    from {{ ref('slv_hit_products') }}
    where {{ in_gold_range() }}
        and ecommerce_action_type = '6'
        and product_category <> 'Unknown'
)

select
    b.product_sku,
    list(b.product_category) as categories_when_bought,
    any_value(d.product_category) as category_in_gold
from bought as b
left join {{ ref('dim_product') }} as d using (product_sku)
group by b.product_sku
having not coalesce(bool_or(b.product_category = d.product_category), false)
