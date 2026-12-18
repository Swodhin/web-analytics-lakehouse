{#
  Map missing values to one "Unknown" member (guide section 5.6).
  The source marks "missing" in several ways: NULL, an empty string,
  "(not set)", "not available in demo dataset", and template text that was
  never filled in, such as "${productitem.product.origCatName}" in product
  categories. GA's own labels such as "(none)", "(direct)" and
  "(not provided)" carry meaning, so they stay.
#}
{% macro clean_text(column) -%}
    case
        when {{ column }} is null
          or trim({{ column }}) in ('', '(not set)', 'not available in demo dataset')
          or starts_with({{ column }}, '$' || chr(123))   -- '${', unfilled template text
        then 'Unknown'
        else {{ column }}
    end
{%- endmacro %}

{# Money arrives in micros (x 1,000,000). Convert it once, here in silver. #}
{% macro micros_to_usd(column) -%}
    cast({{ column }} / 1000000.0 as decimal(18, 2))
{%- endmacro %}
