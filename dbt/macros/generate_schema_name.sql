{#
  dbt's default would name the schema "<target schema>_silver" (e.g. main_silver).
  We want plain layer names in the lake: silver, gold.
#}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {{ (custom_schema_name or target.schema) | trim }}
{%- endmacro %}
