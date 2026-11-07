set shell := ["bash", "-euo", "pipefail", "-c"]

# Image registry prefix incl. trailing slash (e.g. "registry.example.org/jeevora/") and release tag for builds.
# Production recipes take REGISTRY/TAG from .env.production unless set in the shell.
registry := env("REGISTRY", "")
tag := env("TAG", "dev")

api_url := env("JEEVORA_URL", "http://localhost:8080")
prod := "docker compose -f docker-compose.prod.yml --env-file .env.production"

default:
    @just --list --unsorted

# ---------- development ----------

# Install backend and frontend dependencies
setup:
    cd backend && uv sync
    cd frontend && npm install

# Backend unit, integration, contract and end-to-end tests
test:
    cd backend && uv run pytest -q

# Lint and format check
lint:
    cd backend && uv run ruff check . && uv run ruff format --check .

# Static type check
typecheck:
    cd backend && uv run mypy

# Production build of the web app (type-checks too)
web-build:
    cd frontend && npm run build

# Frontend lint (ESLint with accessibility rules) and unit tests (Vitest)
web-check:
    cd frontend && npm run lint && npm test

# Everything CI runs; run before every release
ci: lint typecheck test web-check web-build

# API with reload on :8080 (SQLite, demo users, seeded data)
dev-api:
    cd backend && uv run uvicorn jeevora.main:create_app --factory --reload --port 8080

dev-web:
    cd frontend && npm run dev

# Dev OAuth2/OIDC provider on http://localhost:9000 (authorization code + PKCE, client credentials). Local only.
# Use `just dev-idp 0.0.0.0` when the API runs in Docker (`just up-oidc`); that exposes it to your network.
dev-idp host="127.0.0.1":
    cd backend && IDP_HOST={{ host }} uv run python -m tests.support.fake_idp

# Demo stack with the API in OIDC mode (run `just dev-idp 0.0.0.0` first); `just up` switches back to demo sign-in
up-oidc:
    docker compose -f docker-compose.yml -f docker-compose.oidc.yml up -d --build --wait
    @echo "Web http://localhost:5173 signs in through the dev identity provider on http://localhost:9000"

# ---------- local demo stack (PostgreSQL + API + web) ----------

up:
    docker compose up -d --build --wait
    @echo "Web http://localhost:5173  API http://localhost:8080/docs  (demo users, synthetic data only)"

down:
    docker compose down

# Also deletes the local database volume
reset:
    docker compose down -v

ps:
    docker compose ps

logs service="backend":
    docker compose logs -f --tail=100 {{service}}

# ---------- release artefacts ----------

# Build immutable, tagged images:  TAG=1.0.0 REGISTRY=registry.example.org/jeevora/ just images
images:
    docker build -t "{{ registry }}jeevora-api:{{ tag }}" backend
    docker build -t "{{ registry }}jeevora-web:{{ tag }}" frontend

# Run the full CI gate, build and push images
push: ci images
    docker push "{{ registry }}jeevora-api:{{ tag }}"
    docker push "{{ registry }}jeevora-web:{{ tag }}"

# ---------- production deployment (needs .env.production, see .env.production.example) ----------

# Validate the env file and refuse unsafe production settings, without starting anything
prod-config:
    test -f .env.production || { echo "Missing .env.production: copy .env.production.example and fill it in"; exit 1; }
    {{ prod }} config --quiet
    {{ prod }} run --rm --no-deps api python -c "from jeevora.config import Settings; Settings().validate_for_environment(); print('configuration OK')"

# Step 1: apply database migrations (backward-compatible; run before the new API rolls out)
prod-migrate: prod-config
    {{ prod }} --profile release run --rm --no-deps migrate

# Step 2: start or update API, worker and web, wait until healthy, then verify
prod-deploy host: prod-migrate
    {{ prod }} up -d --wait api worker frontend
    just prod-check {{ host }}

# Roll back to a previous image tag (migrations are forward-only; see README)
prod-rollback previous_tag host:
    TAG={{ previous_tag }} {{ prod }} up -d --wait api worker frontend
    TAG={{ previous_tag }} just prod-check {{ host }}

prod-down:
    {{ prod }} down

# ---------- checking on it ----------

