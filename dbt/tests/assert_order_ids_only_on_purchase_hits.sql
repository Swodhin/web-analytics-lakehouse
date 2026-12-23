{#
  Every hit with an order ID is a purchase (ecommerce action 6). The same ID
  can be on several hits: usually the confirmation page is recorded twice, and
  only one of those hits has the revenue. Returns the hits that are not
  purchases.
#}
select hit_key, transaction_id, ecommerce_action_type
from {{ ref('slv_hits') }}
where transaction_id is not null
  and ecommerce_action_type <> '6'
