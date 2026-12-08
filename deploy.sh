#!/usr/bin/env bash
# Push this laptop copy of newsdesk to the home server, and manage it there.
#
#   ./deploy.sh              push committed code, run the tests there, restart (same as `push`)
#   ./deploy.sh setup        first time: copy the code, create the Python environment, run the tests
#   ./deploy.sh pull-config  bring the server's YAML files (edited in its web UI) to the laptop
#   ./deploy.sh push-config  send the laptop's YAML files to the server (server copies backed up)
#   ./deploy.sh status       is it running, which commit is deployed
#   ./deploy.sh logs         last 80 lines of its log (logs -f to follow)
#
# On the server the app lives in /var/lib/groundlarp/newsdesk, runs as the `groundlarp` user in a
# sandboxed systemd service (deploy/groundlarp.service), and `max` delivers code to it as a member
# of the groundlarp group. See EXPLAINER.md §8-9.
#
# Code (newsdesk/, tests/, ratings/, requirements.txt, README.md, deploy/) is what `push` sends.
# The database, .env, config.local.yaml and the YAML files on the server are never overwritten by
# `push`: the server's web UI edits them, so they only move with pull-config / push-config.
#
# Settings (environment): NEWSDESK_SERVER (default max@192.168.1.175), NEWSDESK_APP (default
# /var/lib/groundlarp/newsdesk), NEWSDESK_PORT (default 8765).
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

SERVER="${NEWSDESK_SERVER:-max@192.168.1.175}"
APP="${NEWSDESK_APP:-/var/lib/groundlarp/newsdesk}"
STAGE="newsdesk-staging"                  # in max's home on the server
PORT="${NEWSDESK_PORT:-8765}"
CODE=(newsdesk tests ratings requirements.txt README.md deploy)
CONFIG=(sources.yaml config.yaml journalists.yaml experts.yaml datasets.yaml)
UNITS=(groundlarp.service groundlarp-egress.service)
# Files land group-owned by groundlarp (the folders are setgid) and group-writable, so both the
# app and max can update them; nobody else can read them.
RSYNC=(rsync -rlptz --no-group --chmod=Dg+rwxs,Fg+rw,o-rwx --exclude=__pycache__ --exclude='*.pyc')

say() { printf '\033[1m==> %s\033[0m\n' "$*"; }
die() { printf '\033[31mError: %s\033[0m\n' "$*" >&2; exit 1; }
remote() { ssh -o BatchMode=yes "$SERVER" "cd $APP && $*"; }

check_ssh() {
  ssh -o BatchMode=yes -o ConnectTimeout=5 "$SERVER" true 2>/dev/null \
    || die "cannot reach $SERVER over SSH without a password (on the LAN? key installed with ssh-copy-id?)"
}

check_clean() {
  if [ -n "$(git status --porcelain -- "${CODE[@]}")" ] && [ "${FORCE:-}" != 1 ]; then
    git status --short -- "${CODE[@]}"
    die "uncommitted code changes (above). Commit them first, or run FORCE=1 ./deploy.sh"
  fi
}

install_deps() {   # create/refresh the venv when requirements.txt changed
  remote '
    if [ ! -x .venv/bin/python ]; then python3 -m venv .venv && chmod -R g+rwX,o-rwx .venv; fi
    if ! cmp -s requirements.txt .venv/requirements.installed 2>/dev/null; then
      echo "installing requirements…"
      .venv/bin/pip install -q --upgrade pip && .venv/bin/pip install -q -r requirements.txt \
        && cp requirements.txt .venv/requirements.installed && chmod -R g+rwX,o-rwx .venv
    fi'
}

run_tests() {   # $1: folder on the server whose code is tested (with the live venv)
  say "Running the tests on the server"
  local out
  out=$(ssh -o BatchMode=yes "$SERVER" "cd $1 && $APP/.venv/bin/python -m unittest discover tests 2>&1 | tail -15") || true
  if ! grep -q '^OK' <<<"$out"; then
    echo "$out"; die "tests failed on the server; the running version was not touched"
  fi
  tail -2 <<<"$out"
}

mark_deployed() { git rev-parse --short HEAD | ssh "$SERVER" "cat > $APP/.deployed-commit && chmod 660 $APP/.deployed-commit"; }

check_units() {   # unit files live in /etc and need sudo: say so when the repo's differ
  local u
  for u in "${UNITS[@]}"; do
    if ! ssh "$SERVER" "cmp -s $APP/deploy/$u /etc/systemd/system/$u"; then
      echo "Note: deploy/$u changed. On the server, install it with:"
      echo "    sudo install -m 644 $APP/deploy/$u /etc/systemd/system/ && sudo systemctl daemon-reload"
    fi
  done
}

