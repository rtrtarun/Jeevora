# 0004. Secrets from Key Vault through the managed identity, no SDK

Status: accepted (plan item P1.6). Decision D3 (hosting on Azure with Key Vault).

## Context
Database credentials and the audit key must not sit in deployment manifests, images or repositories (TM-08).

## Decision
Settings that are secrets (`database_url`, `worker_database_url`, `migrate_database_url`, `audit_chain_key`) can be
named in `JEEVORA_KEYVAULT_SECRETS`; the process fetches them at start-up over HTTPS with a token from the platform's
managed-identity endpoint (App Service, Container Apps, Functions or the VM endpoint). Production refuses to start
when such a setting arrives as a plain environment variable or `.env` entry, unless `JEEVORA_ALLOW_ENV_SECRETS=true`
is set explicitly for platforms that inject Key Vault references as variables. The vault URL must be a Key Vault
domain before any token is sent. Implemented with the standard library: no new dependency to audit or patch.

## Consequences
* `just prod-config` fails on a plain secret and passes when the secrets are configured for the vault.
* The identity needs only "get" on the named secrets; each service lists only what it needs.
* Rotation takes effect at the next restart; there is no refresh at run time.
* The code was tested with a simulated identity endpoint and vault, not against Azure.
