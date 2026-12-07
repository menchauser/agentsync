"""The one definition of a session's summary state, shared by the worker and the stats page.

SUMMARY_STATUS is a query (use it as a CTE) over primary sessions with params %(now)s and
%(quiet)s (minutes). `state` is for display; `due` is exactly what the worker will pick up.
"""
from __future__ import annotations

# display order
STATES = ("ok", "stale", "never", "failing", "active", "no_prompts")

SUMMARY_STATUS = """
select s.id, s.agent, s.project, s.native_title, s.first_user_text, s.last_activity_at,
       s.summary_attempts, s.summary_error, s.summary_next_try_at, l.covers_until,
       case
         when not p.has_prompt then 'no_prompts'
         when s.last_activity_at is null
           or s.last_activity_at >= %(now)s - make_interval(mins => %(quiet)s) then 'active'
         when s.summary_error is not null then 'failing'
         when l.covers_until is null then 'never'
         when l.covers_until < s.last_activity_at then 'stale'
         else 'ok'
       end as state,
       coalesce(p.has_prompt
         and s.last_activity_at < %(now)s - make_interval(mins => %(quiet)s)
         and (l.covers_until is null or l.covers_until < s.last_activity_at)
         and (s.summary_next_try_at is null or s.summary_next_try_at <= %(now)s), false) as due
from session s
cross join lateral (
    select exists (select 1 from message m where m.session_id = s.id and m.role = 'user') as has_prompt) p
left join lateral (
    select covers_until from session_summary ss where ss.session_id = s.id
    order by ss.created_at desc, ss.id desc limit 1) l on true
where s.parent_id is null and s.duplicate_of is null and not s.excluded
"""
