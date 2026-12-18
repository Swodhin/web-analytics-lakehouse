{#
  Trap (guide 5.6): an impression is a product only shown in a list, never a
  sale. No impression row may carry revenue or quantity.
#}
select hit_product_key
from {{ ref('slv_hit_products') }}
where is_impression
  and (product_revenue_usd > 0 or product_quantity > 0)
