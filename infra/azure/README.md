# Azure deployment checklist (plan items P1.5, P1.6, P1.11)

The two Bicep files compile (`az bicep build`) but have never been deployed. Work through this in order, in a test
resource group first. Send back anything that fails (without secrets) and the dates for `docs/RESTORE_DRILL.md`.

| File | Creates |
|---|---|
| `postgres-flexible.bicep` | PostgreSQL 16 flexible server: private access only, TLS 1.2, 35-day point-in-time restore, geo-redundant backups, zone-redundant HA, database `jeevora` |
| `frontdoor-waf.bicep` | Front Door WAF policy: rate limits (600/min per address for `/api/`, 60/min for the AI endpoints), managed rule set, bot protection |

## 1. Network and database

1. Create a resource group, a virtual network, a subnet **delegated to `Microsoft.DBforPostgreSQL/flexibleServers`**
   and a private DNS zone (`privatelink.postgres.database.azure.com`) linked to the network.
2. Preview, then deploy (the password comes from the prompt, never from a file):
   ```
   az deployment group what-if -g <rg> -f infra/azure/postgres-flexible.bicep \
     -p serverName=<unique-name> delegatedSubnetId=<subnet id> privateDnsZoneId=<zone id>
   az deployment group create  -g <rg> -f infra/azure/postgres-flexible.bicep \
     -p serverName=<unique-name> delegatedSubnetId=<subnet id> privateDnsZoneId=<zone id>
   ```
   Enter `administratorPassword` when prompted. For a throwaway test set `highAvailabilityMode=Disabled` and
   `geoRedundantBackup=Disabled`.
3. From a machine inside the network (jump host or container) create the four roles. Generate each password
   (`openssl rand -base64 32`) and keep them for the Key Vault step:
   ```
   psql "host=<fqdn> dbname=jeevora user=jeevora_admin sslmode=require" -v db=jeevora \
     -v migrator_password="$MIGRATOR_PW" -v app_password="$APP_PW" \
     -v worker_password="$WORKER_PW" -v audit_reader_password="$AUDIT_READER_PW" \
     -f infra/postgres/roles.sql
   ```
   If `ALTER DATABASE ... OWNER` is refused, grant the administrator membership of `jeevora_migrator` first
   (`GRANT jeevora_migrator TO jeevora_admin;`) and re-run.

## 2. Key Vault and managed identity

1. Create a Key Vault with **RBAC authorisation** and public access limited to your network.
2. Store four secrets with these names (they are the defaults in `docker-compose.prod.yml`):
   - `jeevora-app-database-url`: `postgresql+psycopg://jeevora_app:<APP_PW>@<fqdn>:5432/jeevora?sslmode=require`
   - `jeevora-worker-database-url`: the same with `jeevora_worker`
   - `jeevora-migrate-database-url`: the same with `jeevora_migrator`
   - `jeevora-audit-chain-key`: `openssl rand -base64 48`. **Back this key up separately**: without it a restored audit
     chain cannot be verified.
3. Give the workload a managed identity (one per service is better: API, worker, migration job) and assign it
   **Key Vault Secrets User**, scoped to just the secrets that service needs (API: app URL and audit key; worker:
   worker URL and audit key; migrate: migrate URL).
4. Put `JEEVORA_KEYVAULT_URL=https://<vault>.vault.azure.net` in the production environment, and `AZURE_CLIENT_ID` (the
   identity's client id) for any service with more than one identity available. There must be **no**
   `JEEVORA_DATABASE_URL` or `JEEVORA_AUDIT_CHAIN_KEY` variable anywhere.
5. On the host run `just prod-config`: it must print `configuration OK`. Set a plain `JEEVORA_DATABASE_URL` once to
   confirm it now refuses to start, then remove it.

## 3. Release

1. `just prod-migrate`: migrates as `jeevora_migrator` and logs `Database grants applied for roles: jeevora_app,
   jeevora_audit_reader, jeevora_worker`. It fails if a role is missing.
2. `just prod-deploy <host>`. The API and worker refuse to start if their role could bypass row-level security.
3. Check with `just prod-check <host>`; the worker log shows `AUDIT_CHAIN_OK` for every organisation and never
   `AUDIT_CHAIN_BROKEN`. Set up an alert on `AUDIT_CHAIN_BROKEN` (CRITICAL) in your log service.

## 4. Front Door and WAF

1. Create a Front Door **Premium** profile with the web container as origin (the managed rule set needs Premium).
2. Deploy the policy in **Detection** mode first and watch the logs for false positives against real traffic:
   ```
   az deployment group create -g <rg> -f infra/azure/frontdoor-waf.bicep -p mode=Detection
   ```
3. Associate the policy with the profile's security policy (your domain, path `/*`), then re-deploy with
   `mode=Prevention`.
4. Check the limit: 700 quick requests to `/api/v1/me` from one address must start returning `429`.

## 5. Backups and the production restore drill

1. In the portal confirm point-in-time restore shows the 35-day window and geo-redundancy is on.
2. Restore the server to a point in time into a new scratch server (portal or `az postgres flexible-server restore`).
3. Against the scratch server run
   `PGHOST=<scratch fqdn> PGUSER=jeevora_admin PGSSLMODE=require SOURCE_DB=jeevora just db-restore-drill`
   (see the header of `infra/postgres/restore-drill.sh` for `VERIFY_CMD`), or at least
   `JEEVORA_DATABASE_URL=<scratch url> just audit-verify`. The chain must verify.
4. Record the date, data volume, restore time and result in the table at the end of `docs/RESTORE_DRILL.md`, then
   delete the scratch server.
