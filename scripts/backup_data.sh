#!/usr/bin/env bash
# Saves the whole database and the listing photos to backups/<date>[-name]/. Come back to it with restore_data.sh.
#   scripts/backup_data.sh demo
set -euo pipefail
cd "$(dirname "$0")/.."

PG=/opt/homebrew/opt/postgresql@17/bin
url=$(grep '^DATABASE_URL=' .env | cut -d= -f2- | sed 's/+asyncpg//')
dir="backups/$(date +%Y-%m-%d_%H%M%S)${1:+-$1}"
mkdir -p "$dir"

"$PG/pg_dump" "$url" --format=custom --file="$dir/realestate.dump"
cp -Rp src/app/web/photos "$dir/photos"
if [ -d .cache/photo_features ]; then cp -Rp .cache/photo_features "$dir/photo_features"; fi

listings=$("$PG/psql" "$url" -At -c "SELECT count(*) FROM properties")
leads=$("$PG/psql" "$url" -At -c "SELECT count(*) FROM leads")
photos=$(find "$dir/photos" -type f ! -name '.*' | wc -l | tr -d ' ')
echo "$listings listings, $leads leads, $photos photo files" > "$dir/CONTENTS.txt"
echo "Saved to $dir ($(cat "$dir/CONTENTS.txt"))"
