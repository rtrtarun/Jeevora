# Restore drill record

Procedure: [infra/postgres/restore-drill.sh](../infra/postgres/restore-drill.sh) (`just db-restore-drill`). It backs the
database up, restores the archive into a scratch database, compares the migration revision, the row-level-security
policy count and the row count of every table with the source, and runs `jeevora-audit-verify` against the copy.
Exit status 0 only if everything matches and the audit chain verifies.

## Drill 1: 2026-10-30, local PostgreSQL 16 (development rehearsal)

| Item | Value |
|---|---|
| Environment | throwaway `postgres:16-alpine` container (PostgreSQL 16.15), **not** the production server |
| Source | database `jeevora_live`, created by `infra/postgres/roles.sql`, migrated by `jeevora-migrate` as `jeevora_migrator`; 22 seeded synthetic cases, API and worker run as the restricted roles |
| Backup | `pg_dump --format=custom`, 162,239 bytes, taken as the schema owner; archive listed with `pg_restore --list`; SHA-256 recorded |
| Restore | into scratch database `jeevora_drill_20261030061108`, `pg_restore --no-owner --no-privileges --exit-on-error` |
| Restore time | under 1 s (1,231 rows: far too small to be a recovery-time estimate) |
| Result | **PASSED** |

Checks that passed: migration revision `0009` equal; 21 row-level-security policies equal; all 26 public tables have
equal row counts (for example `audit_event` 367, `case_event` 380, `case_record` 22, `consent` 44); the audit hash
chain of the restored copy verified (`AUDIT_CHAIN_OK`, 367 rows, head sequence 367, same head hash as the source).

Negative controls (the drill must be able to fail):

| Control | Expected | Observed |
|---|---|---|
| Backup as `jeevora_app` | refuse: row-level security would make the dump incomplete | `pg_dump: error: query would be affected by row-level security policy`, no archive written |
| Backup as `jeevora_migrator` (schema owner) | succeeds with every organisation's rows | archive written |
| Audit row edited in the source (trigger disabled by an administrator), then the drill | FAILED | `AUDIT_CHAIN_BROKEN ... first_break_seq=42 problem=row content does not match its hash`, drill exit status 1 |

Raw output of the passing run:

```
== restore drill 20261030T061108Z: jeevora_live -> jeevora_drill_20261030061108
== 1. backup
  archive /tmp/jeevora-drill/jeevora-20261030T061108Z.dump (162239 bytes)
== 2. restore into a scratch database
  restored in 0s
== 3. compare
  ok   alembic revision (0009)
  ok   row-level-security policies (21)
  ok   rows in audit_event (367)  ... (26 tables, all ok)
  1231 rows in 26 tables
== 4. verify the copy
  AUDIT_CHAIN_OK org=00000000-0000-0000-0000-000000000001 rows=367 head_seq=367 head_hash=aabf2897e0c5b4c9...
  ok   VERIFY_CMD
== PASSED: archive 162239 bytes, restore 0s, 1231 rows verified
```

## What this does not show

* It ran against a local container, not the production server. Repeat it there (with the managed server's
  point-in-time restore as well as `backup.sh`) once the environment exists, and record the date, data volume and
  restore time below. The recovery-time objective cannot be set from a 1,231-row database.
* Automated backups for production are defined in `infra/azure/postgres-flexible.bicep` (35-day point-in-time
  restore, geo-redundant). The file compiles (`az bicep build`) but has not been deployed.
* The audit key is not in the backup. Keep it in Key Vault with its own recovery: without it a restored chain cannot
  be verified.

## Drill history

| Date | Environment | Source size | Restore time | Result | Who |
|---|---|---|---|---|---|
| 2026-10-30 | local PostgreSQL 16 container | 1,231 rows, 162 KB archive | under 1 s | passed | development |
| | production | | | not yet run | |
