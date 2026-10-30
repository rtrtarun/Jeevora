#!/bin/sh
# Restore drill (plan item P1.11): back the database up, restore the archive into a scratch database, and prove the
# copy is complete and still tamper-evident. Run it on a schedule and after any change to backup or schema handling.
#
# Connection: libpq variables as for backup.sh, for a role that may create databases (an administrator).
#
#   SOURCE_DB      database to back up and compare against (required)
#   BACKUP_DIR     archive directory (default ./backups)
#   VERIFY_CMD     optional command run with SCRATCH_DB exported, e.g. the audit-chain verification against the copy:
#                  'JEEVORA_DATABASE_URL="postgresql+psycopg://user:pw@host/$SCRATCH_DB" uv run jeevora-audit-verify'
#   KEEP_SCRATCH   set to 1 to keep the restored database for inspection
#   PG_EXEC        optional prefix to run the PostgreSQL tools elsewhere, e.g. 'docker exec -i my-db'
#
# Checks: alembic revision, row count of every public table, row-level-security policy count, and VERIFY_CMD.
# Exit status 0 only if every check passes. Prints the measured restore time (the recovery-time evidence).
set -eu

: "${SOURCE_DB:?set SOURCE_DB}"
exec_prefix=${PG_EXEC:-}
here=$(cd "$(dirname "$0")" && pwd)
stamp=$(date -u +%Y%m%dT%H%M%SZ)
SCRATCH_DB="jeevora_drill_$(date -u +%Y%m%d%H%M%S)"
export SCRATCH_DB
failures=0

q() { # q <database> <sql>
  # shellcheck disable=SC2086
  $exec_prefix psql --no-psqlrc -At -d "$1" -c "$2"
}
check() { # check <label> <expected> <actual>
  if [ "$2" = "$3" ]; then echo "  ok   $1 ($3)"; else echo "  FAIL $1: source=$2 restored=$3"; failures=$((failures + 1)); fi
}

echo "== restore drill $stamp: $SOURCE_DB -> $SCRATCH_DB"
echo "== 1. backup"
dump=$(PGDATABASE="$SOURCE_DB" sh "$here/backup.sh" | tail -n 1)
size=$(wc -c < "$dump" | tr -d ' ')
echo "  archive $dump ($size bytes)"

echo "== 2. restore into a scratch database"
start=$(date +%s)
# shellcheck disable=SC2086
$exec_prefix createdb "$SCRATCH_DB"
# shellcheck disable=SC2086
$exec_prefix pg_restore --no-owner --no-privileges --exit-on-error -d "$SCRATCH_DB" < "$dump"
elapsed=$(($(date +%s) - start))
echo "  restored in ${elapsed}s"

echo "== 3. compare"
check "alembic revision" "$(q "$SOURCE_DB" 'select version_num from alembic_version')" "$(q "$SCRATCH_DB" 'select version_num from alembic_version')"
check "row-level-security policies" \
  "$(q "$SOURCE_DB" 'select count(*) from pg_policies')" "$(q "$SCRATCH_DB" 'select count(*) from pg_policies')"
tables=$(q "$SOURCE_DB" "select tablename from pg_tables where schemaname = 'public' order by 1")
total=0
for t in $tables; do
  a=$(q "$SOURCE_DB" "select count(*) from \"$t\"")
  b=$(q "$SCRATCH_DB" "select count(*) from \"$t\"")
  check "rows in $t" "$a" "$b"
  total=$((total + b))
done
echo "  $total rows in $(echo "$tables" | wc -l | tr -d ' ') tables"

if [ -n "${VERIFY_CMD:-}" ]; then
  echo "== 4. verify the copy"
  if sh -c "$VERIFY_CMD"; then echo "  ok   VERIFY_CMD"; else echo "  FAIL VERIFY_CMD"; failures=$((failures + 1)); fi
fi

if [ "${KEEP_SCRATCH:-0}" != 1 ]; then
  # shellcheck disable=SC2086
  $exec_prefix dropdb "$SCRATCH_DB"
fi
if [ "$failures" -eq 0 ]; then
  echo "== PASSED: archive $size bytes, restore ${elapsed}s, $total rows verified"
else
  echo "== FAILED: $failures check(s) failed"
  exit 1
fi
