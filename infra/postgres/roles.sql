-- Least-privilege PostgreSQL roles for Jeevora (plan items P1.1 and P1.11).
--
-- Run once per server (and again to rotate passwords) by an administrator or by infrastructure code that holds
-- CREATEROLE. Passwords come from the secret store and are passed as psql variables; they are never in this file:
--
--   psql "$ADMIN_URL" -v db=jeevora \
--        -v migrator_password="$MIGRATOR_PW" -v app_password="$APP_PW" \
--        -v worker_password="$WORKER_PW" -v audit_reader_password="$AUDIT_READER_PW" \
--        -f infra/postgres/roles.sql
--
-- Afterwards `jeevora-migrate` (run as jeevora_migrator) creates the schema and applies the table grants.
--
--   jeevora_migrator       owns the schema and runs migrations; used by the release step only
--   jeevora_app            the API: reads and writes tenant data under row-level security; insert-only on history
--   jeevora_worker         the deadline, escalation and audit-verification worker: narrow write access
--   jeevora_audit_reader   read-only on the audit tables across organisations, for auditors and SIEM export
--
-- None of them is a superuser, can create roles or databases, or can bypass row-level security. The application roles
-- must NOT own tables: owners bypass the policies (the API refuses to start in production if it does).

\set ON_ERROR_STOP on

SELECT format('CREATE ROLE jeevora_migrator LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS', :'migrator_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'jeevora_migrator') \gexec
SELECT format('CREATE ROLE jeevora_app LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS', :'app_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'jeevora_app') \gexec
SELECT format('CREATE ROLE jeevora_worker LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS', :'worker_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'jeevora_worker') \gexec
SELECT format('CREATE ROLE jeevora_audit_reader LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS', :'audit_reader_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'jeevora_audit_reader') \gexec

-- Rotation: re-running with new passwords updates existing roles.
ALTER ROLE jeevora_migrator PASSWORD :'migrator_password';
ALTER ROLE jeevora_app PASSWORD :'app_password';
ALTER ROLE jeevora_worker PASSWORD :'worker_password';
ALTER ROLE jeevora_audit_reader PASSWORD :'audit_reader_password';

-- Only these roles (and the administrator) may connect, and only the migrator owns objects.
REVOKE ALL ON DATABASE :"db" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"db" TO jeevora_migrator, jeevora_app, jeevora_worker, jeevora_audit_reader;
ALTER DATABASE :"db" OWNER TO jeevora_migrator;

-- Defence in depth next to the 15 s statement timeout the application sets: a runaway query cannot hold a connection.
ALTER ROLE jeevora_app SET idle_in_transaction_session_timeout = '60s';
ALTER ROLE jeevora_worker SET idle_in_transaction_session_timeout = '60s';
ALTER ROLE jeevora_audit_reader SET statement_timeout = '60s';