# Verify a running API: liveness, readiness (DB + schema), version, auth enforced, security headers
check url=api_url host="":
    #!/usr/bin/env bash
    set -euo pipefail
    h=()
    [ -n "{{ host }}" ] && h=(-H "Host: {{ host }}")
    echo "== liveness";  curl -fsS ${h[@]+"${h[@]}"} {{ url }}/health; echo
    echo "== readiness (database reachable, schema at expected migration)"; curl -fsS ${h[@]+"${h[@]}"} {{ url }}/ready; echo
    echo "== version"; curl -fsS ${h[@]+"${h[@]}"} {{ url }}/version; echo
    echo "== unauthenticated API call must be refused"
    code=$(curl -s -o /dev/null -w '%{http_code}' ${h[@]+"${h[@]}"} {{ url }}/api/v1/cases)
    if [ "$code" = 401 ]; then echo "401 OK"; else echo "FAIL: expected 401, got $code"; exit 1; fi
    echo "== security headers"
    curl -s -D - -o /dev/null ${h[@]+"${h[@]}"} {{ url }}/health | grep -i -E 'x-content-type-options|x-frame-options|cache-control|strict-transport-security|x-correlation-id'

# Production check from the host (API is bound to loopback); host = your public host name
prod-check host:
    just check http://127.0.0.1:${API_PORT:-8080} {{ host }}
    {{ prod }} ps
    @echo "== worker"; {{ prod }} logs --tail=5 worker

# Authenticated check: TOKEN=<OIDC access token> just check-token
check-token url=api_url:
    curl -fsS -H "Authorization: Bearer ${TOKEN:?set TOKEN to an OIDC access token}" {{ url }}/api/v1/me; echo

# OAuth2 client-credentials token for a service identity, printed to stdout.
#   OIDC_TOKEN_URL=https://idp/token CLIENT_ID=... CLIENT_SECRET=... [OIDC_AUDIENCE=...] [OIDC_SCOPE=...] just token
# Auth0 needs OIDC_AUDIENCE (the API identifier). Example: TOKEN=$(just token) just check-token
token:
    #!/usr/bin/env bash
    set -euo pipefail
    : "${OIDC_TOKEN_URL:?set OIDC_TOKEN_URL}" "${CLIENT_ID:?set CLIENT_ID}" "${CLIENT_SECRET:?set CLIENT_SECRET}"
    # Credentials go through stdin so the secret never appears in the process list.
    printf 'user = "%s:%s"\n' "$CLIENT_ID" "$CLIENT_SECRET" \
      | curl -fsS -K - -X POST "$OIDC_TOKEN_URL" -d grant_type=client_credentials ${OIDC_AUDIENCE:+-d "audience=$OIDC_AUDIENCE"} ${OIDC_SCOPE:+-d "scope=$OIDC_SCOPE"} \
      | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])'

# Local demo only: sign in as a demo user and peek at the exception queue
check-demo url=api_url:
    curl -fsS -u "coordinator1:${JEEVORA_DEMO_PASSWORD:-jeevora-demo}" "{{ url }}/api/v1/cases?queue=EXCEPTION&size=3" | head -c 700; echo

prod-ps:
    {{ prod }} ps

prod-logs service="api":
    {{ prod }} logs -f --tail=100 {{ service }}

# ---------- security scans (the same tools the CI security jobs run; plan P1.8) ----------
# Python tools run through uvx and Node tools through npx, so nothing is installed globally.
# gitleaks and Trivy run from their official images and need Docker. Scan output goes to .security/.

# Known-vulnerable Python dependencies in the locked set (pip-audit)
audit-python:
    mkdir -p .security
    cd backend && uv export --frozen --no-hashes --no-emit-project > ../.security/requirements-audit.txt
    uvx pip-audit==2.10.1 -r .security/requirements-audit.txt --strict --disable-pip --no-deps

# High and critical advisories in the production Node dependencies (npm audit)
audit-node:
    cd frontend && npm audit --omit=dev --audit-level=high

# Static analysis of the backend source (bandit; medium and high severity fail)
sast:
    uvx bandit==1.9.4 --ini backend/.bandit -r backend/src -ll

# Semgrep over backend and frontend source; the excluded rules flag DDL built from constants (see ci.yml)
semgrep:
    uvx semgrep==1.* scan --config p/default --config p/typescript --config p/python --metrics=off --error --quiet \
      --exclude-rule python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text \
      --exclude-rule python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query \
      --exclude-rule python.lang.security.audit.formatted-sql-query.formatted-sql-query \
      backend/src frontend/src

