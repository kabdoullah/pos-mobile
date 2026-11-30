# Runbook opérationnel

> Procédures pour opérer le système en production. À lire à 2h du matin quand quelque chose casse.
> Dernière mise à jour : 30 novembre 2026 — version 2.1 (VPS Contabo, voir [ADR-0018](adr/0018-hebergement-vps-contabo.md)).

Ce document liste les procédures opérationnelles courantes. Chaque procédure suit la même structure : contexte, prérequis, étapes, vérification, troubleshooting.

Dans tout le document, `<IP_VPS>` désigne l'adresse IPv4 du VPS (visible dans le panneau Contabo). L'API répond sur `macaisse-api.duckdns.org`.

## Sommaire

1. [Setup initial du serveur](#setup-initial-du-serveur)
2. [Déploiement d'une nouvelle version](#déploiement-dune-nouvelle-version)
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
- Compte DuckDNS (https://www.duckdns.org) avec un sous-domaine
- Compte Brevo avec une clé API et un expéditeur validé
- Compte Backblaze B2 avec un bucket privé `macaisse-backups` (nom unique chez B2) et une application key limitée à ce bucket
- Paire de clés GPG du mainteneur pour les sauvegardes (voir [Mise en place des sauvegardes](#mise-en-place-des-sauvegardes))

### Étapes

```bash
# 1. Première connexion : Contabo livre le VPS avec le seul compte root.
#    Si aucune clé SSH n'a été fournie à la commande, l'installer depuis le poste
#    (demande le mot de passe root reçu par email) :
ssh-copy-id root@<IP_VPS>
ssh root@<IP_VPS>                    # doit se connecter sans mot de passe
sudo apt update && sudo apt upgrade -y

# 2. Créer l'utilisateur deploy (commun à tous les projets du serveur), avec la même clé SSH
sudo adduser --disabled-password --gecos "" deploy
sudo usermod -aG sudo deploy
sudo passwd deploy                     # mot de passe pour sudo uniquement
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

# 5. Mises à jour de sécurité automatiques
sudo apt install -y unattended-upgrades
sudo dpkg-reconfigure -plow unattended-upgrades

# 6. Docker
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker deploy
# Se reconnecter en deploy à partir d'ici : ssh deploy@<IP_VPS>

# 7. DuckDNS : sur https://www.duckdns.org, saisir <IP_VPS> dans le champ
#    « current ip » du sous-domaine puis « update ip ». L'IP d'un VPS ne change
#    pas : aucun client de mise à jour n'est nécessaire. Vérifier :
dig +short macaisse-api.duckdns.org                 # doit afficher <IP_VPS>

# 8. Cloner le dépôt
git clone https://github.com/kabdoullah/pos-mobile.git ~/pos-mobile
cd ~/pos-mobile

# 9. Configurer l'environnement
cp .env.example .env
chmod 600 .env
openssl rand -hex 32                 # une fois par secret
nano .env
```

Dans `.env` : `API_DOMAIN=macaisse-api.duckdns.org`, `POSTGRES_PASSWORD` et `POS_APP_PASSWORD` (deux valeurs différentes), recopiées dans `MIGRATION_DATABASE_URL` (rôle `pos`) et `DATABASE_URL` (rôle `pos_app`), `JWT_SECRET_KEY`, `ADMIN_JWT_SECRET` (différent), Brevo, `APP_FRONTEND_URL=https://macaisse-api.duckdns.org`, `CORS_ORIGINS` (URL Netlify du backoffice), empreintes Android. Garder `CLIENT_IP_HEADER` vide et `TRUSTED_PROXY_COUNT=1` (Caddy est le seul proxy).

```bash
# 10. Lancer le stack (build de l'image, migrations au démarrage de l'API)
docker compose up -d --build
docker compose ps
docker compose logs api | grep -i "upgrade\|error"

# 11. Vérifier les rôles et l'isolation entre boutiques
scripts/check-db-roles.sh            # doit afficher OK

# 12. Vérifier depuis l'extérieur
curl https://macaisse-api.duckdns.org/health
```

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

Si le `docker-compose.yml` ou le `Caddyfile` ont changé : `docker compose up -d` (tous les services).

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
gpg --export --armor "POS Backups" > pos-backups.pub.asc
scp pos-backups.pub.asc deploy@<IP_VPS>:~
# Sauvegarder la clé privée hors ligne (gpg --export-secret-keys --armor …) :
# sans elle, aucune sauvegarde ne peut être restaurée.
```

Sur le VPS :

```bash
sudo apt install -y gnupg rclone
gpg --import ~/pos-backups.pub.asc
gpg --list-keys                      # noter l'adresse ou l'empreinte de la clé

# Remote B2 nommé « b2 » (keyID + applicationKey de la clé B2, en interactif
# pour ne pas les laisser dans l'historique du shell)
rclone config
rclone lsd b2:                       # doit lister le bucket macaisse-backups
```

Dans `.env` : `BACKUP_GPG_RECIPIENT=<adresse ou empreinte>`, `BACKUP_RCLONE_DEST=b2:macaisse-backups`, `BACKUP_DIR=/home/deploy/backups/pos-mobile`.

Sur Backblaze, dans les réglages du bucket `macaisse-backups` : règle de cycle de vie personnalisée, fichiers masqués après 30 jours et supprimés 1 jour plus tard.

```bash
# Première sauvegarde, puis restauration de test (section ci-dessous)
mkdir -p ~/backups/pos-mobile
scripts/backup-now.sh

# Cron quotidien à 02:00 UTC (= heure d'Abidjan) ; vérifier que le VPS est en UTC
timedatectl | grep "Time zone"       # doit afficher Etc/UTC
echo '0 2 * * * deploy /home/deploy/pos-mobile/scripts/backup-daily.sh >> /home/deploy/backups/pos-mobile/backup.log 2>&1' \
  | sudo tee /etc/cron.d/pos-backup
```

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
# 1. Sur la machine du mainteneur (clé privée) : récupérer et déchiffrer
rclone copy b2:macaisse-backups/daily/pos-<DATE>.dump.gpg ~/restore/   # ou téléchargement depuis l'interface B2
gpg --decrypt ~/restore/pos-<DATE>.dump.gpg > ~/restore/pos.dump
ssh deploy@<IP_VPS> mkdir -p restore
scp ~/restore/pos.dump deploy@<IP_VPS>:~/restore/

# 2. Sur le VPS : arrêter l'API pour éviter les écritures
cd ~/pos-mobile
docker compose stop api

# 3. Restaurer dans une base temporaire (on ne touche pas la prod directement)
docker compose exec postgres createdb -U pos pos_restore
docker compose exec -T postgres pg_restore -U pos -d pos_restore --no-owner \
  --exit-on-error --single-transaction < ~/restore/pos.dump   # tout ou rien

# 4. Vérifier les données
docker compose exec postgres psql -U pos pos_restore -c "SELECT COUNT(*) FROM stores;"

# 5. Échanger les bases
docker compose exec postgres psql -U pos -d postgres -c "ALTER DATABASE pos RENAME TO pos_old;"
docker compose exec postgres psql -U pos -d postgres -c "ALTER DATABASE pos_restore RENAME TO pos;"

# 6. Redonner ses droits à pos_app sur la base restaurée, puis vérifier
docker compose exec postgres bash /docker-entrypoint-initdb.d/10-create-app-role.sh
scripts/check-db-roles.sh

# 7. Redémarrer l'API et vérifier
docker compose up -d api
curl https://macaisse-api.duckdns.org/health

# 8. Supprimer le dump en clair (VPS et machine du mainteneur), puis pos_old une fois sûr
shred -u ~/restore/pos.dump
# docker compose exec postgres dropdb -U pos pos_old
```

### Test de restauration mensuel

**Obligatoire** : tester la restauration une fois par mois, **sans arrêter l'API** : étapes 1, 3 et 4 uniquement (pas l'étape 2), puis `docker compose exec postgres dropdb -U pos pos_restore` et `shred -u ~/restore/pos.dump` sur les deux machines. Un backup non testé n'est pas un backup. Noter chaque test dans un journal.

## Monitoring et alerting

### MVP : monitoring minimal

Au MVP, pas d'outil de monitoring sophistiqué (Grafana, Prometheus). On utilise :

- **UptimeRobot** (gratuit) : ping HTTPS toutes les 5 min sur `/health`. Alerte par email si > 1 min de downtime.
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
