{#
  When a purchase row has a category, the product must have the same one in
  dim_product. Otherwise sales per category would not match the shop's own.
  Returns the products that differ.
#}
select distinct
    p.product_sku,
    p.product_category as category_when_bought,
    d.product_category as category_in_gold
from {{ ref('slv_hit_products') }} as p
inner join {{ ref('dim_product') }} as d using (product_sku)
where {{ in_gold_range('p.session_date') }}
    and p.ecommerce_action_type = '6'
    and p.product_category <> 'Unknown'
    and p.product_category <> d.product_category
