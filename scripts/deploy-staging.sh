#!/usr/bin/env bash
# Déploie la branche develop sur le staging (VPS, projet Compose pos-staging).
#
# Lancé par le job deploy-staging de .github/workflows/backend-ci.yml, au moyen
# d'une clé SSH dont la commande forcée (~/.ssh/authorized_keys du compte
# deploy) est ce script : la clé ne peut rien lancer d'autre. Peut aussi être
# lancé à la main sur le serveur. Voir docs/runbook.md, « Staging ».
#
# Ne touche jamais à la production : uniquement ~/pos-mobile-staging et le
# projet Compose pos-staging.
set -euo pipefail

main() {
    cd "$(dirname "$(readlink -f "$0")")/.."

    # Un seul déploiement à la fois (deux pushes rapprochés sur develop).
    exec 9>/tmp/pos-staging-deploy.lock
    flock -w 900 9 || { echo "Un autre déploiement du staging est en cours." >&2; exit 1; }

    local compose=(docker compose -f docker-compose.yml -f docker-compose.staging.yml
                   --env-file .env.staging)

    # Le clone du staging ne porte aucune modification locale : il suit
    # exactement origin/develop (.env.staging est ignoré par git et conservé).
    git fetch -q origin develop
    git checkout -q develop
    git reset -q --hard origin/develop
    echo "Déploiement de $(git log --oneline -1)"

    # Migrations appliquées au démarrage de l'API (scripts/entrypoint.sh).
    "${compose[@]}" up -d --build --remove-orphans

    local status=""
    for _ in $(seq 1 60); do
        status=$(docker inspect -f '{{.State.Health.Status}}' pos-staging-api-1 2>/dev/null || true)
        [[ "$status" == "healthy" ]] && break
        sleep 3
    done
    if [[ "$status" != "healthy" ]]; then
        echo "FAIL: API de staging non saine (${status:-absente})" >&2
        "${compose[@]}" logs --tail 40 api >&2
        exit 1
    fi

    scripts/check-db-roles.sh -f docker-compose.yml -f docker-compose.staging.yml \
        --env-file .env.staging
    echo "Staging à jour : $(git log --oneline -1)"
}

# Tout le script est lu avant exécution : git reset peut le réécrire en cours
# de route sans perturber la version qui s'exécute.
main "$@"
exit
