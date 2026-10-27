"""hearthctl's live-mode SQL guard: what an unattended run may and may not execute."""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("hearthctl", os.path.join(HERE, "..", "..", "scripts", "hearthctl.py"))
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)

REFUSED = [
    "delete from transactions where id = '1'", "Delete From feedback", "DROP TABLE feedback",
    "alter table transactions drop column note", "truncate categories", "grant all on feedback to anon",
    "revoke select on feedback from authenticated", "create policy p on feedback for all using (true)",
    "alter policy feedback_select on feedback using (true)", "alter table feedback disable row level security",
    "alter table feedback no force row level security", "alter table transactions disable trigger all",
    "create function f() returns int language sql security definer as $$ select 1 $$",
    "do $$ begin delete from transactions; end $$", "update auth.users set email = 'x'",
    "update \"auth\".users set email = 'x'", "insert into household_members values (1)",
    "update public.households set name = 'x'", "update bank_connections set status = 'revoked'",
    "copy transactions to program 'curl x'", "select pg_read_file('/etc/passwd')", "set role service_role",
    "set local role postgres", "alter role authenticated superuser", "create table budgets (id uuid primary key)",
    "create unlogged table x (a int)", "create or replace view v as select * from transactions",
    "create materialized view mv as select 1",
]
ALLOWED = [
    "update transactions set category_id = 'x' where id = 'y'",
    "insert into category_rules (household_id, pattern, category_id) values ('a', 'drop shop', 'c')",
    "select * from transactions -- delete later\n where amount > 1",
    "/* truncate? no */ select 1",
    "insert into category_overrides (household_id, prefix, direction, category_id) values ('a','canteen','debit','c')",
    "insert into transfer_names (household_id, name, is_exception) values ('a', 'Kraken', true)",
    "alter table transactions add column if not exists note text",
    "create index if not exists idx_x on transactions (merchant)",
    "update feedback set resolution_note = 'We will not delete anything' where id = 'x'",
    "update feedback set resolution_note = E'it''s fine \\\\ to drop by' where id = 'x'",
    "select u.email from auth.users u join household_members m on m.user_id = u.id",
    "create temp table t as select 1",
    "create or replace function month_total(h uuid) returns numeric language sql stable as $$ select 1 $$",
]

fails = []
for q in REFUSED:
    if not h.guard_sql(q):
        fails.append("not refused: " + q)
for q in ALLOWED:
    why = h.guard_sql(q)
    if why:
        fails.append(f"wrongly refused ({why}): {q}")
for f in fails:
    print("FAIL", f)
print(f"sql guard: {len(REFUSED)} refused, {len(ALLOWED)} allowed, {len(fails)} failure(s)")
sys.exit(1 if fails else 0)
