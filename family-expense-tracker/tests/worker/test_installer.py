#!/usr/bin/env python3
"""Runs scripts/install-live-worker.sh end to end with stand-ins for the macOS and network
tools (uname, launchctl, plutil, npx, claude, gh) in a throwaway HOME, from inside the worker
checkout itself (a Mac with no other checkout). Checks what it installs: the launchd plist and
its settings, the worker's own Claude login and GitHub sign-in, and that it stops with the
fix when claude is logged out. Nothing outside the temp folder is touched."""
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
APP_SRC = os.path.abspath(os.path.join(HERE, "..", ".."))
fails = []


def check(cond, what):
    print(("PASS " if cond else "FAIL ") + what)
    if not cond:
        fails.append(what)


if not shutil.which("git") or not shutil.which("bash"):
    print("SKIP: needs git and bash")
    sys.exit(0)

SHIMS = {
    "uname": "echo Darwin",
    "plutil": "exit 0",
    "launchctl": 'echo "launchctl $*" >> "$HOME/launchctl.log"; '
                 '[ "$1" = print ] && echo "state = running"; exit 0',
    "npx": 'case "$*" in *status*) echo "Current Netlify User: test";; *) echo "netlify-cli/27.0.0";; esac',
    "gh": 'case "$*" in "auth status"*) exit 0;; *git-credential*) echo username=x; echo password=y;; esac',
    "claude": 'if [ "$1" = auth ]; then '
              '  if [ "$FAKE_LOGGED_OUT" = 1 ]; then echo \'{"loggedIn": false}\'; else echo \'{"loggedIn": true}\'; fi; '
              '  echo "$CLAUDE_CONFIG_DIR" > "$HOME/claude-config-seen"; exit 0; fi; '
              'echo \'{"type":"result","subtype":"success","is_error":false,"result":"OK"}\'',
    "hermes": "exit 0",
}

