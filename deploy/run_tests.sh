#!/bin/sh
# End-to-end deployment test. Needs Docker with Compose. Removes only its own project.
set -eu
cd "$(dirname "$0")"
dc() { docker compose "$@"; }
client() { dc run --rm --no-deps -T client "$@"; }
trap 'dc --profile test down -v --remove-orphans >/dev/null 2>&1' EXIT

echo "== start";              dc up -d --build --wait app1 app2
echo "== limits";             client limits
echo "== app restart";        dc restart app1 app2; dc up -d --wait app1 app2; client 200
echo "== redis down (raise)"; dc stop redis; client 503
echo "== redis back";         dc start redis; sleep 3; client 200
echo "== redis down (allow)"
ON_BACKEND_ERROR=allow dc up -d --wait app1 app2; dc stop redis; client 200
dc start redis; sleep 3
for algorithm in fixed_window token_bucket; do
  echo "== limits: $algorithm"
  ALGORITHM=$algorithm dc up -d --wait --force-recreate app1 app2
  client limits $algorithm
done
echo "== full suite, Python 3.11, real Redis"; dc run --rm -T suite
echo "ALL DEPLOYMENT STEPS PASSED"
