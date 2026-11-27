# Déploiement VPS OVH — plan d'implémentation

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rendre le backend déployable et opérable sur un VPS OVH (Caddy + API + Postgres 17 en Docker Compose, rôle applicatif non superutilisateur, sauvegardes chiffrées sur B2), basculer les clients sur l'adresse DuckDNS et mettre la doc à jour.

**Architecture:** `docker-compose.yml` devient la config de prod, `docker-compose.dev.yml` porte le dev. Un script d'init Postgres crée `pos_app` ; l'API s'y connecte, les migrations tournent en `pos` via `MIGRATION_DATABASE_URL`. Les sauvegardes sont des scripts shell lancés par cron sur l'hôte.

**Tech Stack:** Docker Compose, PostgreSQL 17, Caddy 2, bash, GPG, rclone (Backblaze B2), Alembic.

**Spec:** `docs/superpowers/specs/2026-11-27-deploiement-vps-ovh-design.md`

## Global Constraints

- Postgres `17`, Caddy `2`, tags fixés à la version mineure (`postgres:17.x-alpine`, `caddy:2.x-alpine` : dernière mineure publiée au moment de l'implémentation).
- Seuls 22, 80, 443 joignables depuis Internet ; `postgres` publié sur `127.0.0.1:5432` uniquement ; `api` sans port publié en prod.
- L'API se connecte en `pos_app` : `rolsuper = false`, `rolbypassrls = false`, propriétaire d'aucune table.
- Aucun secret dans le dépôt ; mots de passe générés par `openssl rand -hex 32` (hex = pas d'échappement dans les URL).
- Logs Docker : driver `json-file`, `max-size: 10m`, `max-file: "5"` sur chaque service.
- Cron de sauvegarde : `0 2 * * *` (UTC = Abidjan). Rétention locale 7 jours, B2 30 jours (règle de cycle de vie du bucket).
- `CLIENT_IP_HEADER` vide, `TRUSTED_PROXY_COUNT=1` derrière Caddy.
- Pas de `docker-compose.override.yml`.
- Commits sans trailer `Co-Authored-By`. `make format && make lint` avant chaque commit touchant du Python.
- Shell : `#!/usr/bin/env bash` + `set -euo pipefail`, aucun secret affiché dans la sortie.

## Review Focus

1. **Volume Postgres local déjà existant** : le script d'init ne tourne pas, `make test` doit continuer à passer → Task 3 step 6.
2. **Table créée par une migration après la création de `pos_app`** : accessible sans GRANT manuel (default privileges) → `check-db-roles.sh` lancé après `alembic upgrade head` (Task 1 step 4).
3. **Script d'init relancé à la main** (restauration, volume préexistant) : idempotent → Task 1 step 5.
4. **Échec du chiffrement ou de l'envoi vers B2** : code de sortie non nul, aucun dump en clair ni fichier partiel laissé → Task 4 step 4.
5. **Certificat HTTPS non obtenu** (DuckDNS pas encore pointé, port 80 fermé) : symptôme et correctif dans le runbook → Task 5 step 2.

---

### Task 0: Préparer la branche

Prérequis du mainteneur : `feat/subscriptions` fusionnée dans `main`.

- [ ] **Step 1:** `git switch main && git pull && git switch -c feat/deploy-vps`
- [ ] **Step 2:** Vérifier que `git log --oneline -5` contient la fusion des abonnements et le commit du design (`docs(deploy): design du déploiement sur VPS OVH`).

---

### Task 1: Rôle applicatif PostgreSQL et script de vérification

**Files:**
- Create: `scripts/postgres-init/10-create-app-role.sh`
- Create: `scripts/check-db-roles.sh`

**Interfaces:**
- Produces:
  - `10-create-app-role.sh` : lit `POSTGRES_USER`, `POSTGRES_DB`, `POS_APP_PASSWORD` ; idempotent. Crée ou met à jour `pos_app` (`LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS`, mot de passe = `POS_APP_PASSWORD`), puis `GRANT CONNECT ON DATABASE`, `GRANT USAGE ON SCHEMA public`, `GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public`, `GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public`, et les `ALTER DEFAULT PRIVILEGES FOR ROLE "$POSTGRES_USER" IN SCHEMA public` équivalents (tables + séquences). Rejouable à la main : `docker compose exec postgres bash /docker-entrypoint-initdb.d/10-create-app-role.sh`.
  - `check-db-roles.sh [args docker compose…]` : lance ses requêtes via `docker compose "$@" exec -T postgres psql -U pos -d pos -v ON_ERROR_STOP=1`, sort en code 1 au premier échec avec `FAIL: <raison>`, affiche `OK` sinon.

- [ ] **Step 1: Écrire `check-db-roles.sh`** — c'est le test de la tâche. Assertions :
  - `SELECT NOT (rolsuper OR rolbypassrls) FROM pg_roles WHERE rolname='pos_app'` = `t` (aucune ligne → `FAIL: role pos_app absent`).
  - `SELECT count(*) FROM pg_tables WHERE schemaname='public' AND tableowner='pos_app'` = `0`.
  - Pour chaque table `public` avec `relrowsecurity` : `has_table_privilege('pos_app', <table>, 'SELECT,INSERT,UPDATE,DELETE')` vrai.
  - Isolation, dans `BEGIN … ROLLBACK` : en `pos`, insérer deux `stores` minimaux (colonnes NOT NULL à lire dans `alembic/versions/0001_initial_schema.py` et les migrations suivantes) ; `SET LOCAL ROLE pos_app` ; `SET LOCAL app.current_store_id = '<id A>'` ; `SELECT count(*) FROM stores` = `1`.
- [ ] **Step 2: Le voir échouer.** Fichier jetable `<scratchpad>/rolecheck.yml` : un service `postgres` (`postgres:17-alpine`, `POSTGRES_USER=pos`, `POSTGRES_DB=pos`, `POSTGRES_PASSWORD=x`, `POS_APP_PASSWORD=y`, montage `<repo>/scripts/postgres-init:/docker-entrypoint-initdb.d:ro`, port `127.0.0.1:5433:5432`). Avant d'écrire le script d'init :
  ```bash
  docker compose -f <scratchpad>/rolecheck.yml -p pos-rolecheck up -d --wait
  DATABASE_URL=postgresql+asyncpg://pos:x@localhost:5433/pos uv run alembic upgrade head
  scripts/check-db-roles.sh -f <scratchpad>/rolecheck.yml -p pos-rolecheck
  ```
  Expected: `FAIL: role pos_app absent`, code 1. Puis `docker compose -f <scratchpad>/rolecheck.yml -p pos-rolecheck down -v`.
- [ ] **Step 3: Écrire `10-create-app-role.sh`** selon l'interface. Mot de passe passé à `psql` par `-v app_password="$POS_APP_PASSWORD"` et utilisé en `:'app_password'`, jamais affiché. `chmod +x`.
- [ ] **Step 4: Le voir passer.** Rejouer step 2 sur un volume neuf → `OK`.
- [ ] **Step 5: Idempotence.** `docker compose -f <scratchpad>/rolecheck.yml -p pos-rolecheck exec postgres bash /docker-entrypoint-initdb.d/10-create-app-role.sh`, deux fois → code 0 ; `check-db-roles.sh …` → `OK`. Puis `down -v`.
- [ ] **Step 6: Commit** `feat(deploy): rôle applicatif pos_app non superutilisateur`

---

### Task 2: Migrations avec un rôle distinct dans l'entrypoint

**Files:**
- Modify: `scripts/entrypoint.sh`

**Interfaces:**
- Produces: `MIGRATION_DATABASE_URL` (optionnelle). Définie → `alembic upgrade head` tourne avec `DATABASE_URL="$MIGRATION_DATABASE_URL"` ; absente → comportement actuel. uvicorn démarre toujours avec la `DATABASE_URL` d'origine.

- [ ] **Step 1:** Modifier `entrypoint.sh` (`#!/usr/bin/env bash`, `set -euo pipefail`, `${MIGRATION_DATABASE_URL:-}`).
- [ ] **Step 2:** Vérification en Task 3 step 4 (migrations en `pos`, API connectée en `pos_app`).
- [ ] **Step 3: Commit** `feat(deploy): migrations avec MIGRATION_DATABASE_URL`

---

### Task 3: Compose prod/dev, Caddy et `.env.example`

**Files:**
- Modify: `docker-compose.yml`
- Create: `docker-compose.dev.yml`
- Modify: `Caddyfile`
- Create: `.env.example`
- Modify (non versionné) : `.env` local, ajouter `POSTGRES_PASSWORD=pos_local` et `POS_APP_PASSWORD=pos_app_local`

**Interfaces:**
- Consumes: Task 1 (`scripts/postgres-init/`), Task 2 (`MIGRATION_DATABASE_URL`).
- Produces: variables lues par Compose depuis `.env` : `POSTGRES_PASSWORD` et `POS_APP_PASSWORD` (`${…:?}`), `API_DOMAIN` (`${API_DOMAIN:?}`) ; `API_ENV_FILE` (optionnel, défaut `.env`, fichier d'env de l'API — à exporter pour toutes les commandes `pos-vpscheck` des Tasks 3 et 4). `docker compose up -d` démarre `postgres`, `api`, `caddy`.

- [ ] **Step 1: Réécrire `docker-compose.yml`** (spec, « Fichiers Compose ») :
  - `postgres` : `POSTGRES_USER: pos`, `POSTGRES_DB: pos`, `POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?}`, `POS_APP_PASSWORD: ${POS_APP_PASSWORD:?}`, montage `./scripts/postgres-init:/docker-entrypoint-initdb.d:ro`, port `127.0.0.1:5432:5432`, healthcheck existant.
  - `api` : build existant, `env_file: .env`, sans `command`, `volumes` ni `ports`, `depends_on: postgres: service_healthy`.
  - `caddy` : sans `profiles`, `environment: API_DOMAIN: ${API_DOMAIN:?}`, `depends_on: api: service_healthy`.
  - `logging` commun via une ancre `x-logging`.
- [ ] **Step 2: `docker-compose.dev.yml`** : `api` avec `command: ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"]`, `volumes: ["./app:/app/app"]`, `ports: ["127.0.0.1:8000:8000"]` ; `caddy` avec `profiles: ["production"]`.
- [ ] **Step 3: `Caddyfile`** : hôte `{$API_DOMAIN}`, retirer le commentaire « Remplacer api.pos-mobile-ci.com » ; garder `reverse_proxy api:8000`, en-têtes et logs.
- [ ] **Step 4: Stack prod en local.** Arrêter le Postgres de dev (`docker compose stop postgres`). `<scratchpad>/vps.env` = `.env.example` rempli de valeurs de test : `API_DOMAIN=localhost`, `ENVIRONMENT=production`, `DATABASE_URL=postgresql+asyncpg://pos_app:<POS_APP_PASSWORD>@postgres:5432/pos`, `MIGRATION_DATABASE_URL=postgresql+asyncpg://pos:<POSTGRES_PASSWORD>@postgres:5432/pos`, secrets JWT de test.
  ```bash
  docker compose config --quiet
  docker compose -f docker-compose.yml -f docker-compose.dev.yml config --quiet
  API_ENV_FILE=<scratchpad>/vps.env docker compose -p pos-vpscheck --env-file <scratchpad>/vps.env up -d --build --wait
  ```
  Pour cela, `api` déclare `env_file: ${API_ENV_FILE:-.env}` (sur le VPS, `.env` par défaut). Expected :
  - `curl -sk https://localhost/health` → réponse 200 de `/health`
  - `docker compose -p pos-vpscheck ps` : 3 services sains, aucun port publié pour `api`
  - `docker compose -p pos-vpscheck logs api` : migrations appliquées, aucune erreur `permission denied`
  - `scripts/check-db-roles.sh -p pos-vpscheck --env-file <scratchpad>/vps.env` → `OK`
  - `SELECT DISTINCT usename FROM pg_stat_activity WHERE datname='pos' AND backend_type='client backend' AND usename <> 'pos'` → `pos_app`
  - `POST /api/v1/auth/register` via `curl -sk` → 201 (écriture réelle sous `pos_app`)

  Puis `docker compose -p pos-vpscheck --env-file <scratchpad>/vps.env down -v`.
- [ ] **Step 5: `.env.example`** : toutes les variables de `app/core/config.py` (majuscules, valeurs vides ou exemples non secrets, commentaires courts), plus `POSTGRES_PASSWORD`, `POS_APP_PASSWORD`, `MIGRATION_DATABASE_URL`, `API_DOMAIN`, `BACKUP_GPG_RECIPIENT`, `BACKUP_RCLONE_DEST`, `BACKUP_DIR` (Task 4). `ENVIRONMENT=production`, `CLIENT_IP_HEADER=`, `TRUSTED_PROXY_COUNT=1`. Indiquer `openssl rand -hex 32` pour chaque secret.
- [ ] **Step 6: Non-régression locale.** `docker compose up -d postgres` (volume de dev existant) puis `make test` → tous les tests passent ; `make lint`.
- [ ] **Step 7: Commit** `feat(deploy): compose de prod, compose de dev et .env.example`

---

### Task 4: Sauvegardes chiffrées

**Files:**
- Create: `scripts/backup-now.sh`
- Create: `scripts/backup-daily.sh`

**Interfaces:**
- Consumes: depuis l'environnement ou `.env` du dépôt : `BACKUP_GPG_RECIPIENT` (clé publique importée sur le VPS), `BACKUP_RCLONE_DEST` (ex. `b2:pos-backups`), `BACKUP_DIR` (défaut `$HOME/backups`). Arguments supplémentaires transmis à `docker compose` via `COMPOSE_ARGS` (pour le test local).
- Produces:
  - `backup-now.sh [manual|daily]` (défaut `manual`) : `docker compose exec -T postgres pg_dump -U pos -Fc pos | gpg --encrypt --recipient "$BACKUP_GPG_RECIPIENT" --trust-model always` → `"$BACKUP_DIR/<type>/pos-<YYYY-MM-DDTHHMMSSZ>.dump.gpg"`, puis `rclone copy` du fichier vers `"$BACKUP_RCLONE_DEST/<type>/"`. Écrit dans `<nom>.partial`, renommé seulement si le pipeline réussit, supprimé sinon (`trap`). Affiche le chemin final.
  - `backup-daily.sh` : `backup-now.sh daily`, puis supprime `"$BACKUP_DIR/daily/"*.dump.gpg` de plus de 7 jours (`find -mtime +7 -delete`).

- [ ] **Step 1: Environnement de test** dans le scratchpad : `GNUPGHOME` temporaire avec une clé de test sans phrase de passe, `BACKUP_RCLONE_DEST=<scratchpad>/b2-fake` (rclone accepte un chemin local), `BACKUP_DIR=<scratchpad>/backups`, stack `pos-vpscheck` de Task 3 relancée. Si `gpg` ou `rclone` manquent localement, demander au mainteneur avant d'installer quoi que ce soit.
- [ ] **Step 2: Écrire les deux scripts.**
- [ ] **Step 3: Aller-retour.** `scripts/backup-now.sh` → code 0 ; fichier présent dans `BACKUP_DIR/manual/` et `b2-fake/manual/` ; `gpg --decrypt <fichier> | docker compose -p pos-vpscheck exec -T postgres pg_restore --list` contient `TABLE public stores` et `TABLE public sales`.
- [ ] **Step 4: Échecs.** `BACKUP_RCLONE_DEST=/chemin/inexistant/interdit` → code non nul. `BACKUP_GPG_RECIPIENT=inconnu@example.invalid` → code non nul, aucun `*.dump` ni `*.partial` dans `BACKUP_DIR`.
- [ ] **Step 5: Rétention.** Créer `BACKUP_DIR/daily/old.dump.gpg` daté de 8 jours (`touch -t`), lancer `backup-daily.sh` → `old.dump.gpg` supprimé, nouveau fichier présent.
- [ ] **Step 6:** `docker compose -p pos-vpscheck --env-file <scratchpad>/vps.env down -v`.
- [ ] **Step 7: Commit** `feat(deploy): sauvegardes pg_dump chiffrées vers B2`

---

### Task 5: Documentation

**Files:**
- Create: `docs/adr/0018-hebergement-vps-ovh.md` (depuis `docs/adr/_template.md`) et sa ligne dans `docs/adr/README.md`
- Modify: `docs/runbook.md`, `docs/architecture.md`, `README.md`, `CLAUDE.md`, `docs/api.md` (paragraphe `CLIENT_IP_HEADER`), `app/core/config.py` (commentaire rate limiting mentionnant Render, rien d'autre)

- [ ] **Step 1: ADR-0018.** Contexte (suspension Render, base Neon de test, cible Hetzner jamais déployée, ADR-0006 cité mais absent). Décision (OVH VPS-1, Postgres 17 local, DuckDNS, build sur le VPS, rôle `pos_app`). Alternatives écartées (garder Neon ; GHCR ; déploiement auto) avec leurs raisons. Conséquences (sauvegardes à notre charge ; changer d'adresse = nouvelle version de l'app).
- [ ] **Step 2: `docs/runbook.md`.**
  - Setup initial : OVH Ubuntu 24.04, utilisateur `pos`, SSH par clé, `ufw` 22/80/443, `unattended-upgrades`, Docker, DuckDNS (enregistrement A = IP du VPS), clone dans `~/pos-mobile`, `.env` depuis `.env.example`, `docker compose up -d`, `scripts/check-db-roles.sh`, `curl https://<sous-domaine>.duckdns.org/health`.
  - Sauvegardes : installation `gpg` + `rclone`, import de la clé publique, `rclone config` B2, règle de cycle de vie 30 jours, `/etc/cron.d/pos-backup` = `0 2 * * * pos /home/pos/pos-mobile/scripts/backup-daily.sh >> /home/pos/backups/backup.log 2>&1`. Restauration : `rclone copy` → `gpg --decrypt` sur la machine du mainteneur → `pg_restore` → rejouer `10-create-app-role.sh`.
  - Déploiement : `scripts/backup-now.sh` → `git pull` → `docker compose build api` → `docker compose up -d api` → logs. Rollback : `git checkout <commit>` + rebuild ; `docker compose run --rm -e DATABASE_URL="$MIGRATION_DATABASE_URL" api alembic downgrade -1`.
  - Troubleshooting : certificat non obtenu (DuckDNS non pointé, port 80 fermé → `docker compose logs caddy`) ; `permission denied for table` (rejouer `10-create-app-role.sh`).
  - Retirer Hetzner, `~/pos-mobile-ci`, `./scripts/backup-now.sh` « à créer ».
- [ ] **Step 3: `docs/architecture.md`.** Diagramme et « Infrastructure cible » → VPS OVH VPS-1 (2 vCores, 4 Go RAM, 40 Go NVMe), PostgreSQL 17, DuckDNS ; remplacer le paragraphe Render et les liens « ADR-0006 hébergement Hetzner » par ADR-0018.
- [ ] **Step 4: `README.md`, `CLAUDE.md`, `docs/api.md`, commentaire de `config.py`.** URL de prod `https://<sous-domaine>.duckdns.org` (placeholder jusqu'à Task 6), `MIGRATION_DATABASE_URL`, `docker-compose.dev.yml`, `CLIENT_IP_HEADER` vide derrière Caddy.
- [ ] **Step 5: Vérifier.** `grep -rn -i "render\|hetzner\|0006-hebergement\|pos-mobile-ci" docs README.md CLAUDE.md app` ne renvoie plus que des mentions historiques voulues (ADR-0018, specs et plans datés). `make lint`.
- [ ] **Step 6: Commit** `docs(deploy): ADR-0018, runbook OVH et doc d'hébergement`

---

### Task 6: Mise en service sur le VPS (guidée, avec le mainteneur)

Prérequis du mainteneur : VPS acheté, sous-domaine DuckDNS créé et pointé, compte B2 + application key, paire GPG (clé publique transmise), `feat/deploy-vps` fusionnée dans `main`.

- [ ] **Step 1:** Remplacer `<sous-domaine>` dans la doc par l'adresse réelle ; commit.
- [ ] **Step 2:** Dérouler le setup initial du runbook. Expected : `https://<sous-domaine>.duckdns.org/health` → 200 ; `check-db-roles.sh` → `OK` ; `docker compose ps` → 3 services sains ; `ufw status` → 22, 80, 443 seulement.
- [ ] **Step 3:** Première sauvegarde (`backup-now.sh`), restauration testée sur la machine du mainteneur, cron installé.
- [ ] **Step 4:** UptimeRobot sur `/health`.
- [ ] **Step 5:** Corriger le runbook de tout écart constaté ; commit.

---

### Task 7: Bascule des clients

**Files (dépôt `../pos-mobile-app`, branche dédiée) :**
- Modify: `lib/main.dart:27`, `lib/main_prod.dart:25` (`apiUrl`)
- Modify: `android/app/src/main/AndroidManifest.xml:55` (`android:host`)
- Modify: `README.md`, `CLAUDE.md`, `docs/build-apk-prod.md`, `docs/flavors.md`

- [ ] **Step 1:** Remplacer `https://pos-mobile-vkuh.onrender.com` / `pos-mobile-vkuh.onrender.com` par l'adresse DuckDNS ; retirer les mentions de démarrage à froid Render dans `docs/build-apk-prod.md`.
- [ ] **Step 2:** `.env` du VPS : `ANDROID_PACKAGE_NAMES`, `ANDROID_CERT_SHA256_FINGERPRINTS` (valeurs utilisées sur Render), `APP_FRONTEND_URL`, `CORS_ORIGINS` (URL Netlify du backoffice) ; `docker compose up -d api`. Expected : `curl https://<sous-domaine>.duckdns.org/.well-known/assetlinks.json` liste les deux packages.
- [ ] **Step 3:** Dans `pos-mobile-app` : `flutter analyze` et `flutter test` → OK. Build prod sur un téléphone : inscription, vente, synchro, lien de réinitialisation qui ouvre l'app.
- [ ] **Step 4: Commit** dans `pos-mobile-app` : `chore(config): API sur le VPS OVH (DuckDNS)`. Publication Play Store et `VITE_API_URL` sur Netlify : faits par le mainteneur.
