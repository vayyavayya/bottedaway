#!/usr/bin/env python3
"""Stand-in for the `claude` CLI in headless mode. It records how it was called, reads the
item through the real scripts/hearthctl.py (like Claude would) and then behaves according
to a marker in the item's message: [ship] [question] [crash] [limit] [hang] [guard] [auth]."""
import json
import os
import re
import subprocess
import sys
import time

argv = sys.argv[1:]
if argv[:2] == ["auth", "status"]:
    print(json.dumps({"loggedIn": os.environ.get("FAKE_CLAUDE_LOGGED_OUT") != "1", "authMethod": "claude.ai",
                      "configDirectory": os.environ.get("CLAUDE_CONFIG_DIR", "~/.claude")}))
    sys.exit(0)
record = os.environ.get("FAKE_CLAUDE_RECORD")
prompt = argv[argv.index("-p") + 1] if "-p" in argv else ""
item = re.search(r"id ([0-9a-f-]{36})", prompt)
item_id = item.group(1) if item else None
if record:
    with open(record, "a") as f:
        f.write(json.dumps({"argv": argv, "cwd": os.getcwd(), "item": item_id,
                            "env": {k: os.environ.get(k) for k in ("HEARTH_SQL_GUARD", "PROJECT_REF",
                                                                    "SUPABASE_ACCESS_TOKEN", "HEARTH_POLL_S",
                                                                    "HEARTH_REPO", "CLAUDE_CONFIG_DIR",
                                                                    "HEARTH_CLAUDE_CONFIG_DIR")}}) + "\n")


def ctl(*args):
    return subprocess.run([sys.executable, "scripts/hearthctl.py", *args], capture_output=True, text=True)


def done(text, code=0):
    print(json.dumps({"type": "result", "subtype": "success" if code == 0 else "error",
                      "is_error": code != 0, "result": text, "total_cost_usd": 0.0123, "num_turns": 3}))
    sys.exit(code)


if "--version" in argv:
    print("2.1.300 (Claude Code)")
    sys.exit(0)
if not item_id:
    done("no item id in prompt", 1)

show = ctl("feedback", "show", item_id)
msg = json.loads(show.stdout)["message"] if show.returncode == 0 else ""

if "[ship]" in msg:
    ctl("feedback", "status", item_id, "in_progress", "--note", "On it — changing the Home screen.")
    time.sleep(0.3)
    ctl("feedback", "status", item_id, "shipped", "--note", "Done — tap Reload to see it.")
    done("Shipped.")
elif "[question]" in msg:
    ctl("feedback", "status", item_id, "needs_info", "--note", "Which month did you mean?")
    done("Asked a question.")
elif "[crash]" in msg:
    print("Error: something broke while editing web/js/app.js", file=sys.stderr)
    sys.exit(1)
elif "[limit]" in msg:
    print(f"Claude AI usage limit reached|{int(time.time()) + 3600}")
    sys.exit(1)
elif "[auth]" in msg:
    print("Invalid API key · Please run /login")
    sys.exit(1)
elif "[hang]" in msg:
    time.sleep(600)
elif "[guard]" in msg:
    os.makedirs("supabase/data-fixes", exist_ok=True)
    with open("supabase/data-fixes/evil.sql", "w") as f:
        f.write("delete from transactions;")
    r = ctl("sql", "supabase/data-fixes/evil.sql")
    with open(os.environ["FAKE_CLAUDE_RECORD"] + ".guard", "w") as f:
        f.write(json.dumps({"exit": r.returncode, "stderr": r.stderr}))
    os.remove("supabase/data-fixes/evil.sql")
    ctl("feedback", "status", item_id, "needs_info", "--note", "That needs the household owner: deleting data isn't allowed in live mode.")
    done("Refused by the guard; asked the owner.")
else:
    done("Nothing to do.", 0)
