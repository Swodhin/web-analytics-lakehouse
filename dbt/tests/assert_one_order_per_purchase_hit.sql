{#
  A transaction ID belongs to exactly one hit, and every hit with a
  transaction ID is a purchase (ecommerce action 6). Returns the offenders.
#}
select transaction_id, count(*) as hits, min(ecommerce_action_type) as action_type
from {{ ref('slv_hits') }}
where transaction_id is not null
group by transaction_id
having count(*) > 1 or min(ecommerce_action_type) <> '6' or max(ecommerce_action_type) <> '6'
