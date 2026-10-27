-- Tests for 0010_category_overrides.sql (insert trigger, scoping, RLS) and
-- 0011_live_worker.sql (heartbeat readable, not writable, by app users).
-- Every check raises an exception on failure; the runner stops at the first one.
\set ON_ERROR_STOP on
begin;

-- Two households: H (with a workplace canteen) and X (someone else's).
insert into auth.users (id, email) values
  ('00000000-0000-0000-0000-0000000000a1', 'alex@example.test'),
  ('00000000-0000-0000-0000-0000000000b1', 'other@example.test');
insert into households (id, name, invite_code, created_by) values
  ('00000000-0000-0000-0000-00000000000a', 'Test household', 'AAAA1111', '00000000-0000-0000-0000-0000000000a1'),
  ('00000000-0000-0000-0000-00000000000b', 'Other', 'BBBB2222', '00000000-0000-0000-0000-0000000000b1');
insert into household_members (household_id, user_id, role) values
  ('00000000-0000-0000-0000-00000000000a', '00000000-0000-0000-0000-0000000000a1', 'owner'),
  ('00000000-0000-0000-0000-00000000000b', '00000000-0000-0000-0000-0000000000b1', 'owner');
insert into categories (id, household_id, name, sort_order) values
  ('00000000-0000-0000-0000-0000000000c1', '00000000-0000-0000-0000-00000000000a', 'Dining Out', 20),
  ('00000000-0000-0000-0000-0000000000c2', '00000000-0000-0000-0000-00000000000a', 'Health', 60),
  ('00000000-0000-0000-0000-0000000000c3', '00000000-0000-0000-0000-00000000000a', 'Other', 999),
  ('00000000-0000-0000-0000-0000000000c4', '00000000-0000-0000-0000-00000000000a', 'Rent / Housing', 50),
  ('00000000-0000-0000-0000-0000000000d1', '00000000-0000-0000-0000-00000000000b', 'Dining Out', 20);

-- "Card payments starting with ACME are canteen food; ACME's salary (a credit) and the
-- staff-flat rent (a big debit) are not."
insert into category_overrides (household_id, prefix, direction, max_amount, category_id, note) values
  ('00000000-0000-0000-0000-00000000000a', 'acme', 'debit', 150, '00000000-0000-0000-0000-0000000000c1', 'canteen'),
  ('00000000-0000-0000-0000-00000000000b', 'acme', 'debit', 150, '00000000-0000-0000-0000-0000000000d1', 'canteen');

insert into transactions (id, household_id, txn_date, merchant, description, amount, direction, currency, category_id, source) values
  ('00000000-0000-0000-0000-000000000301', '00000000-0000-0000-0000-00000000000a', '2026-10-28', 'ACME CAMPUS CANTEEN', 'card payment', 7.20, 'debit', 'EUR', '00000000-0000-0000-0000-0000000000c2', 'bank_feed'),
  ('00000000-0000-0000-0000-000000000302', '00000000-0000-0000-0000-00000000000a', '2026-10-28', 'ACME CORP', 'Salary 11/2026', 3210.00, 'credit', 'EUR', '00000000-0000-0000-0000-0000000000c3', 'bank_feed'),
  ('00000000-0000-0000-0000-000000000303', '00000000-0000-0000-0000-00000000000a', '2026-11-01', 'Acme Corp', 'Staff flat rent 12/2026', 300.00, 'debit', 'EUR', '00000000-0000-0000-0000-0000000000c4', 'bank_feed'),
  ('00000000-0000-0000-0000-000000000304', '00000000-0000-0000-0000-00000000000a', '2026-10-28', 'Acme Cafe', null, 150.00, 'debit', 'EUR', null, 'receipt'),
  ('00000000-0000-0000-0000-000000000306', '00000000-0000-0000-0000-00000000000a', '2026-10-28', null, '   acme kiosk card 1234', 2.50, 'debit', 'EUR', null, 'bank_feed'),
  ('00000000-0000-0000-0000-000000000307', '00000000-0000-0000-0000-00000000000a', '2026-10-28', 'Supermarket', 'Supermarket near Acme', 23.10, 'debit', 'EUR', '00000000-0000-0000-0000-0000000000c3', 'bank_feed');
do $$
declare dining uuid := '00000000-0000-0000-0000-0000000000c1';
begin
  if (select category_id from transactions where id = '00000000-0000-0000-0000-000000000301') <> dining then raise exception 'canteen payment not Dining Out'; end if;
  if (select category_id from transactions where id = '00000000-0000-0000-0000-000000000302') = dining then raise exception 'salary credit filed as food'; end if;
  if (select category_id from transactions where id = '00000000-0000-0000-0000-000000000303') <> '00000000-0000-0000-0000-0000000000c4' then raise exception 'rent above the cap changed'; end if;
  if (select category_id from transactions where id = '00000000-0000-0000-0000-000000000304') is distinct from dining then raise exception '150.00 is inside the cap (<=); scanned receipts match too'; end if;
  if (select category_id from transactions where id = '00000000-0000-0000-0000-000000000306') is distinct from dining then raise exception 'description prefix (after leading spaces) should match'; end if;
  if (select category_id from transactions where id = '00000000-0000-0000-0000-000000000307') = dining then raise exception 'prefix must be at the start, not anywhere in the text'; end if;
end $$;

-- A manual re-categorization later (UPDATE) is respected.
update transactions set category_id = '00000000-0000-0000-0000-0000000000c3' where id = '00000000-0000-0000-0000-000000000301';
do $$ begin
  if (select category_id from transactions where id = '00000000-0000-0000-0000-000000000301') <> '00000000-0000-0000-0000-0000000000c3' then raise exception 'update was overridden'; end if;
end $$;

-- Longest prefix wins; the unique key treats a NULL direction as one value.
insert into category_overrides (household_id, prefix, direction, category_id) values
  ('00000000-0000-0000-0000-00000000000a', 'acme pharmacy', 'debit', '00000000-0000-0000-0000-0000000000c2');
insert into transactions (id, household_id, txn_date, merchant, amount, direction, source) values
  ('00000000-0000-0000-0000-000000000305', '00000000-0000-0000-0000-00000000000a', '2026-10-29', 'Acme Pharmacy', 12.00, 'debit', 'manual');
do $$ begin
  if (select category_id from transactions where id = '00000000-0000-0000-0000-000000000305') <> '00000000-0000-0000-0000-0000000000c2' then raise exception 'longest prefix should win'; end if;
end $$;
insert into category_overrides (household_id, prefix, direction, category_id) values
  ('00000000-0000-0000-0000-00000000000a', 'paypal', null, '00000000-0000-0000-0000-0000000000c3');
do $$ begin
  begin
    insert into category_overrides (household_id, prefix, direction, category_id) values
      ('00000000-0000-0000-0000-00000000000a', 'paypal', null, '00000000-0000-0000-0000-0000000000c3');
    raise exception 'duplicate (prefix, null direction) should violate the unique key';
  exception when unique_violation then null;
  end;
end $$;

-- An override never points at another household's category.
do $$ begin
  if exists (select 1 from category_overrides o join categories c on c.id = o.category_id
             where c.household_id <> o.household_id) then
    raise exception 'override points at another household''s category';
  end if;
end $$;

-- RLS: a member sees only their household's overrides, and a member's own insert goes
-- through the trigger (security invoker path).
set local role authenticated;
do $$ begin perform set_config('request.jwt.claim.sub', '00000000-0000-0000-0000-0000000000b1', true); end $$;
do $$ begin
  if (select count(*) from category_overrides) <> 1 then raise exception 'RLS: other household must see only its own override, saw %', (select count(*) from category_overrides); end if;
end $$;
insert into transactions (id, household_id, txn_date, merchant, amount, direction, source) values
  ('00000000-0000-0000-0000-000000000401', '00000000-0000-0000-0000-00000000000b', '2026-10-29', 'Acme Canteen', 3.00, 'debit', 'manual');
do $$ begin
  if (select category_id from transactions where id = '00000000-0000-0000-0000-000000000401') <> '00000000-0000-0000-0000-0000000000d1' then raise exception 'RLS path: trigger did not apply for a member insert'; end if;
end $$;
reset role;

-- Heartbeat table (0011): app users may read it, not write it.
insert into service_heartbeats (name, detail) values ('hearth-live', '{"busy": false}');
set local role authenticated;
do $$ begin perform set_config('request.jwt.claim.sub', '00000000-0000-0000-0000-0000000000a1', true); end $$;
do $$ begin
  if (select count(*) from service_heartbeats) <> 1 then raise exception 'heartbeat not readable'; end if;
  begin
    update service_heartbeats set last_seen = now() - interval '1 day';
    if (select last_seen from service_heartbeats) < now() - interval '1 hour' then raise exception 'heartbeat writable by clients'; end if;
  exception when insufficient_privilege then null;
  end;
end $$;
reset role;

rollback;
\echo ALL DB TESTS PASSED
