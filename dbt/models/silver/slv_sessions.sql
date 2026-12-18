{#
  slv_sessions: one row per session per date (guide section 5.1).

  How reruns stay safe (idempotent)
  ---------------------------------
  This model is incremental and replaces whole dates ("delete+insert" on
  session_date). Each run rebuilds every date whose bronze rows were loaded
  after the newest load already in silver. So:
    * a new day in bronze        -> that day is added
    * a day reloaded in bronze   -> that day is deleted and rebuilt
    * nothing new in bronze      -> nothing changes
  Running it once or five times gives the same table. `dbt build --full-refresh`
  rebuilds everything from bronze.
#}
{{
    config(
        unique_key='session_date',
        incremental_strategy='delete+insert',
    )
}}

with bronze as (

    select *
    from {{ source('bronze', 'ga_sessions') }}
    {% if is_incremental() %}
    where "date" in (
        select distinct "date"
        from {{ source('bronze', 'ga_sessions') }}
        where _ingested_at > (
            select coalesce(max(_bronze_ingested_at), timestamptz '1900-01-01 00:00:00+00')
            from {{ this }}
        )
    )
    {% endif %}

),

keyed as (

    select
        -- A session that crosses midnight appears under two dates with the same
        -- visitId, so the date is part of the key (guide section 5.6).
        md5(concat_ws('|', fullVisitorId, cast(visitId as varchar), strftime("date", '%Y%m%d')))
            as session_key,
        *
    from bronze

),

deduplicated as (

    -- Bronze replaces a date on each load, so duplicates should not exist.
    -- If the same session ever arrives twice, keep the newest load.
    select *
    from keyed
    qualify row_number() over (
        partition by session_key
        order by _ingested_at desc, _batch_id desc
    ) = 1

)

select
    session_key,
    "date"                                              as session_date,
    fullVisitorId                                       as full_visitor_id,   -- keep as text
    visitId                                             as visit_id,
    visitNumber                                         as visit_number,
    to_timestamp(visitStartTime)                        as visit_start_at,    -- epoch seconds, UTC

    -- totals. Sessions are counted only where visits = 1 (guide section 5.5).
    coalesce(totals.visits, 0) = 1                      as is_counted_session,
    coalesce(totals.bounces, 0) = 1                     as is_bounce,
    coalesce(totals.newVisits, 0) = 1                   as is_new_visit,
    coalesce(totals.hits, 0)                            as hits,
    coalesce(totals.pageviews, 0)                       as pageviews,
    coalesce(totals.timeOnSite, 0)                      as time_on_site_seconds,
    coalesce(totals.transactions, 0)                    as transactions,
    {{ micros_to_usd('coalesce(totals.totalTransactionRevenue, 0)') }}
                                                        as revenue_usd,
    totals.sessionQualityDim                            as session_quality,

    -- traffic source
    {{ clean_text('channelGrouping') }}                 as channel_grouping,
    {{ clean_text('trafficSource.source') }}            as traffic_source,
    {{ clean_text('trafficSource.medium') }}            as traffic_medium,
    {{ clean_text('trafficSource.campaign') }}          as campaign,
    {{ clean_text('trafficSource.keyword') }}           as keyword,
    {{ clean_text('trafficSource.adContent') }}         as ad_content,
    {{ clean_text('trafficSource.referralPath') }}      as referral_path,
    coalesce(trafficSource.isTrueDirect, false)         as is_true_direct,

    -- device
    {{ clean_text('device.deviceCategory') }}           as device_category,
    {{ clean_text('device.browser') }}                  as browser,
    {{ clean_text('device.operatingSystem') }}          as operating_system,
    coalesce(device.isMobile, false)                    as is_mobile,

    -- geography
    {{ clean_text('geoNetwork.continent') }}            as continent,
    {{ clean_text('geoNetwork.subContinent') }}         as sub_continent,
    {{ clean_text('geoNetwork.country') }}              as country,
    {{ clean_text('geoNetwork.region') }}               as region,
    {{ clean_text('geoNetwork.metro') }}                as metro,
    {{ clean_text('geoNetwork.city') }}                 as city,

    -- lineage: which bronze load these rows came from
    _source_table                                       as _source_table,
    _batch_id                                           as _bronze_batch_id,
    _ingested_at                                        as _bronze_ingested_at

from deduplicated
