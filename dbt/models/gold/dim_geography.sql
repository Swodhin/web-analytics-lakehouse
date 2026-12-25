{#
  dim_geography: one row per mix of country, region, metro and city.

  Continent and subcontinent describe the country, so they are not part of the
  key. If a mix ever has two values, max() keeps one, so the key stays unique.
#}
with places as (

    select continent, sub_continent, country, region, metro, city
    from {{ ref('slv_sessions') }}
    where {{ in_gold_range() }}

    union all

    select 'Unknown', 'Unknown', 'Unknown', 'Unknown', 'Unknown', 'Unknown'

)

select
    {{ dim_key(['country', 'region', 'metro', 'city']) }}
                                                        as geography_key,
    coalesce(max(continent) filter (continent <> 'Unknown'), 'Unknown')
                                                        as continent,
    coalesce(max(sub_continent) filter (sub_continent <> 'Unknown'), 'Unknown')
                                                        as sub_continent,
    country,
    region,
    metro,
    city
from places
group by country, region, metro, city
