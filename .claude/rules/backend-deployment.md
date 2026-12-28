---
paths:
  - "Dockerfile*"
  - "docker-compose*.yml"
  - "Caddyfile"
  - "caddy/**"
  - ".github/workflows/**"
  - "scripts/**/*.sh"
  - "Makefile"
  - "app/core/{config,db}.py"
  - "app/main.py"
  - ".env.example"
  - "docs/{serveur-production,runbook}.md"
---

# Livraison et exploitation · ADR 0018

- Vérifier la cible et la procédure dans `docs/runbook.md`. L’état du VPS, ses chemins
  et son journal sont dans `docs/serveur-production.md`. Mettre les deux à jour après
  un changement de configuration serveur.
- En local, démarrer la pile sans Caddy avec
  `docker compose -f docker-compose.yml -f docker-compose.dev.yml up`.
  Compose attend `POSTGRES_PASSWORD`, `POS_APP_PASSWORD` et `API_DOMAIN`.
- PR vers `develop`, puis déploiement automatique en staging après CI verte
  (`scripts/deploy-staging.sh`). Valider sur `https://macaisse-staging.duckdns.org`
  avant la PR vers `main`. Reporter les correctifs urgents de `main` vers `develop`.
- La production `https://macaisse-api.duckdns.org` est manuelle. Pour un déploiement
  autorisé, utiliser le compte `deploy` dans `~/pos-mobile`. Vérifier la sauvegarde
  `scripts/backup-now.sh` avant `git pull origin main`, puis exécuter
  `docker compose build api && docker compose up -d api`. Les migrations démarrent
  avec l’API. Vérifier le service et l’isolation avec `scripts/check-db-roles.sh`.
- `DATABASE_URL` utilise `pos_app` en staging et production. Réserver le rôle propriétaire
  à `MIGRATION_DATABASE_URL` pour les migrations. Conserver `UnsafeDbRoleError`.
  Caddy occupe 80/443 et PostgreSQL reste sur la boucle locale. Prévoir un proxy partagé
  avant d’ajouter un autre projet sur le VPS.
- Vérifier `APP_FRONTEND_URL` pour les liens envoyés par courriel et `PIN_PEPPER` pour
  les PIN. Garder une sauvegarde du pepper hors de B2. Ne jamais partager le contenu
  de `.env`, `rclone config` ou `docker compose config`. Révoquer et remplacer les secrets exposés.
- Déployer une API compatible avant le mobile. Un changement de domaine API ou App Link
  exige une nouvelle version sur les deux stores. Relever `MIN_APP_BUILD` après les deux validations.
