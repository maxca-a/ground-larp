#!/usr/bin/env bash
# Push this laptop copy of newsdesk to the home server, and manage it there.
#
#   ./deploy.sh              push committed code, run the tests there, restart (same as `push`)
#   ./deploy.sh setup        first time: copy everything, create the venv, install the service
#   ./deploy.sh pull-config  bring the server's YAML files (edited in its web UI) to the laptop
#   ./deploy.sh push-config  send the laptop's YAML files to the server (server copies backed up)
#   ./deploy.sh status       is it running, which commit is deployed
#   ./deploy.sh logs         last 80 lines of its log (logs -f to follow)
#
# Code (newsdesk/, tests/, ratings/, requirements.txt) is what `push` sends. The database,
# .env and the YAML files on the server are never overwritten by `push`: the server's web UI
# edits them, so they only move with pull-config / push-config.
#
# Settings (environment): NEWSDESK_SERVER (default max@192.168.1.175), NEWSDESK_REMOTE_DIR
# (default newsdesk, relative to the server user's home), NEWSDESK_PORT (default 8765).
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

SERVER="${NEWSDESK_SERVER:-max@192.168.1.175}"
RDIR="${NEWSDESK_REMOTE_DIR:-newsdesk}"
PORT="${NEWSDESK_PORT:-8765}"
CODE=(newsdesk tests ratings requirements.txt README.md deploy)
CONFIG=(sources.yaml config.yaml journalists.yaml experts.yaml datasets.yaml)
RSYNC=(rsync -az --exclude=__pycache__ --exclude='*.pyc')

say() { printf '\033[1m==> %s\033[0m\n' "$*"; }
die() { printf '\033[31mError: %s\033[0m\n' "$*" >&2; exit 1; }
remote() { ssh -o BatchMode=yes "$SERVER" "cd ~/$RDIR && $*"; }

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
    if [ ! -x .venv/bin/python ]; then python3 -m venv .venv; fi
    if ! cmp -s requirements.txt .venv/requirements.installed 2>/dev/null; then
      echo "installing requirements…"
      .venv/bin/pip install -q --upgrade pip && .venv/bin/pip install -q -r requirements.txt \
        && cp requirements.txt .venv/requirements.installed
    fi'
}

run_tests() {   # $1: folder on the server whose code is tested (with the live venv)
  say "Running the tests on the server"
  local out
  out=$(ssh -o BatchMode=yes "$SERVER" "cd ~/$1 && ~/$RDIR/.venv/bin/python -m unittest discover tests 2>&1 | tail -15") || true
  if ! grep -q '^OK' <<<"$out"; then
    echo "$out"; die "tests failed on the server; the running version was not touched"
  fi
  tail -2 <<<"$out"
}

send_code() {   # $1: destination folder on the server. --delete only inside the code folders.
  "${RSYNC[@]}" --delete --relative "${CODE[@]}" "$SERVER:$1/"
}

mark_deployed() { git rev-parse --short HEAD | ssh "$SERVER" "cat > ~/$RDIR/.deployed-commit"; }

restart() {
  say "Restarting"
  remote 'systemctl --user restart newsdesk'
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
    say "Sending code to $SERVER:~/$RDIR-staging"
    ssh "$SERVER" "mkdir -p ~/$RDIR-staging"
    send_code "$RDIR-staging"
    # The tests use the YAML files as fixtures: test against the server's own.
    ssh "$SERVER" "cp ~/$RDIR-staging/requirements.txt ~/$RDIR/requirements.txt && cd ~/$RDIR && cp ${CONFIG[*]} ~/$RDIR-staging/"
    install_deps
    run_tests "$RDIR-staging"
    say "Installing it in ~/$RDIR"
    ssh "$SERVER" "cd ~/$RDIR-staging && rsync -a --delete --relative ${CODE[*]} ~/$RDIR/"
    mark_deployed
    ssh "$SERVER" "cmp -s ~/$RDIR/deploy/newsdesk.service ~/.config/systemd/user/newsdesk.service \
      || { cp ~/$RDIR/deploy/newsdesk.service ~/.config/systemd/user/ && systemctl --user daemon-reload; }"
    restart
    ;;

  setup)
    check_ssh
    say "Checking the server"
    ssh "$SERVER" 'command -v python3 >/dev/null || { echo "python3 is missing"; exit 1; }
      python3 -c "import sys; assert sys.version_info >= (3, 10), sys.version" || { echo "python3 is older than 3.10"; exit 1; }
      python3 -c "import venv, ensurepip" 2>/dev/null || { echo "python venv/ensurepip missing"; exit 1; }
      command -v rsync >/dev/null || { echo "rsync is missing on the server (emerge net-misc/rsync)"; exit 1; }
      command -v curl >/dev/null || { echo "curl is missing on the server (emerge net-misc/curl)"; exit 1; }
      python3 --version' || die "fix the above on the server, then run setup again"
    ssh "$SERVER" "mkdir -p ~/$RDIR"
    say "Copying code"
    send_code "$RDIR"
    mark_deployed
    say "Copying config, data and .env (only files the server does not have yet)"
    extras=("${CONFIG[@]}" logo2.png)
    [ -f .env ] && extras+=(.env)
    [ -f newsdesk.db ] && extras+=(newsdesk.db)
    "${RSYNC[@]}" --ignore-existing "${extras[@]}" "$SERVER:$RDIR/"
    say "Creating the Python environment"
    install_deps
    run_tests "$RDIR"
    say "Installing the service"
    ssh "$SERVER" "mkdir -p ~/.config/systemd/user && cp ~/$RDIR/deploy/newsdesk.service ~/.config/systemd/user/ \
      && systemctl --user daemon-reload && systemctl --user enable newsdesk >/dev/null"
    restart
    if ! ssh "$SERVER" 'loginctl show-user "$USER" -p Linger 2>/dev/null | grep -q yes'; then
      echo
      echo "One last step, so it starts at boot without you logging in. On the server, run once:"
      echo "    sudo loginctl enable-linger \$USER"
    fi
    ;;

  pull-config)
    check_ssh
    say "Fetching the server's YAML files"
    "${RSYNC[@]}" "${CONFIG[@]/#/$SERVER:$RDIR/}" ./
    git status --short -- "${CONFIG[@]}"
    echo "Review with: git diff -- *.yaml   (commit to keep, git checkout -- <file> to drop)"
    ;;

  push-config)
    check_ssh
    stamp=$(date +%Y%m%d-%H%M%S)
    say "Backing up the server's YAML to ~/$RDIR/backups/$stamp"
    remote "mkdir -p backups/$stamp && cp ${CONFIG[*]} backups/$stamp/ 2>/dev/null || true"
    say "Sending the laptop's YAML files"
    "${RSYNC[@]}" "${CONFIG[@]}" "$SERVER:$RDIR/"
    restart
    ;;

  status)
    check_ssh
    echo "Deployed commit: $(remote 'cat .deployed-commit 2>/dev/null || echo unknown')   (laptop HEAD: $(git rev-parse --short HEAD))"
    remote 'systemctl --user --no-pager status newsdesk | head -5' || true
    ;;

  logs)
    check_ssh
    if [ "${2:-}" = -f ]; then ssh -t "$SERVER" 'journalctl --user -u newsdesk -f'
    else ssh "$SERVER" 'journalctl --user -u newsdesk -n 80 --no-pager'; fi
    ;;

  *) sed -n '2,10p' "$0"; exit 1 ;;
esac
