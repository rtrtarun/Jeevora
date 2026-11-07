#!/usr/bin/env bash
# Deploys one image tag on a host that has .env.production (plan item P2.8): validate the configuration, apply the
# backward-compatible migrations, start the new release, smoke-test it, and roll back to the previously deployed tag
# when the smoke test fails. Run from the repository root:  scripts/deploy.sh <tag> <public host name>
set -euo pipefail

tag="${1:?usage: deploy.sh <tag> <public host name>}"
host="${2:?usage: deploy.sh <tag> <public host name>}"
state="${DEPLOY_STATE_FILE:-.deployed-tag}"

[[ "$tag" =~ ^[A-Za-z0-9._-]{1,64}$ ]] || { echo "refusing tag '$tag': letters, digits, . _ - only" >&2; exit 2; }
[[ "$host" =~ ^[A-Za-z0-9.-]{1,253}$ ]] || { echo "refusing host name '$host'" >&2; exit 2; }

previous="$(cat "$state" 2>/dev/null || true)"
export TAG="$tag"

# prod-deploy = configuration check, migrations, start, wait until healthy, smoke test (liveness, readiness, auth).
if just prod-deploy "$host"; then
  echo "$tag" > "$state"
  echo "deployed $tag"
  exit 0
fi

echo "deploy of $tag failed" >&2
if [[ -n "$previous" && "$previous" != "$tag" ]]; then
  echo "rolling back to $previous" >&2
  if just prod-rollback "$previous" "$host"; then
    echo "rolled back to $previous" >&2
  else
    echo "ROLLBACK ALSO FAILED: manual intervention needed" >&2
    exit 3
  fi
else
  echo "no previous release recorded; nothing to roll back to" >&2
fi
exit 1
