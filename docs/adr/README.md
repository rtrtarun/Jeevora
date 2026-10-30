# Architecture decision records

Short records of decisions that are costly to reverse. Format: context, decision, consequences. A new decision gets the
next number; a reversed one is marked *Superseded by* and kept. The wider decision log is in
[../Jeevora_Architecture_and_Delivery.md](../Jeevora_Architecture_and_Delivery.md) section 10.

| ADR | Decision | Status |
|---|---|---|
| [0001](0001-tenant-isolation-with-row-level-security.md) | Tenant isolation: application scoping plus PostgreSQL row-level security | Accepted |
| [0002](0002-audit-hash-chain-sealed-at-commit.md) | Tamper-evident audit: per-organisation HMAC hash chain sealed at commit | Accepted |
| [0003](0003-least-privilege-database-roles.md) | Four database roles; the application never owns tables | Accepted |
| [0004](0004-secrets-from-key-vault-without-an-sdk.md) | Secrets from Key Vault through the managed identity, no SDK | Accepted |
| [0005](0005-layered-rate-limits.md) | Rate limits in three layers with per-identity budgets in the API | Accepted |
| [0006](0006-log-redaction-allowlist-and-patterns.md) | Log and trace redaction: allowlist first, patterns second | Accepted |
| [0007](0007-test-the-suite-on-postgresql-as-the-restricted-role.md) | The whole test suite also runs on PostgreSQL as the restricted role | Accepted |
