#!/usr/bin/env bash
# Starts everything for the demo: database, migrations, pre-flight checks, website, Telegram bot.
# Keeps the Mac awake while the bot runs. Stop with: scripts/stop_demo.sh
set -euo pipefail
cd "$(dirname "$0")/.."

PG=/opt/homebrew/opt/postgresql@17/bin
TAILSCALE=/Applications/Tailscale.app/Contents/MacOS/Tailscale
export PYTHONPATH=src
mkdir -p logs

echo "1/5 Database"
if ! "$PG/pg_isready" -h localhost -p 5432 -q; then
  LC_ALL=en_US.UTF-8 "$PG/pg_ctl" -D .pgdata -l .pgdata/server.log -o "-p 5432 -k /tmp" start >/dev/null
  sleep 2
fi
"$PG/pg_isready" -h localhost -p 5432

echo "2/5 Tailscale (Redis lives on the Raspberry Pi)"
if [ -x "$TAILSCALE" ] && ! "$TAILSCALE" status >/dev/null 2>&1; then
  echo "  ✗ Tailscale is not connected. Open the Tailscale app and connect, then run this again."
  exit 1
fi
echo "  ✓ connected"

echo "3/5 Migrations"
uv run alembic upgrade head 2>&1 | grep -v Warning | tail -1

echo "4/5 Pre-flight"
# pipefail (set above) makes this fail when preflight.py fails, even though grep is last in the pipe.
if ! uv run python scripts/preflight.py 2>&1 | grep -v Warning; then
  echo "Pre-flight failed: fix the ✗ items above."
  exit 1
fi

echo "5/5 Website + bot + recommender"
scripts/stop_demo.sh --quiet
bot_log_start=$(wc -c < logs/bot.log 2>/dev/null || echo 0)
PYTHONUNBUFFERED=1 nohup .venv/bin/uvicorn app.main:app --app-dir src --host 127.0.0.1 --port 8000 >> logs/web.log 2>&1 &
PYTHONUNBUFFERED=1 nohup .venv/bin/python -m app.workers.telegram_bot >> logs/bot.log 2>&1 &
bot_pid=$!
# Recommender (RECOMMENDER.md): describes new listing photos and keeps listing vectors up to date, apart from the bot.
PYTHONUNBUFFERED=1 nohup .venv/bin/python -m app.workers.recommender >> logs/recommender.log 2>&1 &
nohup caffeinate -dimsu -w "$bot_pid" >/dev/null 2>&1 &   # no sleep while the bot runs

for _ in $(seq 1 40); do
  if tail -c +"$((bot_log_start + 1))" logs/bot.log | grep -q "bot running"; then
    tail -c +"$((bot_log_start + 1))" logs/bot.log | grep -E "photo recognition|google calendar|bot running" | sed 's/^/  /'
    echo
    echo "Ready."
    echo "  Website:  http://localhost:8000"
    bot_username=$(grep -E '^TELEGRAM_BOT_USERNAME=' .env 2>/dev/null | cut -d= -f2 || true)
    echo "  Telegram: https://t.me/${bot_username:-agentState_bot}"
    echo "  Logs:     tail -f logs/bot.log"
    echo "  Stop:     scripts/stop_demo.sh"
    exit 0
  fi
  if ! kill -0 "$bot_pid" 2>/dev/null; then
    echo "  ✗ The bot stopped while starting. Last lines of logs/bot.log:"
    tail -n 15 logs/bot.log
    exit 1
  fi
  sleep 1
done
echo "  ✗ The bot did not report ready in 40 s. Check logs/bot.log"
exit 1
