{#
  dim_page: one row per hostname and page path.

  The same page can have several titles over time. We keep the latest one that
  is not Unknown.
#}
with pages as (

    select hostname, page_path, page_path_level1, page_title, hit_at, hit_key
    from {{ ref('slv_hits') }}
    where {{ in_gold_range() }}

    union all

    -- The row for a visit with no landing page.
    select 'Unknown', 'Unknown', 'Unknown', 'Unknown', timestamptz '1900-01-01 00:00:00+00', ''

)

select
    {{ dim_key(['hostname', 'page_path']) }}            as page_key,
    hostname,
    page_path,
    max(page_path_level1)                               as page_path_level1,
    coalesce(
        arg_max(page_title, row(hit_at, hit_key)) filter (page_title <> 'Unknown'),
        'Unknown'
    )                                                   as page_title
from pages
group by hostname, page_path
