# PostgreSQL operations (plan items P1.1, P1.4 and P1.11)

| File | Purpose |
|---|---|
| `roles.sql` | creates the four least-privilege roles (migrator, app, worker, audit reader); run once per server |
| `backup.sh` | logical backup (`pg_dump`, custom format) with checksum, retention and an optional upload hook |
| `restore-drill.sh` | backs up, restores into a scratch database, compares every table, runs the audit-chain verification |

Order for a new environment: create the database, run `roles.sql`, run `jeevora-migrate` as `jeevora_migrator`
(it migrates and applies the table grants), start the API as `jeevora_app` and the worker as `jeevora_worker`.

* **Backups.** Production relies on the managed server's automated backups with point-in-time restore
  (`infra/azure/postgres-flexible.bicep`: 35 days, geo-redundant). `backup.sh` adds an independent logical copy; run
  it as the schema owner, because the application roles cannot read other organisations' rows under row-level
  security (a dump as `jeevora_app` fails loudly instead of being incomplete).
* **Restore drill.** `just db-restore-drill` (see the justfile). The result of the first run is in
  [docs/RESTORE_DRILL.md](../../docs/RESTORE_DRILL.md). Repeat after every schema-handling change and at least quarterly.
* **Audit trail.** `jeevora-audit-verify` re-computes every organisation's hash chain; the worker does it hourly and
  logs `AUDIT_CHAIN_BROKEN` at CRITICAL on a mismatch.
