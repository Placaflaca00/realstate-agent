#!/usr/bin/env bash
# Puts back a backup made by backup_data.sh: database and listing photos. What is there now is backed up first.
#   scripts/restore_data.sh backups/2026-10-27_150000-demo
set -euo pipefail
cd "$(dirname "$0")/.."

dir=${1:?"usage: scripts/restore_data.sh backups/<folder>"}
dir=${dir%/}
[ -f "$dir/realestate.dump" ] || { echo "No realestate.dump in $dir"; exit 1; }
PG=/opt/homebrew/opt/postgresql@17/bin

scripts/stop_demo.sh --quiet
scripts/backup_data.sh before-restore

# The postgres superuser (local socket) recreates the database: PostGIS can only be created by a superuser.
"$PG/psql" -h /tmp -p 5432 -U postgres -d postgres -q -c "DROP DATABASE realestate WITH (FORCE)"
"$PG/createdb" -h /tmp -p 5432 -U postgres -O realestate realestate
# pgvector, which only a superuser may enable; backups older than migration 012 do not have it yet.
"$PG/psql" -h /tmp -p 5432 -U postgres -d realestate -q -c "CREATE EXTENSION IF NOT EXISTS vector"
"$PG/pg_restore" -h /tmp -p 5432 -U postgres -d realestate --exit-on-error "$dir/realestate.dump"
uv run alembic upgrade head >/dev/null 2>&1  # an older backup gets the columns added since

rm -rf src/app/web/photos .cache/photo_features
cp -Rp "$dir/photos" src/app/web/photos
if [ -d "$dir/photo_features" ]; then mkdir -p .cache && cp -Rp "$dir/photo_features" .cache/photo_features; fi

echo "Restored $dir ($(cat "$dir/CONTENTS.txt" 2>/dev/null || echo "contents unknown")). Start with scripts/start_demo.sh"
