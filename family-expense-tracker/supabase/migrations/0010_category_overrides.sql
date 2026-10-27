-- Category overrides: conditional categorization that category_rules can't express.
--
-- category_rules (0004) are substring patterns that bank-sync applies to every new
-- transaction, debit or credit alike. Some merchants need conditions. Example: card
-- payments at a workplace canteen are food (debits), but the salary paid by the same
-- employer arrives as a credit and must stay income.
--
-- An override matches a transaction when
--   * its merchant OR its description STARTS WITH `prefix` (case-insensitive,
--     leading spaces ignored),
--   * the direction matches (`direction` null = both), and
--   * the amount is at most `max_amount` (null = any amount).
-- A trigger applies it whenever a transaction is inserted (bank feed, scanned receipt,
-- manual entry), so it wins over category_rules and the AI categorizer. Re-categorizing
-- a transaction in the app later is an UPDATE and is never overridden. If several
-- overrides match, the longest prefix wins.
--
-- Idempotent: safe to run more than once.

create table if not exists category_overrides (
  id           uuid primary key default gen_random_uuid(),
  household_id uuid not null references households (id) on delete cascade,
  prefix       text not null check (char_length(btrim(prefix)) between 2 and 80),
  direction    text check (direction in ('debit', 'credit')),
  max_amount   numeric(12, 2) check (max_amount is null or max_amount > 0),
  category_id  uuid not null references categories (id) on delete cascade,
  note         text,
  created_at   timestamptz not null default now(),
  unique nulls not distinct (household_id, prefix, direction)
);

alter table category_overrides enable row level security;

do $$
begin
  if not exists (select 1 from pg_policies
                 where schemaname = 'public' and tablename = 'category_overrides'
                   and policyname = 'category_overrides_all') then
    create policy category_overrides_all on category_overrides
      for all using (is_household_member(household_id))
      with check (is_household_member(household_id));
  end if;
end $$;

create or replace function apply_category_overrides()
returns trigger
language plpgsql
set search_path = public
as $$
declare
  cid uuid;
  m text := lower(ltrim(coalesce(new.merchant, '')));
  d text := lower(ltrim(coalesce(new.description, '')));
begin
  select o.category_id into cid
  from category_overrides o
  where o.household_id = new.household_id
    and (o.direction is null or o.direction = new.direction)
    and (o.max_amount is null or new.amount <= o.max_amount)
    and (left(m, char_length(btrim(o.prefix))) = lower(btrim(o.prefix))
         or left(d, char_length(btrim(o.prefix))) = lower(btrim(o.prefix)))
  order by char_length(btrim(o.prefix)) desc, o.created_at
  limit 1;
  if cid is not null then
    new.category_id := cid;
  end if;
  return new;
end;
$$;

create or replace trigger transactions_category_overrides
  before insert on transactions
  for each row execute function apply_category_overrides();
