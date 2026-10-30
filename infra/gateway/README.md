# Gateway and rate limiting (plan item P1.5)

Three layers, each with its own job:

| Layer | Where | Limit |
|---|---|---|
| Edge / WAF | `infra/azure/frontdoor-waf.bicep` | per client address: 600 requests/min for `/api/`, 60/min for the AI endpoints; managed rule set and bot protection |
| Web container | `frontend/nginx.conf` | 20 requests/s per address (burst 40), 20 concurrent connections, 1 MB bodies, 35 s timeouts |
| API | `JEEVORA_RATE_LIMIT_*` settings | per identity: users 240/min, integrations 1200/min, AI endpoints 30/min on top, 600/min per address before authentication, 20 failed sign-ins/min per address (then refused before the password is checked), 30 s request timeout, 1 MB bodies, 15 s statement timeout |

The API's budgets are per process; behind several replicas the effective limit is the budget times the replica count,
which is why the edge enforces the global ceiling. Every layer answers `429` (the API with a stable `RATE_LIMITED`
body and a `Retry-After` header). The API sees the real client address through `X-Forwarded-For`, which the web
container overwrites with the connection address so a client cannot choose its own.
