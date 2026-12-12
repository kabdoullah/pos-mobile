#!/usr/bin/env bash
# Réconciliation horaire des formules (phase 7b, TD-3, voir docs/runbook.md) :
# lancée par le cron du compte deploy, dans le conteneur API de l'environnement.
# Usage : scripts/reconcile-plans.sh [prod|staging]
set -euo pipefail

env="${1:-prod}"
cd "$(dirname "$0")/.."
if [ "$env" = "staging" ]; then
    compose=(docker compose -f docker-compose.yml -f docker-compose.staging.yml --env-file .env.staging)
else
    compose=(docker compose)
fi

if "${compose[@]}" exec -T api python -m app.jobs.reconcile_plans; then
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) reconcile-plans $env OK"
else
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) reconcile-plans $env ÉCHEC" >&2
    exit 1
fi
