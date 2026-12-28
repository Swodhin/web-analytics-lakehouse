{#
  Codes with the same product name must be in the same product group. If they
  are not, a product's views and sales end up in different groups. Returns the
  names that have more than one group.
#}
select product_name, count(distinct product_group) as product_groups
from {{ ref('dim_product') }}
group by product_name
having count(distinct product_group) > 1
