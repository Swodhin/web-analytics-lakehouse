{#
  The shared first step of every silver model: read bronze sessions, keep only
  the dates that need rebuilding, add session_key and drop duplicate sessions.

  Which dates are rebuilt
  -----------------------
  On a full build: every date. On an incremental run: every date that has a
  bronze load newer than the newest load already in this model. So a new day
  is added, a reloaded day is rebuilt, and a run with nothing new changes
  nothing. Each silver model replaces whole dates (delete+insert), which is
  what makes reruns and backfills safe.

  Use it as the body of a CTE:
      with sessions as ( {{ bronze_sessions() }} ) select ... from sessions
#}
{% macro bronze_sessions() -%}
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

    )

    -- Bronze replaces a date on each load, so duplicates should not exist.
    -- If the same session ever arrives twice, keep the newest load.
    select *
    from keyed
    qualify row_number() over (
        partition by session_key
        order by _ingested_at desc, _batch_id desc
    ) = 1
{%- endmacro %}
