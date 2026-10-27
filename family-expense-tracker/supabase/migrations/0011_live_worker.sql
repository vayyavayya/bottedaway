-- Live mode for in-app feedback ("Improve Hearth" box).
--
-- The worker on the Mac (scripts/hearth-live.py) picks up new feedback within seconds
-- and runs Claude Code on it. On every poll it writes a heartbeat here, so the app can
-- show whether Claude is online, busy, or paused (e.g. at its usage limit) instead of
-- leaving the sender guessing.
--
-- Rows hold no household data. Any signed-in user may read them; only the worker
-- writes (through the Management API), so there is no insert/update policy.
--
-- Idempotent: safe to run more than once.

create table if not exists service_heartbeats (
  name      text primary key,
  last_seen timestamptz not null default now(),
  detail    jsonb not null default '{}'::jsonb   -- {version, busy, paused_until, reason}
);

alter table service_heartbeats enable row level security;

do $$
begin
  if not exists (select 1 from pg_policies
                 where schemaname = 'public' and tablename = 'service_heartbeats'
                   and policyname = 'service_heartbeats_read') then
    create policy service_heartbeats_read on service_heartbeats
      for select to authenticated using (true);
  end if;
end $$;