restart() {
  say "Restarting"
  ssh -o BatchMode=yes "$SERVER" "sudo -n systemctl restart groundlarp.service" \
    || die "could not restart (is /etc/sudoers.d/groundlarp installed? see EXPLAINER.md §9)"
  for _ in $(seq 1 30); do
    if ssh "$SERVER" "curl -s -o /dev/null http://127.0.0.1:$PORT/" 2>/dev/null; then
      say "Running: http://${SERVER#*@}:$PORT  ($(git rev-parse --short HEAD) $(git log -1 --format=%s))"
      return
    fi
    sleep 1
  done
  die "it did not come back up; see ./deploy.sh logs"
}

cmd="${1:-push}"
case "$cmd" in
  push)
    check_clean; check_ssh
    remote 'test -x .venv/bin/python' || die "not set up on the server yet: run ./deploy.sh setup"
    # Stage and test the new code next to the live copy; the live copy changes only if tests pass.
    say "Sending code to $SERVER:~/$STAGE"
    ssh "$SERVER" "mkdir -p ~/$STAGE"
    rsync -rlptz --delete --relative --exclude=__pycache__ --exclude='*.pyc' "${CODE[@]}" "$SERVER:$STAGE/"
    # The tests use the YAML files as fixtures: test against the server's own.
    ssh "$SERVER" "cd $APP && cp ${CONFIG[*]} ~/$STAGE/ && cp ~/$STAGE/requirements.txt $APP/requirements.txt"
    install_deps
    run_tests "~/$STAGE"
    say "Installing it in $APP"
    ssh "$SERVER" "cd ~/$STAGE && ${RSYNC[*]} --delete --relative ${CODE[*]} $APP/"
    mark_deployed
    check_units
    restart
    ;;

  setup)
    check_ssh
    say "Checking the server"
    ssh "$SERVER" "command -v python3 >/dev/null || { echo 'python3 is missing'; exit 1; }
      python3 -c 'import sys; assert sys.version_info >= (3, 10)' || { echo 'python3 is older than 3.10'; exit 1; }
      command -v rsync >/dev/null || { echo 'rsync is missing on the server'; exit 1; }
      test -d $APP -a -w $APP || { echo '$APP does not exist or max cannot write to it: do the server steps first'; exit 1; }
      python3 --version" || die "fix the above on the server, then run setup again"
    say "Copying code"
    "${RSYNC[@]}" --delete --relative "${CODE[@]}" "$SERVER:$APP/"
    mark_deployed
    say "Copying config, data and .env (only files the server does not have yet)"
    extras=("${CONFIG[@]}" logo2.png)
    [ -f .env ] && extras+=(.env)
    [ -f newsdesk.db ] && extras+=(newsdesk.db)
    "${RSYNC[@]}" --ignore-existing "${extras[@]}" "$SERVER:$APP/"
    say "Creating the Python environment"
    install_deps
    run_tests "$APP"
    echo
    echo "Code installed. If the service is not installed yet, continue with the server steps (EXPLAINER.md §9)."
    ;;

  pull-config)
    check_ssh
    say "Fetching the server's YAML files"
    rsync -tz "${CONFIG[@]/#/$SERVER:$APP/}" ./
    git status --short -- "${CONFIG[@]}"
    echo "Review with: git diff -- *.yaml   (commit to keep, git checkout -- <file> to drop)"
    ;;

  push-config)
    check_ssh
    stamp=$(date +%Y%m%d-%H%M%S)
    say "Backing up the server's YAML to $APP/backups/$stamp"
    remote "mkdir -p backups/$stamp && cp ${CONFIG[*]} backups/$stamp/ 2>/dev/null || true"
    say "Sending the laptop's YAML files"
    "${RSYNC[@]}" "${CONFIG[@]}" "$SERVER:$APP/"
    restart
    ;;

  status)
    check_ssh
    echo "Deployed commit: $(remote 'cat .deployed-commit 2>/dev/null || echo unknown')   (laptop HEAD: $(git rev-parse --short HEAD))"
    ssh "$SERVER" 'systemctl --no-pager status groundlarp.service | head -5' || true
    ;;

  logs)
    check_ssh
    if [ "${2:-}" = -f ]; then ssh -t "$SERVER" 'journalctl -u groundlarp.service -f'
    else ssh "$SERVER" 'journalctl -u groundlarp.service -n 80 --no-pager'; fi
    ;;

  *) sed -n '2,9p' "$0"; exit 1 ;;
esac
