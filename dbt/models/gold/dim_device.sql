{#
  dim_device: one row per mix of device category, browser and operating system.
#}
with devices as (

    select device_category, browser, operating_system, is_mobile
    from {{ ref('slv_sessions') }}
    where {{ in_gold_range() }}

    union all

    select 'Unknown', 'Unknown', 'Unknown', false

)

select
    {{ dim_key(['device_category', 'browser', 'operating_system']) }}
                                                        as device_key,
    device_category,
    browser,
    operating_system,
    bool_or(is_mobile)                                  as is_mobile
from devices
group by device_category, browser, operating_system
