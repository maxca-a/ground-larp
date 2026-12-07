#!/usr/bin/env bash
# Double-click launcher: starts newsdesk in the background (if it isn't already running)
# and opens it in your browser. Output goes to newsdesk.log in this folder.
cd "$(dirname "$(readlink -f "$0")")" || exit 1
PORT="${NEWSDESK_PORT:-8765}"
# Optional secrets (e.g. ANTHROPIC_API_KEY=...) in a .env file next to this script.
if [ -f .env ]; then set -a; . ./.env; set +a; fi
URL="http://127.0.0.1:$PORT"

say() {   # show a message even when there is no terminal
  if command -v kdialog >/dev/null; then kdialog --title newsdesk --error "$1"
  elif command -v notify-send >/dev/null; then notify-send newsdesk "$1"
  else echo "$1" >&2; fi
}
running() { (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null; }

# If the code changed since the running copy started, restart it so you see the new version.
if running && [ -f .server-started ] && \
   [ -n "$(find newsdesk sources.yaml config.yaml -newer .server-started \( -name '*.py' -o -name '*.html' -o -name '*.css' -o -name '*.yaml' \) -print -quit 2>/dev/null)" ]; then
  echo "=== code changed, restarting $(date) ===" >> newsdesk.log
  curl -s -X POST "$URL/quit" >/dev/null 2>&1 || pkill -f "newsdesk serve --port $PORT"
  for _ in $(seq 1 20); do running || break; sleep 0.5; done
fi
# A copy started before this check existed has no stamp: restart it once.
if running && [ ! -f .server-started ]; then
  curl -s -X POST "$URL/quit" >/dev/null 2>&1 || pkill -f "newsdesk serve --port $PORT"
  for _ in $(seq 1 20); do running || break; sleep 0.5; done
fi

if ! running; then
  if [ ! -x .venv/bin/python ]; then   # first run on a new machine: set up the environment
    command -v notify-send >/dev/null && notify-send newsdesk "First start: installing dependencies…"
    python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt >> newsdesk.log 2>&1 \
      || { say "Could not install dependencies. See $(pwd)/newsdesk.log"; exit 1; }
  fi
  echo "=== started $(date) ===" >> newsdesk.log
  touch .server-started
  nohup .venv/bin/python -m newsdesk serve --port "$PORT" >> newsdesk.log 2>&1 &
  for _ in $(seq 1 60); do running && break; sleep 0.5; done
  running || { say "newsdesk did not start. See $(pwd)/newsdesk.log"; exit 1; }
fi
xdg-open "$URL" >/dev/null 2>&1 &
