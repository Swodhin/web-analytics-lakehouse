{#
  dim_date: one row per calendar day, from the first to the last date in gold.
  Its key is the date itself.
#}
with days as (

    select unnest(generate_series(min(session_date), max(session_date), interval 1 day))::date
        as date_day
    from {{ ref('slv_sessions') }}
    where {{ in_gold_range() }}

)

select
    date_day,
    day(date_day)::integer              as day_of_month,
    isodow(date_day)::integer           as day_of_week,       -- 1 = Monday, 7 = Sunday
    dayname(date_day)                   as day_name,
    isoyear(date_day)::integer          as iso_year,          -- the year the ISO week belongs to
    week(date_day)::integer             as iso_week,
    month(date_day)::integer            as month_number,
    monthname(date_day)                 as month_name,
    strftime(date_day, '%Y-%m')         as year_month,
    quarter(date_day)::integer          as quarter,
    year(date_day)::integer             as year,
    isodow(date_day) in (6, 7)          as is_weekend
from days
