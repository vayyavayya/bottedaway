#!/bin/bash
# install-live-worker.sh — turns on live mode for Hearth's "Improve Hearth" box (macOS).
#
# Sets up a separate checkout for the worker (so it never touches your own working copy),
# installs scripts/hearth-live.py as a launchd agent that starts at login and stays up, and
# (when HQ's hq-notify exists or HEARTH_NOTIFY_CMD is set) a 22:00 digest to Ajit's phone via HQ push. Idempotent: run it again
# after pulling to update.
#
# Optional environment:
#   HEARTH_SITE_URL       live site, e.g. https://<site>.netlify.app (lets Claude verify deploys)
#   HEARTH_NETLIFY_SITE   Netlify site name, if this checkout has no .netlify/state.json
#   HEARTH_NOTIFY_CMD     notifier command (message appended); default ~/HQ/scripts/hq-notify hearth = HQ phone push (Telegram is off since 1 Nov 2026)
#   HEARTH_CLAUDE_CONFIG_DIR  the worker's own Claude Code login, separate from yours
#                         (log it in once: CLAUDE_CONFIG_DIR=<dir> claude auth login)
#   HEARTH_GH_CONFIG_DIR  a GitHub CLI config with a sign-in used only for the worker's git push
#                         (GH_CONFIG_DIR=<dir> gh auth login); other tools' GitHub setup is untouched
#
#   scripts/install-live-worker.sh              install / update
#   scripts/install-live-worker.sh --uninstall  stop and remove the launchd agents (keeps logs/state)
#
# Needs: ~/.config/hearth/env (SUPABASE_ACCESS_TOKEN, PROJECT_REF), web/config.js in this
# checkout, the claude CLI logged in, git push access, and the Netlify CLI logged in.
set -euo pipefail
[ "$(uname -s)" = Darwin ] || { echo "macOS only"; exit 1; }

APP="$(cd "$(dirname "$0")/.." && pwd)"                 # this checkout's family-expense-tracker/
SRC_ROOT="$(git -C "$APP" rev-parse --show-toplevel)"
WORKER_ROOT="${HEARTH_WORKER_ROOT:-$HOME/src/hearth-live}"
WORKER_APP="$WORKER_ROOT/family-expense-tracker"
LIB="$HOME/.local/lib/hearth-live"
LA="$HOME/Library/LaunchAgents"
LOGS="$HOME/Library/Logs"
UID_=$(id -u)
SITE_NAME="${HEARTH_NETLIFY_SITE:-}"
NOTIFY_CMD="${HEARTH_NOTIFY_CMD:-}"
SITE_URL="${HEARTH_SITE_URL:-}"
CLAUDE_CFG="${HEARTH_CLAUDE_CONFIG_DIR:-}"
GH_CFG="${HEARTH_GH_CONFIG_DIR:-}"

if [ "${1:-}" = "--uninstall" ]; then
  for l in com.ajit.hearth-live com.ajit.hearth-digest; do
    launchctl bootout "gui/$UID_/$l" 2>/dev/null || true
    rm -f "$LA/$l.plist"
  done
  echo "live worker removed (state kept in ~/.local/state/hearth-live, logs in $LOGS/hearth-live.log)"
  exit 0
fi

ok()   { printf 'PASS %s\n' "$*"; }
bad()  { printf 'FAIL %s\n' "$*"; exit 1; }
PATHS="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$HOME/.local/bin"
export PATH="$PATH:$PATHS"   # caller first; the usual Mac locations as fallback

# ---- prerequisites (secrets are checked for presence only, never printed)
ENVF="$HOME/.config/hearth/env"
if [ -f "$ENVF" ] && grep -Eq '^ *(export +)?SUPABASE_ACCESS_TOKEN=..' "$ENVF" && grep -Eq '^ *(export +)?PROJECT_REF=..' "$ENVF"; then
  ok "hearth env file has the token and project ref"
else
  bad "$ENVF needs SUPABASE_ACCESS_TOKEN and PROJECT_REF (see FEEDBACK_LOOP.md)"
fi
chmod 600 "$ENVF"
[ -f "$APP/web/config.js" ] && ok "web/config.js present" || bad "web/config.js missing in $APP — deploys would take the app down"
CLAUDE="${HEARTH_CLAUDE:-$(command -v claude || true)}"
for c in "$HOME/.claude/local/claude" "$HOME/.local/bin/claude" /opt/homebrew/bin/claude /usr/local/bin/claude; do
  if [ -z "$CLAUDE" ] && [ -x "$c" ]; then CLAUDE="$c"; fi
