#!/bin/sh
# Logical backup of the Jeevora database (plan item P1.11). Prints the path of the archive on its last line.
#
# Connection: the standard libpq variables (PGHOST, PGPORT, PGUSER, PGPASSWORD or ~/.pgpass, PGSSLMODE) and
# PGDATABASE. Run it as the schema owner (jeevora_migrator): the application roles are restricted by row-level
# security and cannot read every organisation, so a dump taken as one of them would silently be incomplete.
#
#   BACKUP_DIR            where archives go (default ./backups)
#   BACKUP_KEEP_DAYS      local retention in days (default 14); managed point-in-time restore is the primary backup
#   BACKUP_UPLOAD_CMD     optional command run with the archive path as $1, e.g. 'azcopy copy "$1" "$DEST"'
#   PG_EXEC               optional prefix to run the PostgreSQL tools elsewhere, e.g. 'docker exec -i my-db'
#
# The archive holds every organisation's data: store it encrypted and access-controlled, like the database.
set -eu

: "${PGDATABASE:?set PGDATABASE}"
dir=${BACKUP_DIR:-./backups}
keep=${BACKUP_KEEP_DAYS:-14}
exec_prefix=${PG_EXEC:-}
stamp=$(date -u +%Y%m%dT%H%M%SZ)
out="$dir/jeevora-$stamp.dump"

mkdir -p "$dir"
umask 077
trap 'rm -f "$out.partial"' EXIT
# --no-privileges: grants are re-applied by `jeevora-migrate`, so a restore never depends on the old server's roles.
# shellcheck disable=SC2086
$exec_prefix pg_dump --format=custom --no-owner --no-privileges "$PGDATABASE" > "$out.partial"
# An archive that cannot be listed is not a backup.
# shellcheck disable=SC2086
$exec_prefix pg_restore --list < "$out.partial" > /dev/null
mv "$out.partial" "$out"
if command -v sha256sum > /dev/null 2>&1; then sha256sum "$out" > "$out.sha256"; else shasum -a 256 "$out" > "$out.sha256"; fi

if [ -n "${BACKUP_UPLOAD_CMD:-}" ]; then
  sh -c "$BACKUP_UPLOAD_CMD" sh "$out"
fi
find "$dir" -name 'jeevora-*.dump*' -mtime +"$keep" -delete
echo "$out"