# Secrets in the repository: full git history when this is a git checkout, otherwise the working tree (gitleaks)
secrets-scan:
    #!/usr/bin/env bash
    set -euo pipefail
    if [ -d .git ]; then
      docker run --rm -v "$PWD:/repo:ro" --entrypoint sh ghcr.io/gitleaks/gitleaks:v8.30.1 -c \
        'git config --global --add safe.directory /repo && gitleaks git --redact -v --exit-code 1 --config /repo/.gitleaks.toml /repo'
    else
      docker run --rm -v "$PWD:/repo:ro" ghcr.io/gitleaks/gitleaks:v8.30.1 dir --redact -v --exit-code 1 --config /repo/.gitleaks.toml /repo
    fi

# Trivy filesystem scan: dependencies and secrets (HIGH/CRITICAL with a fix fail), then Dockerfile misconfiguration (reported only)
trivy:
    docker run --rm -v "$PWD:/src:ro" -v jeevora-trivy-cache:/root/.cache aquasec/trivy:0.76.1 fs --no-progress --scanners vuln,secret --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1 --skip-dirs node_modules,.venv,.security /src
    docker run --rm -v "$PWD:/src:ro" -v jeevora-trivy-cache:/root/.cache aquasec/trivy:0.76.1 config --quiet --severity HIGH,CRITICAL --skip-dirs node_modules,.venv,.security /src

# Build the two images and scan them with Trivy (HIGH/CRITICAL with a fix fail)
trivy-images:
    #!/usr/bin/env bash
    set -euo pipefail
    docker build -t jeevora-api:scan backend
    docker build -t jeevora-web:scan frontend
    status=0
    for image in jeevora-api:scan jeevora-web:scan; do
      docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v jeevora-trivy-cache:/root/.cache aquasec/trivy:0.76.1 image --no-progress --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1 "$image" || status=1
    done
    exit $status

# CycloneDX SBOMs: backend and frontend runtime dependencies into .security/
sbom:
    mkdir -p .security
    cd backend && uv export --frozen --no-hashes --no-emit-project --no-dev > ../.security/requirements-runtime.txt
    uvx --from cyclonedx-bom==7.6.0 cyclonedx-py requirements .security/requirements-runtime.txt --of JSON -o .security/backend.cdx.json
    cd frontend && npx --yes @cyclonedx/cyclonedx-npm@6.0.1 --omit dev --output-format JSON --output-file ../.security/frontend.cdx.json
    @echo "SBOMs written to .security/backend.cdx.json and .security/frontend.cdx.json"

# Every scan above; keeps going after a failure and fails at the end if any scan did
security:
    #!/usr/bin/env bash
    set -uo pipefail
    status=0
    for recipe in audit-python audit-node sast semgrep secrets-scan trivy trivy-images sbom; do
      echo "=== just $recipe"
      just "$recipe" || { echo "!!! $recipe failed"; status=1; }
    done
    exit $status

# ---------- database, identity and audit operations (see infra/) ----------

# Backend tests on PostgreSQL as the restricted app role (throwaway container on :${PG_TEST_PORT:-55433}); RLS applies to every test
test-pg:
    #!/usr/bin/env bash
    set -euo pipefail
    port="${PG_TEST_PORT:-55433}"
    name="jeevora-pgtest-$$"
    docker run -d --rm --name "$name" -e POSTGRES_PASSWORD=pgtest -p "127.0.0.1:$port:5432" postgres:16-alpine > /dev/null
    trap 'docker stop "$name" > /dev/null' EXIT
    until docker exec "$name" pg_isready -U postgres > /dev/null 2>&1; do sleep 1; done
    cd backend && JEEVORA_TEST_POSTGRES_URL="postgresql+psycopg://postgres:pgtest@127.0.0.1:$port/postgres" uv run pytest -q

# Rollback check (plan P2.10): the previous release (newest v* tag, else HEAD~1, or REF=<git ref>) runs on the schema this
# code migrates to, and this code runs again on what it wrote. Uses a throwaway PostgreSQL container on :${PG_TEST_PORT:-55434}.
rollback-check:
    #!/usr/bin/env bash
    set -euo pipefail
    port="${PG_TEST_PORT:-55434}"
    name="jeevora-rbcheck-$$"
    docker run -d --rm --name "$name" -e POSTGRES_PASSWORD=pgtest -p "127.0.0.1:$port:5432" postgres:16-alpine > /dev/null
    trap 'docker stop "$name" > /dev/null' EXIT
    until docker exec "$name" pg_isready -U postgres > /dev/null 2>&1; do sleep 1; done
    python3 scripts/rollback_check.py --database-url "postgresql://postgres:pgtest@127.0.0.1:$port/postgres" ${REF:+--previous-ref "$REF"}

