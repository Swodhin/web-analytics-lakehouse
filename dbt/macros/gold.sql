{#
  Helpers shared by the gold models.
#}

{#
  Make a dimension key: an md5 of the columns that identify one row. The
  dimension and the facts both call this with the same columns in the same
  order, so the same thing always gets the same key.
#}
{% macro dim_key(columns) -%}
    md5(concat_ws('|', {{ columns | join(', ') }}))
{%- endmacro %}

{#
  True for the dates gold may use. Silver can hold more days than we want in
  gold, so the last day is a setting: gold_end_date in dbt_project.yml.
  When it is empty (null), gold uses every date in silver.
#}
{% macro in_gold_range(column='session_date') -%}
    {%- if var('gold_end_date', none) -%}
        {{ column }} <= date '{{ var("gold_end_date") }}'
    {%- else -%}
        true
    {%- endif -%}
{%- endmacro %}

{#
  True for the dates a fact must build in this run.

  On a full build: every date in the gold range. On an incremental run: every
  date whose load in silver is not the load this fact was built from. So a new
  day is added, a reloaded day is rebuilt, and other days are left alone.
  Dates are compared one by one, not with the newest load overall. That is why
  moving gold_end_date later also picks up days that were loaded long ago.
#}
{% macro gold_dates_to_build(silver_relation) -%}
    {{ in_gold_range() }}
    {% if is_incremental() -%}
    and session_date in (
        select s.session_date
        from (
            select session_date, max(_bronze_ingested_at) as loaded_at
            from {{ silver_relation }}
            group by session_date
        ) as s
        left join (
            select session_date, max(_bronze_ingested_at) as loaded_at
            from {{ this }}
            group by session_date
        ) as g using (session_date)
        where g.loaded_at is distinct from s.loaded_at
    )
    {%- endif %}
{%- endmacro %}
