#!/usr/bin/env python3
"""hearthctl — operator CLI for Hearth's Supabase project (standard library only).

Used by the feedback worker (see FEEDBACK_LOOP.md) and for applying migrations.
It talks to the Supabase Management API, so it needs a personal access token and
the project ref:

    export SUPABASE_ACCESS_TOKEN=sbp_...      # or put both lines in
    export PROJECT_REF=abcd1234               # ~/.config/hearth/env  (KEY=VALUE)

Commands:
    hearthctl.py sql <file.sql>                         run a SQL file (e.g. a migration)
    hearthctl.py feedback list [--all]                  open feedback as JSON (oldest first)
    hearthctl.py feedback show <id>                     one item as JSON
    hearthctl.py feedback status <id> <status> [--note TEXT | --note-file PATH]
                                                        set status (+ reply shown in the app)

Statuses: new, in_progress, needs_info, shipped, declined.

Live mode: the live worker (hearth-live.py) runs Claude with HEARTH_SQL_GUARD=1. With
that set, `sql` refuses deletes, drops, truncates, grants, policy and role changes, new
tables and views, SECURITY DEFINER functions, writes to auth/membership/bank-connection
tables and server-side file or program access — those need the household owner, not an
unattended run.
"""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

API = os.environ.get("HEARTH_API_BASE", "https://api.supabase.com")   # override only for tests
STATUSES = ("new", "in_progress", "needs_info", "shipped", "declined")
OPEN_STATUSES = ("new", "in_progress")


def load_credentials():
    env_file = Path(os.environ.get("HEARTH_ENV_FILE") or Path.home() / ".config" / "hearth" / "env")
    file_vals = {}
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, val = line.split("=", 1)
                file_vals[key.strip().removeprefix("export ").strip()] = val.strip().strip("'\"")
    token = os.environ.get("SUPABASE_ACCESS_TOKEN") or file_vals.get("SUPABASE_ACCESS_TOKEN")
    ref = os.environ.get("PROJECT_REF") or file_vals.get("PROJECT_REF")
    if not token or not ref:
        sys.exit("hearthctl: set SUPABASE_ACCESS_TOKEN and PROJECT_REF (env or ~/.config/hearth/env)")
    return token, ref


