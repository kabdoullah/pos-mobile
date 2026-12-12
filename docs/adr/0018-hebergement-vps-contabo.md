# ADR-0018 : Hébergement sur un VPS Contabo avec PostgreSQL local et DuckDNS

## Statut

Accepté — 27 novembre 2026, révisé le 30 novembre 2026 (Contabo au lieu d'OVH, avant toute mise en service)

## Contexte

La documentation visait un VPS Hetzner CPX11 (`docs/architecture.md` citait un « ADR-0006 hébergement Hetzner » qui n'a jamais été écrit : l'ADR-0006 du dépôt porte sur l'authentification). En pratique, la bêta tournait sur l'offre gratuite de Render (`pos-mobile-vkuh.onrender.com`) avec une base PostgreSQL chez Neon.

Render a suspendu le compte : l'API est hors ligne et l'app 1.4.0 du Play Store ne joint plus son serveur. Les données Neon sont des données de test, sans valeur à conserver.

Contraintes : projet solo, budget minimal, isolation des boutiques par RLS PostgreSQL ([ADR-0002](0002-multi-tenancy-rls.md)), chaque requête authentifiée ouvre une transaction avec `SET LOCAL app.current_store_id` (plusieurs allers-retours vers la base).

## Décision

- **Serveur** : VPS Contabo « Cloud VPS 4 » (8 Go RAM, 100 Go de disque), Ubuntu 24.04 LTS.
- **Stack** : Docker Compose avec `caddy` (HTTPS Let's Encrypt), `api` (image construite depuis le `Dockerfile`) et `postgres` 17 sur le même serveur. `docker-compose.yml` est la config de prod ; `docker-compose.dev.yml` ajoute le rechargement à chaud pour le dev.
- **Adresse** : sous-domaine gratuit DuckDNS (`macaisse-api.duckdns.org`), enregistrement A fixé une fois sur l'IP du VPS.
- **Rôles PostgreSQL** : `pos` (superutilisateur, propriétaire des tables) pour les migrations et sauvegardes ; `pos_app` (ni superutilisateur, ni propriétaire, sans `BYPASSRLS`) pour l'API, créé par `scripts/postgres-init/10-create-app-role.sh`. `scripts/entrypoint.sh` applique les migrations avec `MIGRATION_DATABASE_URL`. `scripts/check-db-roles.sh` vérifie ces garanties et l'isolation.
- **Déploiement** : manuel, en SSH : `git pull`, `docker compose build api`, `docker compose up -d api` ; l'image est construite sur le VPS.
- **Sauvegardes** : `pg_dump` quotidien chiffré avec la clé publique GPG du mainteneur, copie locale 7 jours et Backblaze B2 30 jours (`scripts/backup-now.sh`, `scripts/backup-daily.sh`, cron 02:00 UTC).

Procédures : [runbook](../runbook.md).

## Alternatives considérées

### Garder Neon, ne mettre que l'API sur le VPS

Pas de base à administrer ni de sauvegarde à écrire. Rejetée : chaque requête traverse Internet jusqu'à la région Neon, plusieurs fois par transaction à cause du `SET LOCAL` RLS ; l'offre gratuite met la base en veille et limite le volume.

### Image construite par GitHub Actions et publiée sur GHCR

Le VPS exécuterait exactement l'image testée en CI, avec un déploiement plus rapide. Rejetée pour l'instant : registre, token sur le VPS et étapes CI en plus, pour un seul développeur. Rien n'empêche d'y passer plus tard.

### Déploiement automatique au push sur `main`

Le plus confortable. Rejetée : clé SSH de déploiement stockée dans GitHub, et migrations appliquées en production sans sauvegarde préalable, contraire à `.claude/rules/migrations-safety.md`.

### OVH VPS-1 (première version de cette décision)

2 vCores, 4 Go RAM, 40 Go NVMe, datacenter France. Équivalent pour cette stack : la procédure ne diffère que par la première connexion (Contabo livre le VPS avec le seul compte root). Choix final du mainteneur : Contabo.

### Hetzner CPX11 (cible d'origine)

Équivalent techniquement ; choix du mainteneur.

### Nom de domaine acheté

Plus durable que DuckDNS. Reporté : DuckDNS suffit pour relancer le service sans coût.

## Conséquences

### Positives

- Base PostgreSQL locale : latence minimale, pas de mise en veille ni de quota.
- L'isolation RLS est vérifiable sur le serveur (`check-db-roles.sh`) et ne dépend plus du rôle par défaut d'un fournisseur.
- Coût fixe et prévisible, aucune dépendance à une offre gratuite.

### Négatives

- Les sauvegardes, les mises à jour du système et la surveillance sont à notre charge.
- Un seul serveur : une panne du VPS coupe le service jusqu'à restauration.
- Changer d'adresse (passer de DuckDNS à un vrai domaine) impose une nouvelle version de l'app mobile, l'URL de l'API et l'hôte de l'App Link y étant écrits en dur.

### Neutres

- La clé privée GPG du mainteneur est indispensable pour restaurer : elle doit être sauvegardée hors ligne.

## Critères qui justifieraient de revisiter cette décision

- Plusieurs développeurs, ou plus d'un déploiement par jour : passer à l'image GHCR (alternative 2).
- Plus de 500 commerçants ou CPU durablement au-dessus de 70 % : base sur un serveur dédié (voir `docs/architecture.md`).
- Achat d'un nom de domaine : à faire avant que le parc d'installations de l'app ne grossisse.
- Un deuxième projet déployé sur le même serveur (prévu par le mainteneur) : le Caddy de ce compose occupe les ports 80/443 et Postgres le port local 5432. Sortir Caddy dans un reverse proxy commun à tous les projets, et publier Postgres sur un autre port ou plus du tout.

## Amendement — 5 décembre 2026 (tâche horaire)

Deuxième tâche planifiée sur le serveur : la réconciliation des formules (ADR-0017, Business phase 7b), `scripts/reconcile-plans.sh`, toutes les heures, dans la crontab de `deploy` (sans sudo), exécutée dans le conteneur API existant par `docker compose exec`. Aucun service supplémentaire ; elle se connecte en `pos_app` comme l'API. Les sauvegardes restent dans `/etc/cron.d/pos-backup`.
