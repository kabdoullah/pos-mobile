# Runbook opérationnel

> Procédures pour opérer le système en production. À lire à 2h du matin quand quelque chose casse.
> Dernière mise à jour : 30 novembre 2026 — version 2.2 (VPS Contabo, retours de la mise en service, voir [ADR-0018](adr/0018-hebergement-vps-contabo.md)).

Ce document liste les procédures opérationnelles courantes. Chaque procédure suit la même structure : contexte, prérequis, étapes, vérification, troubleshooting.

Dans tout le document, `<IP_VPS>` désigne l'adresse IPv4 du VPS (visible dans le panneau Contabo). L'API répond sur `macaisse-api.duckdns.org`.

L'état réel du serveur de production (comptes, chemins, réglages, journal de mise en service) est dans [serveur-production.md](serveur-production.md).

**Secrets** : ne jamais coller dans un ticket, un chat ou un assistant la sortie d'une commande qui affiche un secret (`rclone config`, `cat .env`, `docker compose config`…). Un secret affiché doit être remplacé.

## Sommaire

1. [Setup initial du serveur](#setup-initial-du-serveur)
2. [Déploiement d'une nouvelle version](#déploiement-dune-nouvelle-version)
   - [Staging](#staging)
3. [Backups et restauration](#backups-et-restauration)
4. [Monitoring et alerting](#monitoring-et-alerting)
5. [Procédures d'urgence](#procédures-durgence)
6. [Maintenance courante](#maintenance-courante)

## Setup initial du serveur

### Contexte

Préparer un VPS Contabo fraîchement livré pour héberger l'application : Caddy (HTTPS), l'API et PostgreSQL 17 en Docker Compose. À faire une seule fois.

Rôles PostgreSQL (créés automatiquement au premier démarrage par `scripts/postgres-init/10-create-app-role.sh`) :

| Rôle | Superutilisateur | Usage |
| --- | --- | --- |
| `pos` | oui | propriétaire des tables, migrations (`MIGRATION_DATABASE_URL`), sauvegardes, `psql` d'administration |
| `pos_app` | non | connexion de l'API (`DATABASE_URL`), soumis à la RLS |

**Ne jamais connecter l'API en `pos`** : un superutilisateur ignore la RLS, chaque boutique verrait les données des autres sans aucune erreur.

### Prérequis

- VPS Contabo « Cloud VPS 4 » (8 Go RAM, 100 Go de disque), image Ubuntu 24.04 LTS, mot de passe root reçu par email (et clé SSH publique si fournie à la commande)
- Clé SSH sur le poste du mainteneur (`ssh-keygen -t ed25519`, avec phrase de passe), copiée hors du poste (gestionnaire de mots de passe ou Drive ; la phrase de passe ailleurs)
- Compte DuckDNS (https://www.duckdns.org) avec un sous-domaine
- Compte Brevo avec une clé API et un expéditeur validé
- Compte Backblaze B2 avec un bucket privé `macaisse-backups` (nom unique chez B2) et une application key limitée à ce bucket
- Paire de clés GPG du mainteneur pour les sauvegardes (voir [Mise en place des sauvegardes](#mise-en-place-des-sauvegardes))

### Étapes

```bash
# 1. Première connexion : Contabo livre le VPS avec le seul compte root.
#    Sur le poste, créer la clé si besoin, puis l'installer sur le serveur
#    (demande le mot de passe root reçu par email) :
ssh-keygen -t ed25519 -C "mac-perso"  # seulement si ~/.ssh/id_ed25519 n'existe pas
ssh-copy-id root@<IP_VPS>
ssh root@<IP_VPS>                    # doit se connecter sans mot de passe
sudo apt update && sudo apt upgrade -y

# 2. Créer l'utilisateur deploy (commun à tous les projets du serveur), avec la même clé SSH
sudo adduser --disabled-password --gecos "" deploy
sudo usermod -aG sudo deploy
sudo passwd deploy                     # mot de passe pour sudo uniquement : le noter tout de suite
sudo mkdir -p /home/deploy/.ssh
sudo cp /root/.ssh/authorized_keys /home/deploy/.ssh/
sudo chown -R deploy:deploy /home/deploy/.ssh
sudo chmod 700 /home/deploy/.ssh && sudo chmod 600 /home/deploy/.ssh/authorized_keys

# 3. SSH : pas de root, pas de mot de passe. Un fichier de sshd_config.d lu en
#    premier, car l'image cloud contient 50-cloud-init.conf qui peut réactiver les
#    mots de passe (sshd garde la première valeur lue). Tester `ssh deploy@<IP_VPS>`
#    dans un autre terminal AVANT de fermer cette session.
printf 'PermitRootLogin no\nPasswordAuthentication no\n' | sudo tee /etc/ssh/sshd_config.d/00-hardening.conf
sudo sshd -t && sudo systemctl restart ssh
sudo sshd -T | grep -Ei '^(permitrootlogin|passwordauthentication)'   # doit afficher « no » deux fois

# 4. Pare-feu : 22, 80, 443 uniquement
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow OpenSSH
sudo ufw allow http
sudo ufw allow https
sudo ufw enable

# 5. Mises à jour de sécurité automatiques, et fuseau UTC (Contabo ne livre pas
#    toujours en UTC ; le cron des sauvegardes est réglé en UTC)
sudo apt install -y unattended-upgrades
sudo dpkg-reconfigure -plow unattended-upgrades   # répondre « Oui »
sudo timedatectl set-timezone Etc/UTC

# 6. Docker
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker deploy
[ -f /var/run/reboot-required ] && sudo reboot      # si l'apt upgrade l'exige
# Se reconnecter en deploy à partir d'ici : ssh deploy@<IP_VPS>
# (« Connection refused » pendant ~1 min après un reboot : SSH n'est pas encore démarré)

# 7. DuckDNS : sur https://www.duckdns.org, saisir <IP_VPS> dans le champ
#    « current ip » du sous-domaine puis « update ip ». L'IP d'un VPS ne change
#    pas : aucun client de mise à jour n'est nécessaire. Vérifier :
dig +short macaisse-api.duckdns.org                 # doit afficher <IP_VPS>

# 8. Cloner le dépôt
git clone https://github.com/kabdoullah/pos-mobile.git ~/pos-mobile
cd ~/pos-mobile

# 9. Configurer l'environnement : le modèle, puis les secrets générés sur place
#    (hexadécimal : aucun caractère à échapper dans les URL de connexion)
cp .env.example .env && chmod 600 .env
PG=$(openssl rand -hex 24); APP=$(openssl rand -hex 24)
sed -i \
  -e "s|^API_DOMAIN=.*|API_DOMAIN=macaisse-api.duckdns.org|" \
  -e "s|^APP_FRONTEND_URL=.*|APP_FRONTEND_URL=https://macaisse-api.duckdns.org|" \
  -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$PG|" \
  -e "s|^POS_APP_PASSWORD=.*|POS_APP_PASSWORD=$APP|" \
  -e "s|<POSTGRES_PASSWORD>|$PG|" \
  -e "s|<POS_APP_PASSWORD>|$APP|" \
  -e "s|^JWT_SECRET_KEY=.*|JWT_SECRET_KEY=$(openssl rand -hex 32)|" \
  -e "s|^ADMIN_JWT_SECRET=.*|ADMIN_JWT_SECRET=$(openssl rand -hex 32)|" \
  .env
unset PG APP
grep -o 'pos_app:' .env              # DATABASE_URL doit utiliser pos_app
nano .env                            # compléter le reste (ci-dessous)
```

À compléter à la main dans `.env` : `SUPERADMIN_*`, `ADMIN_EMAIL` / `ADMIN_PASSWORD`, Brevo (`BREVO_API_KEY`, `MAIL_FROM_EMAIL`, sinon `EMAIL_ENABLED=false`), `CORS_ORIGINS` (URL Netlify du backoffice), `ANDROID_CERT_SHA256_FINGERPRINTS` (Play Console → Tester et publier → Configuration → Signature de l'application → SHA-256 du certificat de la clé de signature ; format JSON obligatoire, voir ci-dessous), `SUPPORT_*`, `MIN_APP_BUILD`. Garder `CLIENT_IP_HEADER` vide et `TRUSTED_PROXY_COUNT=1` (Caddy est le seul proxy).

Les variables `ANDROID_*` sont des listes JSON : crochets **et** guillemets doubles, le tout entre apostrophes. Une valeur mal formée fait planter l'API au démarrage (`SettingsError: error parsing value for field "android_cert_sha256_fingerprints"`, API en `Restarting`, Caddy en 502) :

```
ANDROID_PACKAGE_NAMES='["ci.pos.macaisse"]'
ANDROID_CERT_SHA256_FINGERPRINTS='["89:88:ED:…:FB:12"]'
```

Après toute modification de `.env` : `docker compose up -d api`, puis vérifier `docker compose ps api` (`healthy`) et `/health`.

Reprendre des valeurs d'un ancien `.env` (export d'un autre hébergeur) : ne copier que les variables applicatives (jamais `DATABASE_URL`, les secrets JWT, `APP_FRONTEND_URL`, `CLIENT_IP_HEADER`, `TRUSTED_PROXY_COUNT`), dans un fichier `~/a-fusionner.env`, puis :

```bash
grep -E '^[A-Z_]+=' ~/a-fusionner.env | while IFS= read -r line; do
  key=${line%%=*}; sed -i "/^${key}=/d" .env; printf '%s\n' "$line" >> .env
done
shred -u ~/a-fusionner.env
```

```bash
# 10. Lancer le stack (build de l'image, migrations au démarrage de l'API)
docker compose up -d --build
docker compose ps
docker compose logs api | grep -i "upgrade\|error"

# 11. Vérifier les rôles et l'isolation entre boutiques
scripts/check-db-roles.sh            # doit afficher OK

# 12. Vérifier depuis l'extérieur
curl https://macaisse-api.duckdns.org/health
curl https://macaisse-api.duckdns.org/.well-known/assetlinks.json   # doit lister ci.pos.macaisse et l'empreinte
```

Brevo : la clé API refuse les IP inconnues. Ajouter `<IP_VPS>` sur https://app.brevo.com/security/authorised_ips (sinon chaque email échoue en 401 « unrecognised IP address »).

Puis mettre en place les sauvegardes (section [Backups et restauration](#backups-et-restauration)) avant d'ouvrir le service.

### Vérification

- `docker compose ps` : `postgres`, `api` et `caddy` en état `healthy` / `running`
- `https://macaisse-api.duckdns.org/health` répond `{"status":"ok", ...}`
- `scripts/check-db-roles.sh` affiche `OK`
- `sudo ufw status` : uniquement 22, 80, 443 ; `sudo ss -tlnp` : PostgreSQL n'écoute que sur `127.0.0.1:5432`, l'API n'est pas publiée

### Troubleshooting

- **Caddy n'obtient pas de certificat** (`docker compose logs caddy` : erreurs ACME) : `dig +short macaisse-api.duckdns.org` doit renvoyer `<IP_VPS>` (sinon corriger l'IP sur DuckDNS) et le port 80 doit être joignable depuis Internet (`sudo ufw status` ; si le pare-feu du panneau Contabo est activé, l'ouvrir sur 80/443). Caddy réessaie seul ; `docker compose restart caddy` pour forcer.
- **`docker compose` refuse de démarrer : « … manquant dans .env »** : la variable citée (`POSTGRES_PASSWORD`, `POS_APP_PASSWORD` ou `API_DOMAIN`) est absente de `.env`.
- **L'API redémarre en boucle avec `password authentication failed`** : les mots de passe de `DATABASE_URL` / `MIGRATION_DATABASE_URL` ne correspondent pas à `POS_APP_PASSWORD` / `POSTGRES_PASSWORD`. Attention : ces deux variables ne sont lues qu'à la création du volume. Pour changer un mot de passe ensuite : `docker compose exec postgres psql -U pos -c "ALTER ROLE pos_app PASSWORD '…'"`.
- **L'API redémarre en boucle avec `UnsafeDbRoleError`** : `DATABASE_URL` utilise un rôle qui contourne la RLS (superutilisateur, BYPASSRLS ou propriétaire des tables, typiquement `pos`). L'API refuse de démarrer en staging/production dans ce cas : mettre `pos_app` dans `DATABASE_URL`.
- **`permission denied for table …` dans les logs de l'API** : rejouer `docker compose exec postgres bash /docker-entrypoint-initdb.d/10-create-app-role.sh` puis `scripts/check-db-roles.sh`.
- **`docker compose` : « required variable API_DOMAIN is missing a value »** alors que les mots de passe aussi manquent : `.env` n'a pas été créé à partir de `.env.example` (fichier collé à la main, mauvais dossier). Le mettre de côté, refaire l'étape 9 et y fusionner l'ancien fichier.
- **`ssh: connect to host … port 22: Connection refused`** : le serveur redémarre (attendre une minute). Si ça dure : console VNC du panneau Contabo.
- **Mot de passe de `deploy` oublié** : se connecter en root (SSH tant que l'étape 3 n'est pas faite, sinon console VNC du panneau Contabo avec le mot de passe root) puis `passwd deploy`.
- **Logs de l'API : `verification_email_send_failed` … `401` … `unrecognised IP address`** : autoriser l'IP du VPS dans Brevo (ci-dessus). Aucun redémarrage nécessaire.
- **API en `Restarting`, Caddy renvoie 502, logs : `SettingsError: error parsing value for field "…"`** : la variable citée de `.env` est mal formée, souvent une liste `ANDROID_*` sans guillemets (`[89:88:…]` au lieu de `'["89:88:…"]'`). Corriger la ligne, puis `docker compose up -d api`.
- **`/.well-known/assetlinks.json` renvoie `[]`** : `ANDROID_CERT_SHA256_FINGERPRINTS` est vide. Le renseigner (format `'["AB:CD:…"]'`) puis `docker compose up -d api` ; sinon le lien de réinitialisation du mot de passe s'ouvre dans le navigateur au lieu de l'app.
- **Backoffice : « Invalid email or password » alors que `ADMIN_EMAIL` / `ADMIN_PASSWORD` sont dans `.env`** : l'admin n'est créé qu'au premier démarrage de l'API puis n'est jamais réécrit (log `platform_admin_already_exists`) : modifier `ADMIN_PASSWORD` ensuite n'a aucun effet. Après 5 échecs, le compte est en plus bloqué un moment (`locked_until`). Vérifier avec `docker compose exec postgres psql -U pos pos -c "SELECT email, failed_login_count, locked_until FROM platform_admins;"`, puis recréer l'admin avec les valeurs actuelles : `docker compose exec postgres psql -U pos pos -c "DELETE FROM platform_admins;"` et `docker compose up -d --force-recreate api` (le log doit afficher `platform_admin_seeded`). Le journal d'audit est conservé (lien vers l'admin mis à NULL). `SUPERADMIN_*` n'a rien à voir : c'est un compte commerçant de l'app mobile (il exige aussi `SUPERADMIN_PHONE`).
- **API renvoie 502** : `docker compose ps` et `docker compose logs api` (Caddy attend que l'API soit `healthy`).

## Déploiement d'une nouvelle version

### Contexte

Déployer une nouvelle version du code en production. Procédure manuelle : l'image est construite sur le VPS ([ADR-0018](adr/0018-hebergement-vps-contabo.md)). Les migrations Alembic s'appliquent au démarrage du conteneur `api` (`scripts/entrypoint.sh`, rôle `pos` via `MIGRATION_DATABASE_URL`).

### Prérequis

- Tests locaux passants, `main` à jour sur GitHub
- Migrations testées en `upgrade` ET `downgrade` en local

### Étapes

```bash
ssh deploy@<IP_VPS>
cd ~/pos-mobile

# 1. Sauvegarde AVANT toute mise à jour (obligatoire s'il y a une migration)
scripts/backup-now.sh

# 2. Récupérer la nouvelle version
git pull origin main

# 3. Reconstruire l'image et redémarrer l'API (les migrations passent au démarrage)
docker compose build api
docker compose up -d api

# 4. Vérifier
docker compose logs --tail 50 api
curl https://macaisse-api.duckdns.org/health
```

Si le `docker-compose.yml` a changé : `docker compose up -d` (tous les services).

Si le `Caddyfile` a changé, `docker compose up -d` ne suffit pas : le fichier est monté seul, et après un `git pull` le conteneur garde l'ancienne version (Compose ne voit aucun changement de configuration). Deux possibilités :

```bash
# Sans coupure : charger le nouveau fichier dans Caddy en cours d'exécution
docker cp Caddyfile pos-mobile-caddy-1:/tmp/Caddyfile
docker compose exec caddy caddy validate --config /tmp/Caddyfile --adapter caddyfile
docker compose exec caddy caddy reload --config /tmp/Caddyfile --adapter caddyfile

# Ou avec quelques secondes de coupure : redémarrer Caddy, qui relit ~/pos-mobile/Caddyfile
docker compose restart caddy
```

### Vérification

- `/health` répond, `docker compose ps` montre `api` en `healthy`
- Les logs ne contiennent pas d'erreurs au démarrage ni de `permission denied`
- Un compte de test peut se connecter et faire une vente

### Rollback

Si une migration a été appliquée et doit être annulée, la défaire **avec l'image actuelle** (l'ancienne version ne connaît pas cette migration) :

```bash
docker compose run --rm api sh -c 'DATABASE_URL="$MIGRATION_DATABASE_URL" alembic downgrade -1'
```

Puis revenir au code précédent :

```bash
git log --oneline -5                 # repérer le commit précédent
git checkout <SHA_VERSION_PRECEDENTE>
docker compose build api
docker compose up -d api
# Une fois corrigé sur main : git checkout main && git pull, puis déploiement normal
```

**Attention** : une migration qui supprime des données n'est pas réversible par `downgrade`. Dans ce cas, restaurer la sauvegarde faite à l'étape 1.

### Staging

Environnement de test sur le VPS, à côté de la production : projet Compose `pos-staging` (volumes, réseau et conteneurs séparés), Postgres sans port publié, API sur `127.0.0.1:8001`. URL publique **https://macaisse-staging.duckdns.org**, servie par le Caddy de production (bloc dédié du `Caddyfile`), qui transmet au relais `staging-edge` (`caddy/staging-edge.Caddyfile`), puis à l'API de staging. Seul ce relais rejoint le réseau de la production : l'API de staging n'y est jamais branchée, car son nom de service `api` la confondrait avec l'API de production. Base remplie par le seed, jamais par une sauvegarde de production (pas de données de commerçants hors de la prod). Fichier : `docker-compose.staging.yml`, en surcouche de `docker-compose.yml`.

**Mise en place (une fois)** : clone séparé `~/pos-mobile-staging`, et `.env.staging` généré sur place (jamais commité, jamais affiché) :

```bash
git clone https://github.com/kabdoullah/pos-mobile.git ~/pos-mobile-staging
cd ~/pos-mobile-staging
umask 077
PG=$(openssl rand -hex 32); APP=$(openssl rand -hex 32)
cat > .env.staging <<ENV
ENVIRONMENT=staging
API_DOMAIN=staging.invalid
POSTGRES_PASSWORD=$PG
POS_APP_PASSWORD=$APP
DATABASE_URL=postgresql+asyncpg://pos_app:$APP@postgres:5432/pos
MIGRATION_DATABASE_URL=postgresql+asyncpg://pos:$PG@postgres:5432/pos
JWT_SECRET_KEY=$(openssl rand -hex 32)
ADMIN_JWT_SECRET=$(openssl rand -hex 32)
EMAIL_ENABLED=false
APP_FRONTEND_URL=http://localhost:8001
# Caddy de production + relais staging-edge
TRUSTED_PROXY_COUNT=2
ENV
unset PG APP
```

**Déploiement automatique de `develop`** : chaque push sur `develop` (fusion d'une PR) lance la CI ; si elle passe, le job `deploy-staging` (`.github/workflows/backend-ci.yml`) se connecte en SSH avec une clé dédiée et lance `scripts/deploy-staging.sh` : remise du clone sur `origin/develop`, `up -d --build` (migrations au démarrage), attente de l'état `healthy`, `check-db-roles.sh`. Puis le job vérifie `https://macaisse-staging.duckdns.org/health`.

- Clé : environnement GitHub `staging` (secrets `STAGING_SSH_KEY` et `STAGING_SSH_KNOWN_HOSTS`), réservé à la branche `develop`. Côté serveur, ligne `github-actions-staging-deploy` de `~/.ssh/authorized_keys`, avec `restrict` et `command="/home/deploy/pos-mobile-staging/scripts/deploy-staging.sh"` : la clé ne peut lancer que ce script.
- Relancer à la main : `~/pos-mobile-staging/scripts/deploy-staging.sh` sur le serveur, ou « Re-run » du job dans GitHub Actions.
- Révoquer la clé : supprimer la ligne `github-actions-staging-deploy` de `~/.ssh/authorized_keys`, puis le secret `STAGING_SSH_KEY`.
- Le staging exécute ce qui est sur `develop` avec les droits Docker du compte `deploy` : seules des personnes de confiance doivent pouvoir pousser sur `develop`.

**Déployer une autre branche à la main et tester** (le prochain push sur `develop` remet le staging sur `develop`) :

```bash
cd ~/pos-mobile-staging
git fetch origin && git checkout <branche> && git pull
C="docker compose -f docker-compose.yml -f docker-compose.staging.yml --env-file .env.staging"
$C up -d --build                                   # migrations au démarrage de l'API
$C --profile tools run --rm tools sh -c 'uv sync --frozen --no-install-project && uv run --no-sync python scripts/seed_test_data.py'
$C --profile tools run --rm tools sh -c 'uv sync --frozen --no-install-project && uv run --no-sync pytest -q -p no:cacheprovider --no-cov'
scripts/check-db-roles.sh -f docker-compose.yml -f docker-compose.staging.yml --env-file .env.staging
curl -s http://127.0.0.1:8001/health
```

Depuis un poste : https://macaisse-staging.duckdns.org/docs, ou sans passer par Caddy : `ssh -L 8001:127.0.0.1:8001 deploy@<IP_VPS>`, puis `http://localhost:8001/docs`.

**Domaine** : sous-domaine DuckDNS `macaisse-staging`, pointé sur l'IP du VPS. Le bloc du `Caddyfile` ne prend effet qu'après un `docker compose up -d caddy` (ou `caddy reload`) dans `~/pos-mobile`. Staging arrêté : le domaine répond 502, sans effet sur la production.

**Compte du seed** : son mot de passe (`TestPassword123`) est public, dans le dépôt, et le staging est joignable depuis Internet. Après chaque seed, le remplacer par une valeur aléatoire jamais affichée, puis créer son propre compte de test depuis l'app :

```bash
docker exec -i pos-staging-api-1 python - <<'PY'
import asyncio, secrets
from sqlalchemy import text
from app.core.db import engine
from app.core.security import hash_password
async def main():
    async with engine.begin() as c:
        await c.execute(text("UPDATE users SET password_hash = :h WHERE phone_number = '+2250102030405'"),
                        {"h": hash_password(secrets.token_urlsafe(32))})
asyncio.run(main())
PY
```

**Abonnements en staging** : le numéro Wave est un réglage en base (`subscription_settings`, modifiable depuis le backoffice), pas une variable d'environnement. Sans lui, toute demande répond `SUBSCRIPTIONS_UNAVAILABLE`. Pour tester les demandes, y mettre un numéro fictif :

```bash
docker exec pos-staging-postgres-1 psql -U pos -d pos -c "INSERT INTO subscription_settings (id, wave_receiver_phone, wave_receiver_name) VALUES (1, '+2250000000000', 'Staging (fictif)') ON CONFLICT (id) DO UPDATE SET wave_receiver_phone = EXCLUDED.wave_receiver_phone, wave_receiver_name = EXCLUDED.wave_receiver_name"
```

Le service `tools` ne charge pas `.env.staging` : les tests gardent les réglages par défaut (sinon `TRUSTED_PROXY_COUNT=2`, correct pour l'API de staging derrière deux proxys, fait échouer les tests de limitation de débit).

**Arrêter / effacer** : `$C down` (garde la base) ; `$C down -v` (efface la base et les volumes du staging, jamais ceux de la production, qui appartiennent au projet `pos-mobile`).

### Publier une version de l'app mobile

L'URL de l'API (`apiUrl` dans `lib/main.dart` et `lib/main_prod.dart`) et l'hôte de l'App Link (`AndroidManifest.xml`) sont écrits en dur dans l'app `pos-mobile-app` : changer d'adresse impose une nouvelle version sur les deux stores.

1. Déployer d'abord le backend (avec ses migrations), puis publier l'app : une app plus récente que l'API appellerait des routes qui n'existent pas encore.
2. Avant de construire : `curl https://macaisse-api.duckdns.org/.well-known/assetlinks.json` liste l'empreinte Android (sinon les App Links ne se vérifient pas).
3. Publier sur le Play Store **et** l'App Store (même numéro de version et de build).
4. Seulement quand les deux stores ont validé la version : `MIN_APP_BUILD=<build>` dans `.env`, puis `docker compose up -d api`. Les versions plus anciennes affichent alors l'écran de mise à jour obligatoire. Le faire plus tôt bloquerait des utilisateurs sans mise à jour à installer.

## Backups et restauration

### Contexte

La base PostgreSQL contient toutes les données des commerçants. Une sauvegarde `pg_dump` (format custom) est chiffrée avec la clé publique GPG du mainteneur puis copiée dans `~/backups/` et sur Backblaze B2. La clé privée n'est jamais sur le VPS : une sauvegarde volée est illisible.

- `scripts/backup-now.sh [manual|daily]` : une sauvegarde, affiche le chemin créé
- `scripts/backup-daily.sh` : sauvegarde `daily` + suppression des copies locales de plus de 7 jours
- Rétention B2 : 30 jours (règle de cycle de vie du bucket)

### Mise en place des sauvegardes

Sur la machine du mainteneur (une seule fois) :

```bash
gpg --quick-gen-key "POS Backups <adresse-du-mainteneur>" rsa4096 encrypt never
gpg --fingerprint "POS Backups"      # noter l'empreinte (40 caractères hexadécimaux) : <EMPREINTE>

# La clé ne doit pas expirer : une clé expirée fait échouer chaque sauvegarde.
# Si `gpg --list-keys` affiche « expires » (clé créée sans « never ») :
gpg --quick-set-expire <EMPREINTE> never
gpg --quick-set-expire <EMPREINTE> never '*'

gpg --export --armor <EMPREINTE> > ~/pos-backups.pub.asc
scp ~/pos-backups.pub.asc deploy@<IP_VPS>:~

# Clé privée : à ranger hors du poste (gestionnaire de mots de passe ou Drive),
# phrase de passe ailleurs. Sans elle, aucune sauvegarde ne peut être restaurée.
gpg --export-secret-keys --armor <EMPREINTE> > ~/Desktop/pos-backups-PRIVEE.asc
# … la ranger, puis : rm ~/Desktop/pos-backups-PRIVEE.asc
```

Sur le VPS :

```bash
sudo apt install -y gnupg rclone
gpg --import ~/pos-backups.pub.asc
gpg --list-keys                      # « POS Backups », sans date d'expiration

# Remote B2 nommé « b2 », en interactif pour ne pas laisser la clé dans
# l'historique du shell : n → name b2 → Storage b2 → account = keyID →
# key = applicationKey → hard_delete : Entrée → advanced : n → y → q.
# La fin de rclone config affiche la clé en clair : ne pas copier cette sortie.
rclone config
rclone lsd b2:                       # doit lister le bucket macaisse-backups
```

Dans `.env` :

```bash
sed -i \
  -e "s|^BACKUP_GPG_RECIPIENT=.*|BACKUP_GPG_RECIPIENT=<EMPREINTE>|" \
  -e "s|^BACKUP_RCLONE_DEST=.*|BACKUP_RCLONE_DEST=b2:macaisse-backups|" \
  -e "s|^BACKUP_DIR=.*|BACKUP_DIR=/home/deploy/backups/pos-mobile|" \
  .env
```

Sur Backblaze :

- Bucket `macaisse-backups` : **Private**. Les noms de bucket sont uniques pour tous les clients B2 : en choisir un autre si celui-ci est pris, et l'utiliser partout.
- Lifecycle Settings → règle personnalisée, préfixe vide : *Days till hide* 30, *Days till delete* 1.
- Application Keys → clé limitée au seul bucket, *Read and Write*. L'applicationKey ne s'affiche qu'une fois : la ranger dans le gestionnaire de mots de passe.

```bash
# Première sauvegarde, puis restauration de test (section ci-dessous)
mkdir -p ~/backups/pos-mobile
scripts/backup-now.sh

# Cron quotidien à 02:00 UTC (= heure d'Abidjan) ; vérifier que le VPS est en UTC
timedatectl | grep "Time zone"       # doit afficher Etc/UTC
echo '0 2 * * * deploy /home/deploy/pos-mobile/scripts/backup-daily.sh >> /home/deploy/backups/pos-mobile/backup.log 2>&1' \
  | sudo tee /etc/cron.d/pos-backup

# Tester tout de suite avec l'environnement minimal de cron (sans attendre 02:00)
env -i HOME=/home/deploy PATH=/usr/bin:/bin \
  bash -c '/home/deploy/pos-mobile/scripts/backup-daily.sh >> /home/deploy/backups/pos-mobile/backup.log 2>&1'
tail -n 3 ~/backups/pos-mobile/backup.log  # dernière ligne : « … sauvegarde OK : … »
rclone ls b2:macaisse-backups              # un fichier dans manual/ et un dans daily/
```

`backup.log` n'existe qu'après la première exécution du cron (ou du test ci-dessus).

### Remplacer la clé B2

À faire immédiatement si la clé a été affichée ou copiée quelque part (sortie de `rclone config`, capture, message) :

1. Backblaze → Application Keys : créer une nouvelle clé (même bucket, *Read and Write*), puis **supprimer l'ancienne**.
2. Sur le VPS, avec une espace en début de ligne (la commande n'entre pas dans l'historique bash d'Ubuntu) et la sortie masquée :

```bash
 rclone config update b2 account <NOUVEAU_KEYID> key <NOUVELLE_APPLICATIONKEY> > /dev/null
rclone lsd b2:                       # doit lister macaisse-backups
scripts/backup-now.sh                # vérifie l'envoi avec la nouvelle clé
```

### Poivre des PIN

`PIN_PEPPER` (ADR-0020) entre dans le hash de chaque PIN de membre. Il n'est ni en base ni dans les sauvegardes B2, exprès : une sauvegarde volée ne suffit pas à retrouver les PIN. Mais **le perdre invalide tous les PIN**. L'API refuse de démarrer sans lui en staging et production.

Mise en place (une fois par environnement, sans afficher la valeur) :

```bash
cd ~/pos-mobile
cp .env .env.bak-$(date +%F) && chmod 600 .env.bak-*
grep -q '^PIN_PEPPER=.\+' .env || { sed -i '/^PIN_PEPPER=/d' .env; echo "PIN_PEPPER=$(openssl rand -hex 32)" >> .env; }
grep -c '^PIN_PEPPER=.\+' .env      # 1
docker compose up -d api
```

Sauvegarde : copier `.env` **hors du serveur et hors de B2** (gestionnaire de mots de passe du propriétaire du projet), par un canal chiffré, sans le coller dans un message ni un ticket.

Rotation (fuite du `.env`) : changer `PIN_PEPPER` rend tous les PIN invalides. Avant de le changer : prévenir les commerçants ; ensuite, chaque propriétaire redéfinit son PIN (`PUT /members/me/pin` avec son mot de passe) et émet un code d'activation pour chaque employé (`POST /members/{id}/pin/reset`).

### Réconciliation horaire des formules (Business, phase 7b)

`scripts/reconcile-plans.sh [prod|staging]` lance `python -m app.jobs.reconcile_plans` dans le conteneur API de l'environnement (rôle `pos_app`, refus de tourner avec un rôle qui ignore la RLS). La tâche suspend les employés des boutiques qui ont perdu la formule Business (`plan_downgrade`) et réactive ceux des boutiques revenues en Business (§9.8, TD-3). Les requêtes importantes (connexion, refresh, PIN, synchro, gestion des membres, validation d'un paiement) font déjà la même réconciliation : la tâche garantit le délai d'une heure pour une boutique sans activité. Idempotente : la relancer à la main est sans risque.

Planification : **crontab de l'utilisateur `deploy`** (pas de sudo ; c'est `deploy` qui pilote Docker). Minute 17, pour ne pas coïncider avec la sauvegarde de 02:00.

```bash
# Ajouter la ligne de l'environnement (production ; pour le staging, chemin
# /home/deploy/pos-mobile-staging et argument « staging », journal reconcile-staging.log)
mkdir -p ~/logs
( crontab -l 2>/dev/null; echo '17 * * * * /home/deploy/pos-mobile/scripts/reconcile-plans.sh prod >> /home/deploy/logs/reconcile-prod.log 2>&1' ) | crontab -
crontab -l

# Tester tout de suite avec l'environnement minimal de cron
env -i HOME=/home/deploy PATH=/usr/bin:/bin \
  bash -c '/home/deploy/pos-mobile/scripts/reconcile-plans.sh prod >> /home/deploy/logs/reconcile-prod.log 2>&1'
tail -n 3 ~/logs/reconcile-prod.log   # « reconcile_plans_done checked=… failed=0 » puis « … OK »
```

En production, l'installer **après** le déploiement qui contient la phase 7b (le module `app.jobs` doit exister dans l'image). Une ligne `ÉCHEC` ou `failed>0` : lire `docker compose logs api` et le journal ; la boutique en échec est retentée à l'heure suivante et à sa prochaine requête.

### Révocation d'urgence (Business)

Le propriétaire fait tout depuis l'app ; le support n'intervient que s'il a perdu l'accès à son compte. Chaque action est journalisée (`store_activity_log`) et prend effet **à la requête suivante** de l'appareil ou du membre visé, sans attendre l'expiration des jetons.

| Situation | Action | Effet |
|---|---|---|
| Téléphone perdu ou volé | Le propriétaire, connecté sur un autre appareil (ou après un login sur un appareil neuf) : « Appareils » → Révoquer (mot de passe redemandé, `POST /devices/{id}/revoke`) | 401 `DEVICE_REVOKED` à la requête suivante ; secret de rafraîchissement inutilisable. Les opérations faites hors ligne avant que l'appareil le sache arrivent en `offline_window` (« Opérations à vérifier »), les suivantes sont refusées |
| Employé à couper (départ, soupçon) | « Employés » → Désactiver (`PATCH /members/{id}` `is_active: false`, step-up) | Session d'opérateur coupée aussitôt sur tous les appareils ; ses opérations suivantes refusées dès que l'appareil connaît la nouvelle liste |
| PIN d'un employé connu d'un autre | Réinitialiser le PIN (`POST /members/{id}/pin/reset`) puis nouvelle activation | Sessions coupées, ancien PIN refusé en ligne et effacé des appareils au refresh |
| Mot de passe du propriétaire compromis | Réinitialisation du mot de passe (« mot de passe oublié », ou lien généré par le support depuis le backoffice, ADR-0014) | Tous les jetons antérieurs refusés et **tous les appareils révoqués** ; le propriétaire se reconnecte et réenregistre ses appareils |
| Fuite du `.env` (poivre) | Rotation de `PIN_PEPPER` (section « Poivre des PIN ») | Tous les PIN invalides |

Vérification en lecture (staging ou production, compte `deploy`) :

```bash
docker compose exec -T postgres psql -U pos -d pos -c "
  SELECT device_name, revoked_at, revoke_reason FROM store_devices
  WHERE store_id = '<store_id>' ORDER BY enrolled_at;"
docker compose exec -T postgres psql -U pos -d pos -c "
  SELECT recorded_at, event_type, actor_member_id, target_member_id FROM store_activity_log
  WHERE store_id = '<store_id>' ORDER BY recorded_at DESC LIMIT 20;"
```

Ne jamais révoquer ni modifier en SQL : passer par l'API (journal, `roster_version`, contrôles).

### Lancement de Business en production

Quand toutes les phases sont validées sur le staging. Business reste **hors vente** (`on_sale=False`) pendant tout le déploiement backend : rien ne change pour les boutiques existantes.

1. PR `develop` → `main`, CI verte, fusion.
2. Sur le serveur (`deploy`, `~/pos-mobile`) : `scripts/backup-now.sh` (migrations des phases 2 à 9).
3. `PIN_PEPPER` dans `.env` (section « Poivre des PIN ») et sauvegarde hors du serveur et de B2 : l'API refuse de démarrer sans lui.
4. Déployer : `git pull origin main` → `docker compose build api && docker compose up -d api` (migrations au démarrage). Contrôles :
   - `docker compose logs --tail 50 api` sans erreur ;
   - `docker compose exec -T postgres psql -U pos -d pos -Atc "SELECT version_num FROM alembic_version"` = dernière révision de `alembic/versions` ;
   - `scripts/check-db-roles.sh` vert.
5. Tâche horaire : ligne cron de `reconcile-plans.sh prod` (section « Réconciliation horaire des formules ») et test immédiat.
6. Recette courte avec un compte de test jetable (connexion avec appareil, refresh, vente), puis suppression du compte.
7. Après publication de l'app Business sur les deux stores : `MEMBERS_MIN_APP_BUILD` = son versionCode dans `.env`, `docker compose up -d api`.
8. Remise en vente : PR `on_sale=True` pour Business, déployée comme d'habitude.
9. Plus tard, quand les anciennes versions ont disparu : `MIN_APP_BUILD`, puis `LEGACY_REFRESH_UNTIL` (fin de l'ancien refresh JWT).

Retour arrière : les downgrades des migrations Business refusent de tourner dès que des données Business existent ; le retour se fait par restauration de la sauvegarde de l'étape 2 (« Procédure de restauration »).

### Procédure de backup manuel

À faire avant toute opération risquée (migration, restauration, intervention en base) :

```bash
ssh deploy@<IP_VPS>
cd ~/pos-mobile
scripts/backup-now.sh
```

Le fichier est créé dans `~/backups/pos-mobile/manual/` et copié dans `b2:macaisse-backups/manual/`.

### Procédure de restauration

```bash
# 1. Sur la machine du mainteneur (clé privée) : récupérer et déchiffrer.
#    Copie locale du VPS (7 derniers jours), sinon téléchargement depuis
#    l'interface B2 (ou rclone copy b2:macaisse-backups/daily/… si rclone est installé)
mkdir -p ~/restore
scp deploy@<IP_VPS>:backups/pos-mobile/daily/pos-<DATE>.dump.gpg ~/restore/
gpg --decrypt ~/restore/pos-<DATE>.dump.gpg > ~/restore/pos.dump   # phrase de passe de la clé
ssh deploy@<IP_VPS> mkdir -p restore
scp ~/restore/pos.dump deploy@<IP_VPS>:~/restore/
rm ~/restore/pos.dump                # macOS n'a pas shred

# 2. Sur le VPS : arrêter l'API pour éviter les écritures
cd ~/pos-mobile
docker compose stop api

# 3. Restaurer dans une base temporaire (on ne touche pas la prod directement)
docker compose exec postgres createdb -U pos pos_restore
docker compose exec -T postgres pg_restore -U pos -d pos_restore --no-owner \
  --exit-on-error --single-transaction < ~/restore/pos.dump   # tout ou rien

# 4. Vérifier les données (comparer avec la base en service : mêmes chiffres
#    au moment de la sauvegarde)
docker compose exec postgres psql -U pos pos_restore -c "SELECT (SELECT count(*) FROM users) AS users, (SELECT count(*) FROM stores) AS stores;"
docker compose exec postgres psql -U pos pos -c "SELECT (SELECT count(*) FROM users) AS users, (SELECT count(*) FROM stores) AS stores;"

# 5. Échanger les bases
docker compose exec postgres psql -U pos -d postgres -c "ALTER DATABASE pos RENAME TO pos_old;"
docker compose exec postgres psql -U pos -d postgres -c "ALTER DATABASE pos_restore RENAME TO pos;"

# 6. Redonner ses droits à pos_app sur la base restaurée, puis vérifier
docker compose exec postgres bash /docker-entrypoint-initdb.d/10-create-app-role.sh
scripts/check-db-roles.sh

# 7. Redémarrer l'API et vérifier
docker compose up -d api
curl https://macaisse-api.duckdns.org/health

# 8. Supprimer le dump en clair du VPS (déjà supprimé du poste à l'étape 1), puis pos_old une fois sûr
shred -u ~/restore/pos.dump
# docker compose exec postgres dropdb -U pos pos_old
```

### Test de restauration mensuel

**Obligatoire** : tester la restauration une fois par mois, **sans arrêter l'API** : étapes 1, 3 et 4 uniquement (pas l'étape 2), puis `docker compose exec postgres dropdb -U pos pos_restore` et `shred -u ~/restore/pos.dump` sur le VPS. Un backup non testé n'est pas un backup. Noter chaque test dans le journal de [serveur-production.md](serveur-production.md).

## Monitoring et alerting

### MVP : monitoring minimal

Au MVP, pas d'outil de monitoring sophistiqué (Grafana, Prometheus). On utilise :

- **Pas de surveillance externe** (décision du mainteneur, 30 novembre 2026) : une panne n'est détectée qu'à la vérification manuelle ou au signalement d'un commerçant. Vérifier `curl https://macaisse-api.duckdns.org/health` après chaque intervention sur le serveur. Pour en ajouter une plus tard : un moniteur HTTPS gratuit (UptimeRobot ou équivalent) sur `/health`, toutes les 5 min, alerte par email.
- **Logs Docker** : consultables via `docker compose logs -f api` quand on investigue un problème.
- **Métriques système** : `htop`, `df -h`, `free -h` pour vérifier ponctuellement la santé du VPS.

### Vérifications hebdomadaires manuelles

Tous les lundis matins, faire :

```bash
ssh deploy@<IP_VPS>
cd ~/pos-mobile

# Espace disque
df -h

# RAM et CPU
free -h
top -bn1 | head -20

# Logs des 24 dernières heures
docker compose logs --since 24h api | grep -i "error\|exception" | tail -30

# Taille de la DB
docker compose exec postgres psql -U pos pos -c "SELECT pg_size_pretty(pg_database_size('pos'));"

# Nombre de comptes actifs
docker compose exec postgres psql -U pos pos -c "SELECT COUNT(*) FROM users WHERE email_verified_at IS NOT NULL;"

# Dernier backup réussi
ls -lh ~/backups/
```

### Phase 2 : monitoring sérieux

Quand le MVP atteint 30+ commerçants, mettre en place :

- Sentry pour le tracking d'erreurs côté backend ET côté Flutter
- Une dashboard de métriques métier (DAU, ventes par jour, etc.)
- Logs centralisés (Loki ou similaire)

## Procédures d'urgence

### Le VPS ne répond plus

1. Vérifier le statut Contabo : https://contabo-status.com
2. Tenter un redémarrage depuis le panneau client (https://my.contabo.com), ou se connecter par la console VNC du VPS
3. Si le VPS répond mais HTTP non : SSH et `docker compose logs`
4. Si Docker est down : `systemctl status docker` puis `systemctl restart docker`
5. Si rien ne marche : restaurer depuis le dernier backup sur un nouveau VPS

### Les commerçants ne peuvent plus se connecter

Symptômes : login renvoie une erreur, ou les ventes ne sont plus synchronisées.

1. Vérifier le `/health` depuis l'extérieur : `curl -i https://macaisse-api.duckdns.org/health`
2. Vérifier les logs de l'API : `docker compose logs --tail 100 api`
3. Vérifier la connectivité DB : `docker compose exec api python -c "from app.core.db import engine; print(engine.connect())"`
4. Si la DB est saturée en connexions : `docker compose restart api`
5. Vérifier les rôles et l'isolation : `scripts/check-db-roles.sh`
6. Si le problème persiste : restaurer le backup le plus récent

### Suspicion de fuite de données entre tenants

**Hautement critique.** Un commerçant signale qu'il voit des données qui ne sont pas les siennes.

1. **Couper l'accès** immédiatement : `docker compose stop api`
2. Logguer l'incident avec timestamp précis
3. Examiner les logs des dernières heures pour identifier les requêtes suspectes
4. Vérifier que les politiques RLS sont bien actives :
   ```sql
   SELECT schemaname, tablename, rowsecurity, forcerowsecurity
   FROM pg_tables WHERE schemaname='public';
   ```
5. Si RLS désactivé sur une table tenant : c'est la cause probable, réactiver et redéployer
   Vérifier aussi que l'API est connectée en `pos_app` et non en `pos` (superutilisateur, ignore la RLS) : `scripts/check-db-roles.sh` et `grep DATABASE_URL .env`
6. Identifier les boutiques affectées et notifier les commerçants concernés
7. Faire un post-mortem documenté dans `docs/incidents/`

### Le cron de backup a échoué pendant plusieurs jours

1. Vérifier les logs : `tail -50 ~/backups/backup.log`
2. Vérifier l'espace disque : `df -h`
3. Vérifier les credentials B2 : `rclone lsd b2:`
4. Lancer un backup manuel pour rattraper : `scripts/backup-now.sh`
5. Comprendre pourquoi le cron a échoué et corriger

## Maintenance courante

### Renouvellement du certificat TLS

Géré automatiquement par Caddy. Aucune action requise. Le certificat se renouvelle ~30 jours avant expiration.

Pour vérifier :

```bash
echo | openssl s_client -servername macaisse-api.duckdns.org -connect macaisse-api.duckdns.org:443 2>/dev/null | openssl x509 -noout -dates
```

### Mise à jour des dépendances Python

Une fois par mois, en local :

```bash
uv lock --upgrade
make test && make lint
git commit -am "chore(deps): mise à jour des dépendances" && git push origin main
```

Puis [déploiement standard](#déploiement-dune-nouvelle-version) (l'image installe `uv.lock`).

### Mise à jour du système Ubuntu

Une fois par mois :

```bash
sudo apt update
sudo apt upgrade -y
sudo apt autoremove -y

# Si un redémarrage est requis (kernel update) :
sudo reboot

# Après le reboot, vérifier que tout est revenu :
docker compose ps
curl https://macaisse-api.duckdns.org/health
```

### Création d'un compte de test pour debug

Quand un commerçant signale un bug, parfois il faut reproduire. Procédure :

```bash
docker compose exec postgres psql -U pos pos -f scripts/create-test-account.sql
```

Le script crée un compte avec email `test+<timestamp>@pos-mobile-ci.local`, mot de passe `TestPassword123`, et une boutique de test avec quelques produits seedés.

### Suppression d'un compte (RGPD-like)

Si un commerçant demande la suppression de ses données :

1. Faire un export de ses données : `./scripts/export-store.sh <store_id>`
2. Envoyer l'export au commerçant par email chiffré
3. Supprimer en cascade :
   ```sql
   DELETE FROM stores WHERE id = '<store_id>';
   -- Les FK ON DELETE CASCADE supprimeront produits, ventes, etc.
   DELETE FROM users WHERE id = '<owner_id>';
   ```
4. Documenter la demande et la suppression dans un journal

## Annexes

### Liens utiles

- Dashboard Brevo : https://app.brevo.com
- Backblaze B2 : https://secure.backblaze.com
- Panneau Contabo : https://my.contabo.com
- Statut Contabo : https://contabo-status.com
- DuckDNS : https://www.duckdns.org
- Doc Caddy : https://caddyserver.com/docs
- Doc FastAPI : https://fastapi.tiangolo.com

### Contacts en cas d'incident

À compléter une fois le projet en production :

- Mainteneur principal : <nom> — <email> — <téléphone>
- Backup support : <à recruter>
- Support Contabo : https://help.contabo.com
