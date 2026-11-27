# Déploiement du backend sur un VPS OVH — design

Date : 2026-11-27

## Intention

Render a suspendu le compte qui hébergeait l'API (`pos-mobile-vkuh.onrender.com`) : le backend est hors ligne et l'app 1.4.0 du Play Store ne peut plus joindre son serveur. On héberge désormais le backend nous-mêmes sur un VPS OVH, avec la base PostgreSQL sur le même serveur, une adresse DuckDNS, et une documentation qui décrit ce qui tourne réellement.

## Objectifs

- L'API répond en HTTPS sur `https://<sous-domaine>.duckdns.org` (certificat Let's Encrypt géré par Caddy).
- PostgreSQL 17 tourne sur le VPS, base neuve (les données Neon sont des données de test, non reprises).
- L'isolation entre boutiques (RLS) est effective en prod : l'API se connecte avec un rôle **non superutilisateur et non propriétaire des tables**.
- Sauvegarde quotidienne chiffrée hors du serveur, plus une sauvegarde manuelle avant chaque migration ; restauration documentée et testée une fois.
- Déployer une nouvelle version = `git pull && docker compose build api && docker compose up -d api` (les migrations s'appliquent au démarrage via `entrypoint.sh`).
- L'app mobile (`pos-mobile-app`) et le backoffice (`pos-backoffice`, Netlify) pointent vers la nouvelle adresse.
- La doc (runbook, architecture, README, ADR) décrit le VPS OVH + DuckDNS, plus Hetzner ni Render.

## Non-objectifs

- Déploiement automatique depuis GitHub Actions, registre d'images (GHCR).
- Environnement de staging séparé.
- Monitoring au-delà d'UptimeRobot sur `/health` et des logs Docker.
- Nom de domaine acheté (DuckDNS pour l'instant ; un changement d'adresse plus tard impose une nouvelle version de l'app).

## Anti-objectifs (échec même si « ça marche »)

- L'API connectée en superutilisateur ou en propriétaire des tables : la RLS serait contournée sans erreur visible.
- Un secret dans le dépôt (mot de passe Postgres, clés JWT, clé Brevo, clé B2).
- PostgreSQL ou l'API joignables directement depuis Internet (seuls 22, 80, 443 ouverts).
- Une migration appliquée en prod sans sauvegarde récente.
- Le VPS qui tourne avec la config de dev (`--reload`, code monté depuis le dépôt).

## Contraintes

- VPS OVH « VPS-1 » : 2 vCores, 4 Go RAM, 40 Go NVMe, Ubuntu 26.04 LTS, datacenter France.
- DuckDNS : sous-domaine gratuit, enregistrement A fixé une fois (l'IP du VPS ne change pas, pas de client de mise à jour).
- Docker publie ses ports en contournant `ufw` : ne publier que ce qui doit l'être, et sur `127.0.0.1` sinon.
- L'image Postgres crée `POSTGRES_USER` en superutilisateur ; un superutilisateur ignore la RLS même avec `FORCE ROW LEVEL SECURITY`.
- `alembic/env.py` lit `settings.database_url` : la migration doit tourner avec un autre rôle que l'API.
- Les tests locaux (`tests/conftest.py`) se connectent en `pos` (superutilisateur) et créent `pos_app` : le workflow local `docker compose up -d postgres` + `make test` doit continuer à marcher.

## Approches considérées

1. **Build sur le VPS** (`git pull` + `docker compose build`) — **retenue**. Aucun service tiers, procédure déjà décrite dans le runbook, adaptée à un dev solo. Build de 1–2 min sur le VPS, déploiement manuel en SSH.
2. **Image construite par GitHub Actions, poussée sur GHCR, tirée par le VPS.** Image identique à celle testée en CI, déploiement plus rapide ; mais registre, token sur le VPS et CI à maintenir. Possible plus tard sans refaire le reste.
3. **Comme 2 + déploiement automatique au push sur `main`.** Le plus confortable, mais clé SSH dans GitHub et migrations appliquées sans sauvegarde préalable, contraire à `.claude/rules/migrations-safety.md`.

Base de données : Postgres sur le VPS (choisi) plutôt que garder Neon (latence Internet à chaque requête, plusieurs allers-retours par transaction à cause du `SET LOCAL` RLS, mise en veille et quotas de l'offre gratuite).

## Design

### Rôles PostgreSQL

| Rôle | Superutilisateur | Usage |
| --- | --- | --- |
| `pos` (`POSTGRES_USER`) | oui | administration, migrations Alembic, sauvegardes, propriétaire des tables |
| `pos_app` | non, `LOGIN`, non propriétaire | connexion de l'API |

- Un script d'init monté dans `/docker-entrypoint-initdb.d/` crée `pos_app` avec son mot de passe (`POS_APP_PASSWORD`), `GRANT CONNECT`, `USAGE` sur `public`, `SELECT, INSERT, UPDATE, DELETE` sur les tables, `USAGE, SELECT` sur les séquences, et `ALTER DEFAULT PRIVILEGES FOR ROLE pos` pour que les tables créées par les futures migrations soient accessibles automatiquement.
- Comportement attendu identique à Neon, où l'API se connectait avec le rôle par défaut (propriétaire des tables, non superutilisateur), soumis à la RLS grâce à `FORCE ROW LEVEL SECURITY`. `pos_app`, non propriétaire, est soumis aux mêmes politiques ; aucun chemin de code ne change.
- Le script n'est exécuté que sur un volume neuf (cas du VPS). En local, `conftest.py` continue de créer son `pos_app` dans `pos_test` ; le script doit tolérer un rôle déjà existant.
- `.env` du VPS : `DATABASE_URL` en `pos_app`, `MIGRATION_DATABASE_URL` en `pos`. `entrypoint.sh` lance `alembic upgrade head` avec `DATABASE_URL="$MIGRATION_DATABASE_URL"` si cette variable est définie (sinon comportement actuel), puis démarre uvicorn avec la `DATABASE_URL` de l'API.

### Fichiers Compose

- `docker-compose.yml` = **prod** :
  - `postgres` : `POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?}`, `POS_APP_PASSWORD` passé au script d'init, port publié uniquement sur `127.0.0.1:5432`.
  - `api` : commande de l'image (`entrypoint.sh`), sans montage du code, sans port publié (joint par Caddy sur le réseau Docker), `env_file: .env`.
  - `caddy` : plus de profil, démarre avec `docker compose up -d` ; `depends_on: api` en `service_healthy` (HEALTHCHECK déjà présent dans le `Dockerfile`).
  - rotation des logs `json-file` (`max-size: 10m`, `max-file: 5`) sur chaque service ; tags d'image fixés à la version mineure.
- `docker-compose.dev.yml` (nouveau) : `api` avec `--reload`, montage `./app`, port `127.0.0.1:8000` ; `caddy` désactivé (profil). Usage : `docker compose -f docker-compose.yml -f docker-compose.dev.yml up`. Pas de `docker-compose.override.yml` (il serait chargé aussi sur le VPS).
- Workflow local inchangé : `docker compose up -d postgres` + `make dev` / `make test` (le `.env` local reçoit `POSTGRES_PASSWORD=pos_local`).

### Caddy

- `Caddyfile` : hôte lu depuis l'environnement (`{$API_DOMAIN}`), `reverse_proxy api:8000`, en-têtes de sécurité et logs existants conservés.
- Caddy remplace `X-Forwarded-For` par l'IP du client (il ne fait pas confiance à l'en-tête entrant sans `trusted_proxies`) : `CLIENT_IP_HEADER` vide, `TRUSTED_PROXY_COUNT=1`.

### Serveur

Procédure du runbook adaptée à OVH : mise à jour, utilisateur `pos` avec clé SSH, root et mot de passe SSH désactivés, `ufw` 22/80/443, `unattended-upgrades`, Docker, clone du dépôt dans `~/pos-mobile`, `.env` rempli depuis `.env.example`.

### Base de départ

Les données Neon sont des données de test (décision du mainteneur) : **pas d'import**. La base du VPS part vide ; `entrypoint.sh` applique toutes les migrations au premier démarrage, `seed_superadmin` / `seed_platform_admin` créent les comptes d'administration depuis `.env`.

Vérifications avant la bascule de l'app : `alembic current` = head, test d'isolation RLS en `pos_app` (deux boutiques créées par l'API, aucune ne voit les lignes de l'autre).

### Code déployé

`main` après fusion de `feat/subscriptions` (les abonnements partent avec la nouvelle version de l'app). Le travail de ce design se fait sur une branche partant de `main` une fois la fusion faite.

### Sauvegardes

- `scripts/backup-now.sh` : `pg_dump -Fc` via `docker compose exec`, chiffré GPG (clé publique du mainteneur, clé privée jamais sur le VPS), envoyé sur Backblaze B2 avec `rclone`, copie locale dans `~/backups/`.
- `scripts/backup-daily.sh` : appelle la même logique, purge locale > 7 jours ; rétention B2 par règle de cycle de vie du bucket (30 jours).
- Cron quotidien à 02:00 UTC (= heure d'Abidjan) ; restauration testée une fois avant la bascule de l'app.

### Bascule des clients

- `pos-mobile-app` : `apiUrl` dans `lib/main.dart` et `lib/main_prod.dart`, `android:host` de l'App Link de réinitialisation dans `AndroidManifest.xml`, docs du dépôt ; nouvelle version publiée.
- Backend : `ANDROID_PACKAGE_NAMES` et `ANDROID_CERT_SHA256_FINGERPRINTS` dans `.env` pour servir `/.well-known/assetlinks.json` sur la nouvelle adresse ; `APP_FRONTEND_URL` et `CORS_ORIGINS` (backoffice Netlify) mis à jour.
- `pos-backoffice` : `VITE_API_URL` dans Netlify, redéploiement.

### Documentation

- Nouvel ADR `0018-hebergement-vps-ovh.md` : VPS OVH + Postgres local + DuckDNS + build sur le VPS ; remplace la cible Hetzner et l'hébergement Render de bêta. Les liens vers l'« ADR-0006 hébergement Hetzner » (inexistant) pointent vers lui.
- `docs/runbook.md` : réécrit pour OVH/DuckDNS, rôles Postgres, premier démarrage sur base neuve, sauvegardes avec les vrais scripts, déploiement et rollback avec les fichiers Compose réels.
- `docs/architecture.md` : section infrastructure (OVH, Postgres 17, DuckDNS), suppression de Render.
- `README.md` et `CLAUDE.md` : URL de prod, `MIGRATION_DATABASE_URL`, `docker-compose.dev.yml`.
- `.env.example` (référencé par le runbook mais absent) : toutes les variables de `app/core/config.py` plus `POSTGRES_PASSWORD`, `POS_APP_PASSWORD`, `MIGRATION_DATABASE_URL`, `API_DOMAIN`, sans valeurs secrètes.

## Étapes faites par le mainteneur

Acheter le VPS, créer le sous-domaine DuckDNS et l'enregistrement A, créer le compte B2 (bucket + application key), générer la paire GPG, publier la nouvelle version de l'app sur le Play Store, mettre à jour Netlify.

## Laissé à l'implémenteur

SQL exact des droits, détail des scripts de sauvegarde, versions mineures des images, ordre précis des commandes du runbook.
