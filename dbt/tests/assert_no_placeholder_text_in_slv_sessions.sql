{# Placeholders must become 'Unknown' in silver (guide section 5.6). #}
select session_key
from {{ ref('slv_sessions') }}
where 'not available in demo dataset' in (country, region, metro, city, browser, operating_system)
   or '(not set)' in (channel_grouping, traffic_source, campaign, country, region, metro, city)