done
if [ -n "$CLAUDE" ] && [ -x "$CLAUDE" ]; then ok "claude CLI: $CLAUDE"; else bad "claude CLI not found (set HEARTH_CLAUDE=/path/to/claude)"; fi
# The worker runs without a terminal, so the login it uses must work headless.
if [ -n "$CLAUDE_CFG" ]; then
  AUTH="$(CLAUDE_CONFIG_DIR="$CLAUDE_CFG" "$CLAUDE" auth status --json 2>/dev/null || true)"
else
  AUTH="$("$CLAUDE" auth status --json 2>/dev/null || true)"
fi
if echo "$AUTH" | grep -Eq '"loggedIn": *true'; then
  ok "claude is logged in${CLAUDE_CFG:+ (the worker login in $CLAUDE_CFG)}"
elif echo "$AUTH" | grep -Eq '"loggedIn": *false'; then
  bad "claude is not logged in${CLAUDE_CFG:+ for $CLAUDE_CFG} — run once: ${CLAUDE_CFG:+CLAUDE_CONFIG_DIR=$CLAUDE_CFG }claude auth login"
else
  echo "note: couldn't ask this claude CLI for its login status; the doctor run at the end checks it"
fi
NODE_DIR="$(dirname "$(command -v node || echo /opt/homebrew/bin/node)")"
command -v npx >/dev/null && ok "node/npx: $NODE_DIR" || bad "node/npx not found"
SUPA_DIR="$(dirname "$(command -v supabase || echo /opt/homebrew/bin/supabase)")"
GIT_DIR_="$(dirname "$(command -v git)")"
ORIGIN="$(git -C "$SRC_ROOT" remote get-url origin)"
BRANCH="$(git -C "$SRC_ROOT" branch --show-current)"
[ -n "$BRANCH" ] && ok "branch $BRANCH from $ORIGIN" || bad "this checkout is on a detached HEAD"

# ---- the worker's own checkout (run from inside it — e.g. on a Mac with no other checkout —
# and it is used as is: nothing is cloned or copied onto itself)
SAME=""
if [ -d "$WORKER_APP" ] && [ "$(cd "$WORKER_APP" && pwd -P)" = "$(cd "$APP" && pwd -P)" ]; then SAME=1; fi
if [ ! -d "$WORKER_ROOT/.git" ]; then
  mkdir -p "$(dirname "$WORKER_ROOT")"
  git clone --quiet --branch "$BRANCH" "$ORIGIN" "$WORKER_ROOT"
else
  git -C "$WORKER_ROOT" fetch --quiet origin
  git -C "$WORKER_ROOT" checkout --quiet "$BRANCH"
  git -C "$WORKER_ROOT" pull --quiet --ff-only
fi
git -C "$WORKER_ROOT" config user.name  "$(git -C "$SRC_ROOT" config user.name  || echo 'Hearth live worker')"
git -C "$WORKER_ROOT" config user.email "$(git -C "$SRC_ROOT" config user.email || echo 'hearth-live@localhost')"
if [ -z "$SAME" ]; then
  install -m 600 "$APP/web/config.js" "$WORKER_APP/web/config.js"
else
  chmod 600 "$WORKER_APP/web/config.js"
  ok "installing from the worker checkout itself"
fi
ok "worker checkout $WORKER_ROOT at $(git -C "$WORKER_ROOT" rev-parse --short HEAD)"

# GitHub: optionally push with a sign-in of the worker's own (HEARTH_GH_CONFIG_DIR).
if [ -n "$GH_CFG" ]; then
  GH_BIN="$(command -v gh || true)"
  [ -n "$GH_BIN" ] || bad "HEARTH_GH_CONFIG_DIR is set but the gh CLI isn't installed"
  git -C "$WORKER_ROOT" config --replace-all credential.https://github.com.helper ""
  git -C "$WORKER_ROOT" config --add credential.https://github.com.helper "!GH_CONFIG_DIR='$GH_CFG' '$GH_BIN' auth git-credential"
  if GH_CONFIG_DIR="$GH_CFG" "$GH_BIN" auth status >/dev/null 2>&1; then
    if git -C "$WORKER_ROOT" push --dry-run --quiet >/dev/null 2>&1; then
      ok "git push works with the worker's own GitHub sign-in (dry run)"
    else
      echo "note: GitHub sign-in found in $GH_CFG, but a dry-run push was refused — changes stay local until fixed"
    fi
  else
    echo "note: no GitHub sign-in in $GH_CFG yet — changes are committed locally and not pushed"
  fi
