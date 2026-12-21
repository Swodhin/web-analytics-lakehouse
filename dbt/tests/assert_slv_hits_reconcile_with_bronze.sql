{#
  Reconciliation: for every date, silver must hold exactly the hits and the
  products that bronze holds (guide: "unnest one level at a time and check
  row counts after each"). Returns one row per date that disagrees, so an
  empty result means the test passes.
#}
with bronze as (
    select
        "date"                                                          as session_date,
        sum(coalesce(len(hits), 0))                                     as hits,
        sum(coalesce(list_sum(list_transform(hits, h -> coalesce(len(h.product), 0))), 0))
                                                                        as products
    from {{ source('bronze', 'ga_sessions') }}
    group by 1
),

silver_hits as (
    select session_date, count(*) as hits
    from {{ ref('slv_hits') }}
    group by 1
),

silver_products as (
    select session_date, count(*) as products
    from {{ ref('slv_hit_products') }}
    group by 1
),

silver as (
    select
        coalesce(h.session_date, p.session_date) as session_date,
        coalesce(h.hits, 0)                      as hits,
        coalesce(p.products, 0)                  as products
    from silver_hits as h
    full outer join silver_products as p using (session_date)
)

select
    coalesce(b.session_date, s.session_date) as session_date,
    b.hits      as bronze_hits,
    s.hits      as silver_hits,
    b.products  as bronze_products,
    s.products  as silver_products
from bronze as b
full outer join silver as s using (session_date)
where coalesce(b.hits, 0) <> coalesce(s.hits, 0)
   or coalesce(b.products, 0) <> coalesce(s.products, 0)
