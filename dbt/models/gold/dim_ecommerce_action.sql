{#
  dim_ecommerce_action: one row per ecommerce action code. Google Analytics
  has a fixed list of nine codes, so the list is written here.
#}
select
    {{ dim_key(['action_type']) }}                      as ecommerce_action_key,
    action_type,
    action_name
from (
    values
        ('0', 'No ecommerce action'),
        ('1', 'Product list click'),
        ('2', 'Product detail view'),
        ('3', 'Add to cart'),
        ('4', 'Remove from cart'),
        ('5', 'Checkout'),
        ('6', 'Purchase'),
        ('7', 'Refund'),
        ('8', 'Checkout option')
) as actions (action_type, action_name)