fi

# Netlify: reuse this checkout's site link, or link by site name.
if [ -z "$SAME" ] && [ -f "$APP/.netlify/state.json" ]; then
  mkdir -p "$WORKER_APP/.netlify" && install -m 600 "$APP/.netlify/state.json" "$WORKER_APP/.netlify/state.json"
  ok "netlify site link copied"
elif [ ! -f "$WORKER_APP/.netlify/state.json" ]; then
  [ -n "$SITE_NAME" ] || bad "no .netlify/state.json here — set HEARTH_NETLIFY_SITE=<site name> and rerun"
  (cd "$WORKER_APP" && npx --yes netlify-cli link --name "$SITE_NAME" >/dev/null 2>&1) \
    && ok "netlify linked to $SITE_NAME" || bad "netlify link failed — run 'npx netlify-cli login' once, then rerun"
fi
NSTATUS="$(cd "$WORKER_APP" && npx --yes netlify-cli status 2>&1 || true)"
if echo "$NSTATUS" | grep -qi "not logged in"; then
  bad "netlify CLI not logged in — run 'npx netlify-cli login' once, then rerun"
fi
ok "netlify CLI logged in"

# ---- install the worker
mkdir -p "$LIB" "$LA" "$LOGS"
install -m 755 "$APP/scripts/hearth-live.py" "$LIB/hearth-live.py"
NOTIFY="$NOTIFY_CMD"
if [ -z "$NOTIFY" ] && [ -x "$HOME/HQ/scripts/hq-notify" ]; then NOTIFY="$HOME/HQ/scripts/hq-notify hearth"; fi   # HQ → phone push
RUN_PATH="$(dirname "$CLAUDE"):$NODE_DIR:$SUPA_DIR:$GIT_DIR_:$PATHS"

plist() {  # label, program args (xml), extra keys (xml)
  cat > "$LA/$1.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$1</string>
  <key>ProgramArguments</key><array>$2</array>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>$RUN_PATH</string>
    <key>HOME</key><string>$HOME</string>
    <key>HEARTH_REPO</key><string>$WORKER_APP</string>
    <key>HEARTH_CLAUDE</key><string>$CLAUDE</string>
    <key>HEARTH_NOTIFY_CMD</key><string>$NOTIFY</string>
    <key>HEARTH_SITE_URL</key><string>$SITE_URL</string>
    <key>HEARTH_CLAUDE_CONFIG_DIR</key><string>$CLAUDE_CFG</string>
  </dict>
  <key>StandardOutPath</key><string>$LOGS/hearth-live.log</string>
  <key>StandardErrorPath</key><string>$LOGS/hearth-live.log</string>
  $3
</dict></plist>
EOF
  plutil -lint "$LA/$1.plist" >/dev/null
  launchctl bootout "gui/$UID_/$1" 2>/dev/null || true
  launchctl bootstrap "gui/$UID_" "$LA/$1.plist"
}
plist com.ajit.hearth-live \
  "<string>/usr/bin/python3</string><string>$LIB/hearth-live.py</string><string>serve</string>" \
  "<key>RunAtLoad</key><true/><key>KeepAlive</key><true/><key>ThrottleInterval</key><integer>30</integer>"
ok "launchd agent com.ajit.hearth-live running"
if [ -n "$NOTIFY" ]; then
  plist com.ajit.hearth-digest \
    "<string>/usr/bin/python3</string><string>$LIB/hearth-live.py</string><string>digest</string><string>--send</string>" \
    "<key>StartCalendarInterval</key><dict><key>Hour</key><integer>22</integer><key>Minute</key><integer>0</integer></dict>"
  ok "22:00 digest via: $NOTIFY"
else
  echo "note: no notifier (no ~/HQ/scripts/hq-notify and HEARTH_NOTIFY_CMD unset) — the 22:00 digest is not installed"
fi

# ---- prove it
sleep 3
launchctl print "gui/$UID_/com.ajit.hearth-live" | grep -q "state = running" && ok "worker process is running" \
  || bad "worker is not running — see $LOGS/hearth-live.log"
HEARTH_REPO="$WORKER_APP" HEARTH_CLAUDE="$CLAUDE" HEARTH_NOTIFY_CMD="$NOTIFY" HEARTH_SITE_URL="$SITE_URL" \
  HEARTH_CLAUDE_CONFIG_DIR="$CLAUDE_CFG" PATH="$RUN_PATH" \
  /usr/bin/python3 "$LIB/hearth-live.py" doctor --live-claude
