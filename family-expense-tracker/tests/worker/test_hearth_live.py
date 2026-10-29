"""End-to-end test of scripts/hearth-live.py, the live feedback worker.

Real pieces: the worker itself (run as a separate process with the given Python), the real
scripts/hearthctl.py, Hearth's real migrations on a throwaway Postgres, real git (a local bare
remote + the worker checkout). Stand-ins: the Supabase Management API (support.py, runs the SQL
against that Postgres) and the claude CLI (fake_claude.py).

Usage: python3 tests/worker/test_hearth_live.py [python-to-run-the-worker-with]
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
import support  # noqa: E402

skip = support.available()
if skip:
    print(f"SKIP: {skip}")
    sys.exit(0)

PY = sys.argv[1] if len(sys.argv) > 1 else sys.executable
WORKER = os.path.join(APP, "scripts", "hearth-live.py")
ALEX = "00000000-0000-0000-0000-0000000000a1"
WIFE = "00000000-0000-0000-0000-0000000000a2"
HH = "00000000-0000-0000-0000-00000000000a"
fails = []


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        fails.append(msg)


pg = support.TempPostgres()
api = None
tmp = tempfile.mkdtemp(prefix="hearth-live-test-")
try:
    pg.setup_schema()
    api = support.MockManagementAPI(pg.dsn)
    pg.query(f"""
        insert into auth.users (id, email) values ('{ALEX}', 'alex@example.test'), ('{WIFE}', 'sam@example.test');
        insert into households (id, name, invite_code, created_by) values ('{HH}', 'Test', 'AB12CD34', '{ALEX}');
        insert into household_members (household_id, user_id, role, display_name) values
          ('{HH}', '{ALEX}', 'owner', 'Alex'), ('{HH}', '{WIFE}', 'member', 'Sam');
        insert into transactions (household_id, txn_date, merchant, amount, direction, source) values
          ('{HH}', '2026-10-27', 'REWE', 12.30, 'debit', 'bank_feed');""")

    # ---- git: bare remote + the worker's own checkout
    gitenv = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
                  GIT_COMMITTER_EMAIL="t@t")

    def git(*a, cwd):
        return subprocess.run(["git", *a], cwd=cwd, env=gitenv, capture_output=True, text=True, check=True).stdout

    remote, work = os.path.join(tmp, "remote.git"), os.path.join(tmp, "hearth-live")
    git("init", "-q", "--bare", remote, cwd=tmp)
    git("clone", "-q", remote, work, cwd=tmp)
    app = os.path.join(work, "family-expense-tracker")
    os.makedirs(os.path.join(app, "web"))
    os.makedirs(os.path.join(app, "scripts"))
    shutil.copy(os.path.join(APP, "FEEDBACK_LOOP.md"), app)
    shutil.copy(os.path.join(APP, "scripts", "hearthctl.py"), os.path.join(app, "scripts"))
    with open(os.path.join(app, "web", "sw.js"), "w") as f:
        f.write("const CACHE = 'hearth-v5';\n")
    with open(os.path.join(app, ".gitignore"), "w") as f:
        f.write("web/config.js\n")
    git("add", "-A", cwd=work)
    git("commit", "-q", "-m", "init", cwd=work)
    git("push", "-q", "origin", "HEAD", cwd=work)
    git("branch", "-q", "--set-upstream-to", f"origin/{git('branch', '--show-current', cwd=work).strip()}", cwd=work)
    with open(os.path.join(app, "web", "config.js"), "w") as f:
        f.write("window.APP_CONFIG = {};\n")

    envfile = os.path.join(tmp, "hearth.env")
    with open(envfile, "w") as f:
        f.write("# test\nexport SUPABASE_ACCESS_TOKEN='test-token'\nPROJECT_REF=testref\n")
    notify_log = os.path.join(tmp, "notify.log")
    notify = os.path.join(tmp, "notify.py")
    with open(notify, "w") as f:
        f.write(f"import sys\nopen({notify_log!r}, 'a').write(sys.argv[-1] + '\\n---\\n')\n")
    record = os.path.join(tmp, "claude.jsonl")
    fake = os.path.join(HERE, "fake_claude.py")
    os.chmod(fake, 0o755)
    state_dir = os.path.join(tmp, "state")
    base_env = dict(gitenv, HEARTH_REPO=app, HEARTH_CLAUDE=fake, HEARTH_API_BASE=api.base,
                    HEARTH_ENV_FILE=envfile, HEARTH_STATE_DIR=state_dir, HEARTH_POLL_S="1",
                    HEARTH_RUN_TIMEOUT_S="20", HEARTH_NOTIFY_CMD=f"{sys.executable} {notify}",
                    HEARTH_MAX_PER_HOUR="100", HEARTH_MAX_PER_DAY="100",
                    FAKE_CLAUDE_RECORD=record)
    for k in ("SUPABASE_ACCESS_TOKEN", "PROJECT_REF", "CLAUDE_CONFIG_DIR", "HEARTH_CLAUDE_CONFIG_DIR"):
        base_env.pop(k, None)

    def live(*args, timeout=90, **extra):
        env = dict(base_env, **extra)
        r = subprocess.run([PY, WORKER, *args], env=env, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout.strip(), r.stderr.strip()

    def add(message, kind="idea", user=ALEX, name="Alex"):
        return pg.query(f"insert into feedback (household_id, user_id, author_name, kind, message) values "
                        f"('{HH}', '{user}', '{name}', '{kind}', $m${message}$m$) returning id")[0]["id"]

    def item(i):
        return pg.query(f"select status, resolution_note from feedback where id = '{i}'")[0]

    def state():
        with open(os.path.join(state_dir, "state.json")) as f:
            return json.load(f)

    def set_state(**kv):
        s = state()
        s.update(kv)
        with open(os.path.join(state_dir, "state.json"), "w") as f:
            json.dump(s, f)

    def hb():
        rows = pg.query("select last_seen, detail from service_heartbeats where name = 'hearth-live'")
        return rows[0] if rows else None

    def calls():
        if not os.path.exists(record):
            return []
        with open(record) as f:
            return [json.loads(x) for x in f if x.strip()]

    def notes():
        return open(notify_log).read() if os.path.exists(notify_log) else ""

    # 1. idle poll writes the heartbeat
    code, out, err = live("once")
    check(code == 0 and out.endswith("idle"), f"idle once: {out} {err[-200:]}")
    h = hb()
    check(h is not None and h["detail"].get("busy") is False and h["detail"].get("version"), f"heartbeat written: {h}")

    # 2. a request ships: claimed, Claude run with the right restrictions, reply written
    a = add("[ship] Show the canteen lunches as their own line")
    code, out, err = live("once")
    st = item(a)
    check(out.endswith("shipped") and st["status"] == "shipped" and "Reload" in st["resolution_note"],
          f"ship: {out} → {st}")
    c = calls()[-1]
    argv = c["argv"]
    check(c["item"] == a and os.path.realpath(c["cwd"]) == os.path.realpath(app), "claude ran on that item in the app folder")
    check(argv[argv.index("--permission-mode") + 1] == "dontAsk", "dontAsk: anything not allowed is refused")
    allowed = argv[argv.index("--allowedTools") + 1: argv.index("--disallowedTools")]
    check("Bash(git push)" in allowed and "Edit(web/**)" in allowed and "Write" not in allowed and "Edit" not in allowed
          and not any(t.startswith("Bash(curl *") or t == "Bash" for t in allowed), f"tool allowlist is tight: {allowed}")
    check(argv[argv.index("--disallowedTools") + 1:argv.index("--disallowedTools") + 3] == ["WebFetch", "WebSearch"],
          "web tools removed")
    prompt = argv[argv.index("-p") + 1]
    check("repository is public" in prompt and "supabase/data-fixes/" in prompt and "push is refused, don't retry" in prompt,
          "prompt: public repo (no household specifics, data SQL stays git-ignored), push is best-effort")
    check(c["env"]["HEARTH_SQL_GUARD"] == "1" and c["env"]["PROJECT_REF"] == "testref" and c["env"]["HEARTH_REPO"] is None,
          "claude env: SQL guard on, project ref passed, worker settings not leaked")
    check(state()["attempts"] == {} and len(state()["runs"]) == 1, "attempts cleared, run counted")
    runs = [json.loads(x) for x in open(os.path.join(state_dir, "runs.jsonl"))]
    check(runs[-1]["event"] == "run" and runs[-1]["status"] == "shipped" and os.path.exists(runs[-1]["log"]),
          "run logged with its transcript file")
    check(oct(os.stat(runs[-1]["log"]).st_mode)[-3:] == "600", "run log is private (0600)")

    # 3. a question
    b = add("[question] Make the chart bigger", kind="idea", user=WIFE, name="Sam")
    code, out, err = live("once")
    check(item(b)["status"] == "needs_info", f"question → needs_info: {out}")

    # 4. crashes: retry twice with backoff, then hand back + notify
    d = add("[crash] Change the colours")
    code, out, err = live("once")
    st = item(d)
    check(out.endswith("retry") and st["status"] == "new" and "try 1 of 3" in st["resolution_note"], f"crash 1 → retry: {st}")
    code, out, err = live("once")
    check(out.endswith("idle") and len([x for x in calls() if x["item"] == d]) == 1, "not retried before its backoff")
    set_state(not_before={})
    live("once")
    check("try 2 of 3" in item(d)["resolution_note"], f"crash 2: {item(d)}")
    set_state(not_before={})
    code, out, err = live("once")
    st = item(d)
    check(out.endswith("gave-up") and st["status"] == "needs_info" and "after 3 tries" in st["resolution_note"]
          and "Alex has been told" in st["resolution_note"],
          f"crash 3 → handed back: {st}")
    check(f"request {d[:8]} failed 3×" in notes(), "owner notified after giving up")

    # 5. usage limit: back to new, paused until the reset time, queued items told when
    e = add("[limit] Add a budget line")
    code, out, err = live("once")
    st, s = item(e), state()
    check(out.endswith("usage_limit") and st["status"] == "new" and "usage limit" in st["resolution_note"], f"limit: {st}")
    check(s["pause_reason"] == "usage_limit" and 3500 < s["pause_until"] - time.time() < 3700,
          "paused until the reset epoch from Claude's message")
    check(s["attempts"].get(e, 0) == 0, "a usage limit doesn't count as a failed attempt")
    h = hb()
    check(h["detail"].get("reason") == "usage_limit" and h["detail"].get("paused_until"), f"heartbeat says paused: {h['detail']}")
    f2 = add("[ship] Something else while paused")
    code, out, err = live("once")
    check(out.endswith("paused") and "usage limit" in (item(f2)["resolution_note"] or ""), "paused: new items get the note")
    set_state(pause_until=0, pause_reason="")
    pg.query(f"update feedback set status = 'declined' where id in ('{e}', '{f2}')")

    # 6. Claude not logged in
    g = add("[auth] anything")
    code, out, err = live("once")
    check(out.endswith("auth") and item(g)["status"] == "new" and state()["pause_reason"] == "setup"
          and "isn't signed in" in notes(), f"auth problem → paused + owner told: {out}")
    set_state(pause_until=0, pause_reason="")
    pg.query(f"update feedback set status = 'declined' where id = '{g}'")

    # 7. a hung run is killed at the timeout and retried later
    hgid = add("[hang] slow one")
    t0 = time.time()
    code, out, err = live("once", HEARTH_RUN_TIMEOUT_S="3", timeout=60)
    check(out.endswith("retry") and time.time() - t0 < 40 and item(hgid)["status"] == "new", f"hang killed + retry: {out}")
    pg.query(f"update feedback set status = 'declined' where id = '{hgid}'")
    set_state(not_before={}, attempts={})

    # 8. the SQL guard holds inside a Claude run
    n_before = pg.query("select count(*) n from transactions")[0]["n"]
    gid = add("[guard] Clean up the old transactions")
    live("once")
    guard = json.load(open(record + ".guard")) if os.path.exists(record + ".guard") else {"exit": None, "stderr": ""}
    check(guard["exit"] == 3 and "refused in live mode (DELETE)" in guard["stderr"], f"guard refused the DELETE: {guard}")
    check(pg.query("select count(*) n from transactions")[0]["n"] == n_before, "no transactions deleted")
    check(item(gid)["status"] == "needs_info", "guarded request handed to the owner")

    # 9. caps
    set_state(runs=[time.time() - 60] * 8)
    cid = add("[ship] capped request")
    code, out, err = live("once", HEARTH_MAX_PER_HOUR="8")
    check(out.endswith("capped") and "hourly limit" in (item(cid)["resolution_note"] or "")
          and state()["pause_reason"] == "cap", f"8 runs in the last hour → paused: {out}")
    set_state(runs=[], pause_until=0, pause_reason="")

    # 10. preflight: missing config.js stops before claiming
    os.rename(os.path.join(app, "web", "config.js"), os.path.join(tmp, "config.js"))
    n_calls = len(calls())
    code, out, err = live("once")
    check(out.endswith("preflight") and item(cid)["status"] == "new" and len(calls()) == n_calls
          and "config.js" in notes(), "no config.js → no run, item stays queued, owner told")
    os.rename(os.path.join(tmp, "config.js"), os.path.join(app, "web", "config.js"))
    set_state(pause_until=0, pause_reason="")

    # 11. leftovers in the checkout are stashed (kept), then the run goes ahead
    with open(os.path.join(app, "web", "half-done.js"), "w") as f:
        f.write("// leftover\n")
    code, out, err = live("once")
    stash = subprocess.run(["git", "stash", "list"], cwd=work, capture_output=True, text=True).stdout
    check(out.endswith("shipped") and "hearth-live leftovers" in stash
          and not os.path.exists(os.path.join(app, "web", "half-done.js")), f"dirty checkout stashed: {out} / {stash.strip()}")

    # 12. heartbeat table missing (0011 not applied): still works
    pg.query("alter table service_heartbeats rename to service_heartbeats_off")
    code, out, err = live("once")
    check(code == 0 and out.endswith("idle"), f"works without the heartbeat table: {out} {err[-200:]}")
    pg.query("alter table service_heartbeats_off rename to service_heartbeats")

    # 13. serve: a new request is picked up within seconds; second worker refused
    proc = subprocess.Popen([PY, WORKER, "serve", "--for-seconds", "25"], env=base_env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    time.sleep(2)
    code, out, err = live("once")
    check(code != 0 and "already running" in (err + out), "a second worker refuses to start")
    t0 = time.time()
    sid = add("[ship] Bigger month arrows")
    while time.time() - t0 < 20 and item(sid)["status"] != "shipped":
        time.sleep(0.3)
    took = time.time() - t0
    check(item(sid)["status"] == "shipped" and took < 10, f"serve: request shipped {took:.1f}s after it was sent")
    proc.terminate()
    proc.wait(30)

    # 14. digest
    code, out, err = live("digest", "--send")
    check("Shipped today" in out and "Waiting for an answer" in out and "Bigger month arrows" in out,
          f"digest text:\n{out}")
    check("Shipped today" in notes(), "digest sent through the notify command")

    # 15. doctor and status run
    code, out, err = live("doctor")
    ok_doc = "PASS database reachable" in out and "PASS web/config.js present" in out and "PASS claude CLI" in out
    check(ok_doc, "doctor checks the database, web/config.js and the claude CLI" + ("" if ok_doc else f":\n{out}"))
    code, out, err = live("status")
    check(code == 0 and '"runs_last_hour"' in out, "status prints local state")

    # 16. the worker's own Claude login (HEARTH_CLAUDE_CONFIG_DIR)
    cfg = os.path.join(tmp, "claude-config")
    code, out, err = live("doctor", HEARTH_CLAUDE_CONFIG_DIR=cfg)
    check(f"PASS claude is logged in ({cfg})" in out, f"doctor checks the worker's own Claude login:\n{out}")
    code, out, err = live("doctor", FAKE_CLAUDE_LOGGED_OUT="1")
    check(code != 0 and "FAIL claude is logged in — run once: claude auth login" in out,
          f"doctor fails, with the fix, when claude is logged out:\n{out}")
    check(calls()[-1]["env"]["CLAUDE_CONFIG_DIR"] is None, "default runs use the normal Claude login")
    e = add("[ship] Use the worker's own login")
    code, out, err = live("once", HEARTH_CLAUDE_CONFIG_DIR=cfg)
    c = calls()[-1]
    check(out.endswith("shipped") and c["item"] == e and c["env"]["CLAUDE_CONFIG_DIR"] == cfg
          and c["env"]["HEARTH_CLAUDE_CONFIG_DIR"] is None,
          f"run uses CLAUDE_CONFIG_DIR={cfg} and doesn't leak the worker setting: {out} {c['env']}")
finally:
    if api:
        api.stop()
    pg.stop()
    shutil.rmtree(tmp, ignore_errors=True)

print(f"\n{len(fails)} failure(s)")
sys.exit(1 if fails else 0)