def run_sql(query):
    token, ref = load_credentials()
    req = urllib.request.Request(
        f"{API}/v1/projects/{ref}/database/query",
        data=json.dumps({"query": query}).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "hearthctl/1.0",  # Cloudflare rejects urllib's default agent
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = resp.read().decode() or "[]"
    except urllib.error.HTTPError as e:
        sys.exit(f"hearthctl: SQL failed — HTTP {e.code}: {e.read().decode()[:500]}")
    except urllib.error.URLError as e:
        sys.exit(f"hearthctl: cannot reach Supabase — {e.reason}")
    return json.loads(body)


def lit(value):
    """Quote a Python string as a SQL literal (standard_conforming_strings is on)."""
    if value is None:
        return "null"
    text = str(value)
    if "\x00" in text:
        sys.exit("hearthctl: text may not contain NUL bytes")
    return "'" + text.replace("'", "''") + "'"


def checked_uuid(value):
    try:
        return str(uuid.UUID(value))
    except ValueError:
        sys.exit(f"hearthctl: not a valid id: {value!r}")


FEEDBACK_COLUMNS = """
    f.id, f.created_at, f.updated_at, f.kind, f.status, f.author_name,
    f.message, f.context, f.resolution_note, f.household_id, h.name as household
"""


# What an unattended (live-mode) run may not do. Matched case-insensitively after
# comments and single-quoted literals are removed, so a reply text that says "drop" is
# fine, but a DELETE hidden inside a function body is not.
GUARDED = [
    (r"\bdrop\b", "DROP"),
    (r"\btruncate\b", "TRUNCATE"),
    (r"\bdelete\b", "DELETE"),
    (r"\b(grant|revoke)\b", "GRANT/REVOKE"),
    (r"\b(create|alter)\s+(role|user|policy)\b", "role or policy changes"),
    (r"\balter\s+default\s+privileges\b", "default privileges"),
    (r"\b(disable|no\s+force)\s+row\s+level\s+security\b", "turning off Row Level Security"),
    (r"\bdisable\s+trigger\b", "disabling triggers"),
    (r"\bsecurity\s+definer\b", "SECURITY DEFINER functions"),
    (r"\bcreate\s+(unlogged\s+)?table\b", "new tables (they need access rules)"),
    (r"\bcreate\s+(or\s+replace\s+)?(materialized\s+)?view\b", "views (they can bypass Row Level Security)"),
    (r"\bset\s+(local\s+)?(role|session\s+authorization)\b", "switching roles"),
    (r"\b(insert\s+into|update|alter\s+table)\s+(only\s+)?(\"?auth\"?\s*\.|\"?storage\"?\s*\.)", "auth/storage tables"),
    (r"\b(insert\s+into|update|alter\s+table)\s+(only\s+)?(public\s*\.\s*)?\"?(households|household_members|bank_connections)\b",
     "households, memberships or bank connections"),
    (r"\b(copy\b[^;]*\bprogram\b|pg_read_file|pg_read_binary_file|pg_ls_dir|lo_import|lo_export|dblink|pg_execute_server_program)",
     "server-side file or program access"),
]


def guard_sql(text):
    """Return the reason the SQL is refused in live mode, or None."""
    t = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    t = re.sub(r"--[^\n]*", " ", t)
    t = re.sub(r"[eE]?'(?:[^']|'')*'", "''", t)
    for pattern, what in GUARDED:
        if re.search(pattern, t, flags=re.I):
            return what
    return None


def cmd_sql(args):
    text = Path(args.file).read_text()
    if os.environ.get("HEARTH_SQL_GUARD") == "1":
        why = guard_sql(text)
        if why:
            print(f"hearthctl: refused in live mode ({why}). Changes like this need the household owner: "
                  "set the item to needs_info with a one-line plan instead.", file=sys.stderr)
            sys.exit(3)
    print(json.dumps(run_sql(text), indent=2, default=str))


def cmd_feedback_list(args):
    where = "" if args.all else f"where f.status in ({', '.join(lit(s) for s in OPEN_STATUSES)})"
    rows = run_sql(f"""
        select {FEEDBACK_COLUMNS}
        from feedback f join households h on h.id = f.household_id
        {where}
        order by f.created_at asc
        limit 100
    """)
    print(json.dumps(rows, indent=2, default=str))


def cmd_feedback_show(args):
    rows = run_sql(f"""
        select {FEEDBACK_COLUMNS}
        from feedback f join households h on h.id = f.household_id
        where f.id = {lit(checked_uuid(args.id))}
    """)
    if not rows:
        sys.exit("hearthctl: no such feedback item")
    print(json.dumps(rows[0], indent=2, default=str))


def cmd_feedback_status(args):
    if args.status not in STATUSES:
        sys.exit(f"hearthctl: status must be one of {', '.join(STATUSES)}")
    note = Path(args.note_file).read_text().strip() if args.note_file else args.note
    if note is not None and len(note) > 4000:
        sys.exit("hearthctl: note is longer than 4000 characters")
    note_sql = f", resolution_note = {lit(note)}" if note is not None else ""
    rows = run_sql(f"""
        update feedback set status = {lit(args.status)}{note_sql}
        where id = {lit(checked_uuid(args.id))}
        returning id, status, resolution_note, updated_at
    """)
    if not rows:
        sys.exit("hearthctl: no such feedback item")
    print(json.dumps(rows[0], indent=2, default=str))


def main():
    parser = argparse.ArgumentParser(prog="hearthctl", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_sql = sub.add_parser("sql", help="run a SQL file")
    p_sql.add_argument("file")
    p_sql.set_defaults(func=cmd_sql)

    p_fb = sub.add_parser("feedback", help="read and answer in-app feedback")
    fb = p_fb.add_subparsers(dest="fbcmd", required=True)

    p_list = fb.add_parser("list", help="open items (new + in_progress), oldest first")
    p_list.add_argument("--all", action="store_true", help="include every status")
    p_list.set_defaults(func=cmd_feedback_list)

    p_show = fb.add_parser("show", help="one item")
    p_show.add_argument("id")
    p_show.set_defaults(func=cmd_feedback_show)

    p_status = fb.add_parser("status", help="set status and optional reply")
    p_status.add_argument("id")
    p_status.add_argument("status")
    note = p_status.add_mutually_exclusive_group()
    note.add_argument("--note", help="reply shown to the family in the app")
    note.add_argument("--note-file", help="read the reply from a file")
    p_status.set_defaults(func=cmd_feedback_status)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
