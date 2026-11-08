#!/usr/bin/env bash
# Stops the website, the Telegram bot, the recommender and the keep-awake. The database keeps running (add --all to stop it too).
cd "$(dirname "$0")/.."
pkill -f "uvicorn app.main:app" 2>/dev/null || true
pkill -f "app.workers.telegram_bot" 2>/dev/null || true
pkill -f "app.workers.recommender" 2>/dev/null || true
pkill -f "caffeinate -dimsu -w" 2>/dev/null || true
if [ "${1:-}" = "--all" ]; then
  /opt/homebrew/opt/postgresql@17/bin/pg_ctl -D .pgdata stop >/dev/null 2>&1 || true
fi
[ "${1:-}" = "--quiet" ] || echo "Stopped website and bot${1:+ and database}."
