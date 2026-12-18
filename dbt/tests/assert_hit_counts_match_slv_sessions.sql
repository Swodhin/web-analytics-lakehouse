{#
  Each session's hits in slv_hits must match the hit count the session
  reports (slv_sessions.hits, from totals.hits). Returns the sessions that
  disagree.
#}
select
    s.session_key,
    s.hits      as session_hits,
    count(h.hit_key) as silver_hits
from {{ ref('slv_sessions') }} as s
left join {{ ref('slv_hits') }} as h using (session_key)
group by s.session_key, s.hits
having count(h.hit_key) <> s.hits