tmp = tempfile.mkdtemp(prefix="hearth-installer-test-")
try:
    home = os.path.join(tmp, "home")
    shims = os.path.join(tmp, "bin")
    os.makedirs(shims)
    os.makedirs(os.path.join(home, ".config", "hearth"))
    for name, body in SHIMS.items():
        p = os.path.join(shims, name)
        with open(p, "w") as f:
            f.write("#!/bin/bash\n" + body + "\n")
        os.chmod(p, 0o755)
    with open(os.path.join(home, ".config", "hearth", "env"), "w") as f:
        f.write("SUPABASE_ACCESS_TOKEN=sbp_test\nPROJECT_REF=testref\n")

    # origin (bare) + the worker checkout cloned from it, holding this app's files
    origin = os.path.join(tmp, "origin.git")
    root = os.path.join(home, "src", "hearth-live")
    genv = dict(os.environ, HOME=home, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")

    def git(*a, cwd=None):
        return subprocess.run(["git", *a], cwd=cwd, env=genv, capture_output=True, text=True, check=True)

    git("init", "-q", "--bare", "-b", "main", origin)
    seed = os.path.join(tmp, "seed")
    shutil.copytree(APP_SRC, os.path.join(seed, "family-expense-tracker"),
                    ignore=shutil.ignore_patterns("__pycache__", "config.js", ".netlify", "node_modules"))
    git("init", "-q", "-b", "main", cwd=seed)
    git("add", "-A", cwd=seed)
    git("commit", "-qm", "seed", cwd=seed)
    git("remote", "add", "origin", origin, cwd=seed)
    git("push", "-q", "origin", "main", cwd=seed)
    git("clone", "-q", origin, root)
    app = os.path.join(root, "family-expense-tracker")
    with open(os.path.join(app, "web", "config.js"), "w") as f:
        f.write("window.APP_CONFIG = {};\n")
    os.makedirs(os.path.join(app, ".netlify"))
    with open(os.path.join(app, ".netlify", "state.json"), "w") as f:
        f.write('{"siteId": "test"}\n')
    git("commit", "-q", "--allow-empty", "-m", "local, not pushed", cwd=root)

    gh_cfg = os.path.join(home, ".config", "hearth", "gh")
    claude_cfg = os.path.join(home, ".config", "hearth", "claude")
    env = dict(genv, PATH=shims + ":" + os.environ["PATH"], HEARTH_CLAUDE=os.path.join(shims, "claude"),
               HEARTH_SITE_URL="https://example.netlify.app", HEARTH_TELEGRAM="telegram:1",
               HEARTH_CLAUDE_CONFIG_DIR=claude_cfg, HEARTH_GH_CONFIG_DIR=gh_cfg,
               HEARTH_API_BASE="http://127.0.0.1:9")   # the closing doctor run reaches no real API
    run = subprocess.run(["bash", os.path.join(app, "scripts", "install-live-worker.sh")], cwd=app, env=env,
                         capture_output=True, text=True, timeout=120)
    out = run.stdout + run.stderr
    # The doctor at the end has no database to reach here, so only the installer's own steps
    # are judged.
    check("PASS installing from the worker checkout itself" in out, "uses the checkout it runs from (no clone, no copy)")
    check(f"PASS claude is logged in (the worker login in {claude_cfg})" in out, "checks the worker's own Claude login")
    with open(os.path.join(home, "claude-config-seen")) as f:
        check(f.read().strip() == claude_cfg, "asks claude about that login (CLAUDE_CONFIG_DIR passed)")
    check("PASS git push works with the worker's own GitHub sign-in (dry run)" in out, "GitHub sign-in checked with a dry-run push")
    helpers = git("config", "--get-all", "credential.https://github.com.helper", cwd=root).stdout.splitlines()
    check(helpers == ["", f"!GH_CONFIG_DIR='{gh_cfg}' '{os.path.join(shims, 'gh')}' auth git-credential"],
          f"only the worker checkout pushes with that sign-in: {helpers}")
    check("PASS launchd agent com.ajit.hearth-live running" in out and "PASS 22:00 digest" in out,
          "launchd agents bootstrapped")
    if fails:
        print(out)
        raise SystemExit(1)
    with open(os.path.join(home, "Library", "LaunchAgents", "com.ajit.hearth-live.plist"), "rb") as f:
        pl = plistlib.load(f)
    ev = pl["EnvironmentVariables"]
    check(pl["ProgramArguments"][-1] == "serve" and pl["KeepAlive"] is True and ev["HEARTH_REPO"] == app
          and ev["HEARTH_CLAUDE_CONFIG_DIR"] == claude_cfg and ev["HEARTH_SITE_URL"] == "https://example.netlify.app"
          and ev["HEARTH_NOTIFY_CMD"].endswith("send --to telegram:1 --quiet"),
          f"plist settings: {ev}")
    check(oct(os.stat(os.path.join(app, "web", "config.js")).st_mode)[-3:] == "600", "web/config.js made private")

    # Run again (idempotent) and once with claude logged out: it must stop with the fix.
    run2 = subprocess.run(["bash", os.path.join(app, "scripts", "install-live-worker.sh")], cwd=app, env=env,
                          capture_output=True, text=True, timeout=120)
    helpers2 = git("config", "--get-all", "credential.https://github.com.helper", cwd=root).stdout.splitlines()
    check(helpers2 == helpers and "PASS installing from the worker checkout itself" in run2.stdout, "re-running is idempotent")
    run3 = subprocess.run(["bash", os.path.join(app, "scripts", "install-live-worker.sh")], cwd=app,
                          env=dict(env, FAKE_LOGGED_OUT="1"), capture_output=True, text=True, timeout=120)
    check(run3.returncode != 0 and f"run once: CLAUDE_CONFIG_DIR={claude_cfg} claude auth login" in run3.stdout,
          "stops with the login command when claude is logged out")
    if fails:
        print(out)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print(f"\n{len(fails)} failure(s)")
sys.exit(1 if fails else 0)