# Load baseline and restore drill (plan P2.9): USERS, DURATION (s), API_WORKERS, MODE=inline|worker-only, OUT=<json path>. Starts a throwaway
# PostgreSQL container, runs the care loop under load, runs the restore drill on the loaded data and writes docs/perf/.
load-baseline:
    #!/usr/bin/env bash
    set -euo pipefail
    port="${PG_TEST_PORT:-55455}"
    name="jeevora-load-$$"
    mode="${MODE:-inline}"
    docker run -d --rm --name "$name" -e POSTGRES_PASSWORD=pgtest -p "127.0.0.1:$port:5432" postgres:16-alpine > /dev/null
    trap 'docker stop "$name" > /dev/null' EXIT
    until docker exec "$name" pg_isready -U postgres > /dev/null 2>&1; do sleep 1; done
    extra=()
    [ "$mode" = worker-only ] && extra=(--no-inline)
    python3 scripts/load_baseline.py --database-url "postgresql://postgres:pgtest@127.0.0.1:$port/postgres" \
      --users "${USERS:-8}" --duration "${DURATION:-60}" --api-workers "${API_WORKERS:-2}" ${extra[@]+"${extra[@]}"} \
      --pg-exec "docker exec -i -u postgres $name" --out "${OUT:-docs/perf/baseline-$(date -u +%Y-%m-%d)-$mode.json}"

# Local monitoring stack (plan P2.4, P2.5): OpenTelemetry Collector on :4318 and Prometheus on :9090 with the alert rules
monitoring-up:
    docker compose -f infra/monitoring/compose.yml up -d

monitoring-down:
    docker compose -f infra/monitoring/compose.yml down

# Lint the alert rules and the collector config, and run the alert unit tests (promtool; needs Docker, no stack)
alerts-test:
    docker run --rm --entrypoint promtool -v "$PWD/infra/monitoring:/rules:ro" -w /rules prom/prometheus:v2.55.1 check rules alerts.yml
    docker run --rm --entrypoint promtool -v "$PWD/infra/monitoring:/rules:ro" -w /rules prom/prometheus:v2.55.1 test rules alerts.test.yml
    docker run --rm -v "$PWD/infra/monitoring/otel-collector.yaml:/etc/otelcol-contrib/config.yaml:ro" otel/opentelemetry-collector-contrib:0.116.1 validate --config=/etc/otelcol-contrib/config.yaml

# Live alert drill: freezes the worker, dead-letters an event and corrupts the audit chain on a throwaway stack and
# checks the matching alerts fire and clear (uses throwaway containers; PG on :${PG_TEST_PORT:-55477})
alerts-drill:
    #!/usr/bin/env bash
    set -euo pipefail
    port="${PG_TEST_PORT:-55477}"
    name="jeevora-drillpg-$$"
    docker run -d --rm --name "$name" -e POSTGRES_PASSWORD=pgtest -p "127.0.0.1:$port:5432" postgres:16-alpine > /dev/null
    trap 'docker stop "$name" > /dev/null' EXIT
    until docker exec "$name" pg_isready -U postgres > /dev/null 2>&1; do sleep 1; done
    python3 scripts/alert_drill.py --database-url "postgresql://postgres:pgtest@127.0.0.1:$port/postgres"

# Logical backup of the database named by the libpq variables (PGHOST, PGUSER, PGPASSWORD, PGDATABASE); run as the schema owner
db-backup:
    sh infra/postgres/backup.sh

# Restore drill: back up SOURCE_DB, restore into a scratch database, compare and verify the audit chain (see infra/postgres)
db-restore-drill:
    SOURCE_DB="${SOURCE_DB:?set SOURCE_DB}" sh infra/postgres/restore-drill.sh

# Recompute every organisation's audit hash chain in the database of JEEVORA_DATABASE_URL (exit 1 on a break)
audit-verify:
    cd backend && uv run jeevora-audit-verify

# Identity check against a real tenant and a deployed API (see infra/auth0/README.md for the variables)
verify-oidc:
    python3 scripts/verify_oidc.py

# Unit tests of the Auth0 Action
test-auth0-action:
    node --test infra/auth0/actions/add-jeevora-claims.test.js
