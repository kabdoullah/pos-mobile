# Serveur de production

> État réel du serveur qui héberge l'API, à tenir à jour à chaque changement. Les procédures (comment faire) sont dans le [runbook](runbook.md) ; la décision d'hébergement dans l'[ADR-0018](adr/0018-hebergement-vps-contabo.md).
>
> Dernière mise à jour : 14 décembre 2026 (Business en vente).

Aucun secret dans ce fichier (le dépôt est public) : seulement où chaque secret est rangé.

## Vue d'ensemble

| Élément | Valeur |
| --- | --- |
| URL de l'API | `https://macaisse-api.duckdns.org` (`/health`, `/docs`) |
| Hébergeur | Contabo, offre « Cloud VPS 4 » |
| Ressources | 8 Go RAM, 100 Go de disque, pas de swap |
| Système | Ubuntu 24.04 LTS, fuseau `Etc/UTC` |
| IP | IPv4 fixe, visible dans le panneau Contabo (`dig +short macaisse-api.duckdns.org`) |
| Nom d'hôte | `vmi3801360` (attribué par Contabo) |
| DNS | Sous-domaine DuckDNS `macaisse-api`, enregistrement A fixé à la main sur l'IP du VPS |
| Certificat TLS | Let's Encrypt, obtenu et renouvelé par Caddy |

Le serveur est prévu pour accueillir d'autres projets que `pos-mobile` (voir [Plusieurs projets sur le serveur](#plusieurs-projets-sur-le-serveur)).

## Accès

| Élément | Réglage |
| --- | --- |
| Utilisateur | `deploy` (groupes `sudo` et `docker`), commun à tous les projets du serveur |
| Connexion | SSH par clé uniquement : `ssh deploy@<IP_VPS>` |
| Clé de déploiement du staging | ligne `github-actions-staging-deploy` de `~/.ssh/authorized_keys` : `restrict`, commande forcée `scripts/deploy-staging.sh` du clone de staging (GitHub Actions, environnement `staging`) |
| root | connexion SSH interdite ; mot de passe root (email de livraison Contabo) utilisable seulement via la console VNC du panneau |
| Durcissement SSH | `/etc/ssh/sshd_config.d/00-hardening.conf` : `PermitRootLogin no`, `PasswordAuthentication no` |
| Pare-feu | `ufw` : entrant refusé sauf OpenSSH (22), 80/tcp, 443 (TCP et UDP pour HTTP/3) ; pas de pare-feu réseau Contabo |
| Mises à jour | `unattended-upgrades` (correctifs de sécurité automatiques) |
| Secours | Console VNC du panneau https://my.contabo.com |
| Surveillance | aucune surveillance externe (décision du mainteneur) : vérifier `/health` après chaque intervention |

Clé SSH du mainteneur : `~/.ssh/id_ed25519` sur son Mac, avec phrase de passe ; une copie est rangée hors du Mac, la phrase de passe ailleurs. Le mot de passe `sudo` de `deploy` est dans le gestionnaire de mots de passe du mainteneur.

## Ce qui tourne

Dépôt cloné dans `/home/deploy/pos-mobile` (branche `main`, dépôt public, pas de clé de déploiement). Docker Engine 29 et Docker Compose v5, installés par `get.docker.com`.

| Service | Image | Exposition |
| --- | --- | --- |
| `caddy` | `caddy:2.11-alpine` | 80 et 443 publics |
| `api` | construite sur le VPS depuis le `Dockerfile` | aucune (joignable par Caddy seulement) |
| `postgres` | `postgres:17.11-alpine` | `127.0.0.1:5432` (local au serveur) |

- Base `pos`. Rôles : `pos` (superutilisateur, migrations et sauvegardes) et `pos_app` (API, soumis à la RLS). `scripts/check-db-roles.sh` doit afficher `OK`.
- Les migrations Alembic s'appliquent au démarrage du conteneur `api` (rôle `pos`, `MIGRATION_DATABASE_URL`).
- Logs Docker en rotation (json-file) : `docker compose logs api`.

**Staging** (depuis le 2026-12-02) : clone séparé `/home/deploy/pos-mobile-staging`, projet Compose `pos-staging` (`docker-compose.staging.yml`, procédure dans le runbook, « Staging »). Conteneurs `pos-staging-api-1` (`127.0.0.1:8001`), `pos-staging-postgres-1` (aucun port publié) et `pos-staging-staging-edge-1` (relais, seul conteneur du staging sur le réseau `pos-mobile_default`). URL publique https://macaisse-staging.duckdns.org, servie par le Caddy de production (bloc dédié du `Caddyfile`). `.env.staging` généré sur place (secrets distincts de la production). Base remplie par le seed, jamais par une sauvegarde de production. Réglage Wave fictif dans `subscription_settings` (`+2250000000000`).

## Configuration

`/home/deploy/pos-mobile/.env` (droits `600`), construit depuis `.env.example` :

| Groupe | Origine des valeurs |
| --- | --- |
| `POSTGRES_PASSWORD`, `POS_APP_PASSWORD`, `JWT_SECRET_KEY`, `ADMIN_JWT_SECRET` | générés sur le serveur (`openssl rand -hex`) à la mise en service ; ils n'existent que dans ce fichier |
| `PIN_PEPPER` (ADR-0020) | généré sur le serveur (runbook, « Poivre des PIN ») : staging depuis le 2026-12-04, production depuis le 2026-12-13 ; copie dans le gestionnaire de mots de passe du mainteneur, jamais sur B2 |
| `DATABASE_URL` (`pos_app`), `MIGRATION_DATABASE_URL` (`pos`) | construits à partir des deux mots de passe ci-dessus |
| `API_DOMAIN`, `APP_FRONTEND_URL` | `macaisse-api.duckdns.org` |
| Brevo, `ADMIN_*`, `CORS_ORIGINS`, `ANDROID_*`, `SUPPORT_*`, `MIN_APP_BUILD` | repris de l'ancien hébergement Render |
| `SUPERADMIN_*` | saisis à la mise en service |
| `CLIENT_IP_HEADER` vide, `TRUSTED_PROXY_COUNT=1` | Caddy est le seul proxy |
| `BACKUP_*` | voir ci-dessous |

Les mots de passe Postgres ne sont lus qu'à la création du volume : pour les changer ensuite, voir le troubleshooting du runbook.

## Sauvegardes

| Élément | Valeur |
| --- | --- |
| Planification | `/etc/cron.d/pos-backup` : tous les jours à 02:00 UTC (= heure d'Abidjan), utilisateur `deploy` |
| Script | `scripts/backup-daily.sh` → `scripts/backup-now.sh daily` |
| Copie locale | `/home/deploy/backups/pos-mobile/{daily,manual}/`, 7 jours pour `daily` |
| Journal | `/home/deploy/backups/pos-mobile/backup.log` |
| Copie distante | Backblaze B2, bucket privé `macaisse-backups`, préfixes `daily/` et `manual/`, cycle de vie 30 jours |
| Accès B2 | remote rclone `b2` dans `/home/deploy/.config/rclone/rclone.conf`, application key limitée au bucket (Read and Write) |
| Chiffrement | GPG, clé « POS Backups », empreinte `CAB3E2AACD7EEFF2E5F95E941C2C9FB98B374465` (ed25519/cv25519, sans expiration) |
| Clé publique | trousseau GPG de `deploy` sur le VPS |
| Clé privée | **jamais sur le VPS** : trousseau GPG du Mac du mainteneur + copie hors du Mac ; phrase de passe rangée séparément |

Sans la clé privée et sa phrase de passe, aucune sauvegarde n'est restaurable.

## Comptes externes

| Service | Usage | Point d'attention |
| --- | --- | --- |
| Contabo (https://my.contabo.com) | VPS, console VNC, redémarrage | — |
| DuckDNS (https://www.duckdns.org) | sous-domaine `macaisse-api` | si l'IP du VPS change, la mettre à jour à la main |
| Backblaze B2 | sauvegardes | une seule application key active, limitée au bucket |
| Brevo | emails (vérification, réinitialisation) | l'IP du VPS doit être dans *Authorised IPs* |
| Google Play Console | app Android `ci.pos.macaisse` | empreinte SHA-256 de signature → `ANDROID_CERT_SHA256_FINGERPRINTS` |
| App Store Connect | app iOS | — |
| GitHub `kabdoullah/pos-mobile` (public) | code, CI | aucun déploiement automatique |

## Plusieurs projets sur le serveur

Le Caddy de ce compose occupe les ports 80/443 et Postgres le port local 5432 : un deuxième projet avec son propre Caddy ne pourra pas démarrer. Avant d'en ajouter un : sortir Caddy dans un reverse proxy commun à tous les projets (un `Caddyfile` avec un bloc par domaine, réseau Docker partagé) et publier le Postgres de chaque projet sur un port distinct, ou pas du tout. Chaque projet garde son dossier (`~/<projet>`) et ses sauvegardes (`~/backups/<projet>`).

## Journal

### 2026-11-30 — mise en service

- VPS Contabo livré (Ubuntu 24.04.5). Clé SSH ed25519 créée sur le Mac du mainteneur et installée avec `ssh-copy-id`.
- Utilisateur `deploy` créé, SSH durci (root et mot de passe interdits), `ufw` (22, 80, 443), `unattended-upgrades`, Docker, passage en UTC (le serveur n'était pas en UTC à la livraison).
- Sous-domaine DuckDNS `macaisse-api` pointé sur l'IP du VPS.
- Backend : `feat/deploy-vps` fusionné dans `main` et poussé (6ddc81f), cloné sur le VPS, `.env` généré, `docker compose up -d --build` : 16 migrations appliquées, `check-db-roles.sh` OK, `/health` OK avec certificat Let's Encrypt. Base neuve : les données de test Neon n'ont pas été importées.
- Sauvegardes : clé GPG créée (expiration retirée), bucket B2, rclone, première sauvegarde manuelle, restauration de test réussie (mêmes comptages `users` / `stores` que la base en service), cron installé.
- App mobile : URL de l'API et hôte de l'App Link passés à `macaisse-api.duckdns.org`, version 1.7.1+15 (PR #34 de `pos-mobile-app`).

### 2026-12-02 — lectures, staging et déploiement de la PR #28

- Lectures en lecture seule : rôles et droits (`pos_app` conforme ; `store_id_for_owner` exécutable par `PUBLIC`, à corriger en phase 1 de Business) et sauvegardes (cron OK les 1er et 2 décembre, copies sur B2).
- Sauvegarde manuelle `manual/pos-2026-12-02T224406Z.dump.gpg` avant le déploiement de la PR #28 ; déploiement suspendu au profit d'un passage par le staging.
- Staging mis en place (`chore/staging-compose`) : migrations jusqu'à `c8e1f4a2b7d9`, `check-db-roles.sh` OK, 522 tests réussis, PR #28 vérifiée (Business absent du catalogue et refusé, Starter accepté).
- URL publique du staging (PR #31) : sous-domaine DuckDNS `macaisse-staging` (pointé sur l'IP du VPS), relais `pos-staging-staging-edge-1` sur le réseau `pos-mobile_default`, bloc dédié dans le `Caddyfile`. Mot de passe public du compte du seed remplacé sur le staging. Variante `dev` de l'app pointée sur le staging (PR #38 de `pos-mobile-app`).
- Caddy de production rechargé à chaud (`docker cp` du `Caddyfile` vers `/tmp`, puis `caddy reload`), sans redémarrage : le `Caddyfile` est monté comme fichier isolé, et le conteneur garde l'ancienne version après un `git pull`. Il relira `~/pos-mobile/Caddyfile` à son prochain redémarrage. Prod et staging en 200, certificat Let's Encrypt du staging obtenu.
- Déploiement de la PR #28 (Business retiré de la vente) : sauvegarde `manual/pos-2026-12-02T234025Z.dump.gpg`, `git pull` (`d32f40f`), `docker compose build api && docker compose up -d api`. Aucune migration. API `healthy`, formules en vente : `discovery`, `starter`.

- Branche `develop` créée ; le staging la suit et se déploie automatiquement à chaque push (job `deploy-staging`). Clé SSH dédiée ajoutée à `~/.ssh/authorized_keys` (sauvegarde : `authorized_keys.bak-2026-12-02`), empreinte `SHA256:VMfeA9bFfbOCq27HRxFSbOTwHIwIckisDToN22aK3zc`.

### 2026-12-04 — staging : poivre des PIN (Business, phase 4)

- `PIN_PEPPER` ajouté à `/home/deploy/pos-mobile-staging/.env.staging` (généré sur le serveur par `openssl rand -hex 32`, jamais affiché ; droits 600). Sauvegarde préalable : `.env.staging.bak-2026-12-04`. Pris en compte au prochain déploiement du staging. Production inchangée.

### 2026-12-05 — réconciliation horaire des formules (Business, phase 7b)

- Script `scripts/reconcile-plans.sh`, planifié dans la **crontab de `deploy`** (minute 17, toutes les heures), journal `/home/deploy/logs/reconcile-<env>.log` ; runbook, « Réconciliation horaire des formules ». `/etc/cron.d` exige sudo avec mot de passe : non utilisé pour cette tâche.
- Staging : ligne installée le 2026-12-06 dans la crontab de `deploy` (`17 * * * * /home/deploy/pos-mobile-staging/scripts/reconcile-plans.sh staging >> /home/deploy/logs/reconcile-staging.log 2>&1`), testée avec l'environnement minimal de cron (`reconcile-plans staging OK`) et par la recette de la phase 7b (période Business expirée → employé `plan_downgrade`, puis réactivé). Production : à installer au déploiement de la formule Business.

### 2026-12-13 — backend Business en production (hors vente)

- Sauvegarde préalable `manual/pos-2026-12-13T091401Z.dump.gpg`, copie vérifiée sur B2.
- `PIN_PEPPER` généré dans `.env` sans être affiché (copie de l'ancien fichier : `.env.bak-2026-12-13`, droits 600), puis sauvegardé hors du serveur par le mainteneur.
- Déploiement de `d32f40f` à `abfdda4` (PR #51) : 10 migrations, de `c8e1f4a2b7d9` à `c0c200c8fae6`. API `healthy`, `check-db-roles.sh` OK, 37 comptes et 37 boutiques, un propriétaire par boutique dans `store_members`. Ancienne image gardée : `pos-mobile-api:rollback-d32f40f` (inutilisable seule, il faut aussi restaurer la base).
- Cron de `scripts/reconcile-plans.sh prod` installé dans la crontab de `deploy` (minute 17) ; test manuel et premier passage automatique (09:17 UTC) OK.
- Formules en vente : `discovery`, `starter`. Business reste à `on_sale=False`. Connexion, synchro et vente pas encore testées en production.
- `MIN_APP_BUILD` laissé à 15 : la 1.8.0 est sur le Play Store, mais l'App Store propose encore la 1.7.1. Le réglage vaut pour les deux plateformes et bloquerait les iPhone.

### 2026-12-13 — recette : l'app Android 1.8.0 (16) ne contient pas Business

- Recette avec la 1.8.0 du Play Store (compte gratuit) : connexion, caisse, ventes et stock OK, aucune erreur serveur. Mais aucun appareil enregistré et ventes en `attribution_status = legacy`.
- Cause : l'AAB 1.8.0 (16) contient l'ancien binaire Dart du 30 novembre (1.7.1). Gradle avait gardé un ancien `libapp.so` dans ses sorties intermédiaires. L'archive iOS de la 1.8.0 contient bien Business. Le backend n'est pas en cause.
- Cette version fonctionne avec le backend actuel (session historique), sans les nouveautés. Correctif : 1.8.1 (17), construite depuis des caches vides ; `make build-aab` refuse désormais un artefact dont le code Dart n'est pas celui qui vient d'être compilé (`tool/check_dart_binary.py` de `pos-mobile-app`).
- Les seuils passent de 16 à 17 : avec 16, les Android en 1.8.0 ne seraient jamais obligés de se mettre à jour. Le réglage vaut aussi pour iOS : la 17 doit être publiée sur les deux stores.

### 2026-12-14 — Business en vente

- App 1.8.1 (17) disponible sur le Play Store et l'App Store ; recettes faites le 13 décembre (production avec un compte gratuit sur Android, staging pour les employés).
- Sauvegarde préalable `manual/pos-2026-12-14T091954Z.dump.gpg`, copie vérifiée sur B2.
- `.env` : `MEMBERS_MIN_APP_BUILD=17` (ancien fichier : `.env.bak-2026-12-14T092042`, droits 600). `MIN_APP_BUILD` reste à 15.
- Déploiement de `abfdda4` à `21d6112` (PR #54 et #55), aucune migration (`c0c200c8fae6`). API `healthy`, `check-db-roles.sh` OK. Image précédente gardée : `pos-mobile-api:rollback-abfdda4`.
- Formules en vente : `discovery`, `starter`, `business` (4 000 FCFA). Pour la retirer : `on_sale=False` dans `plans.py`, puis déploiement ; les périodes payées gardent leurs droits.

### 2027-01-01 — paiement reçu sans demande (backoffice)

- Sauvegarde préalable `manual/pos-2027-01-01T163451Z.dump.gpg`.
- Déploiement de `b9c30cf` à `7bd1995` (PR #60 et #61), aucune migration. API `healthy`, `check-db-roles.sh` OK, aucune erreur au démarrage. Image précédente gardée : `pos-mobile-api:rollback-b9c30cf`.
- Nouvelle route `POST /admin/stores/{id}/payments` (ADR-0017, amendement du 1er janvier 2027) : 401 sans jeton admin. Backoffice à jour sur Netlify (PR #9 de `pos-backoffice`), bouton « Enregistrer un paiement reçu » sur la fiche d'une boutique.
- Aucun paiement enregistré par cette route au moment du déploiement.

### 2027-01-02 — activation des employés annoncée aux appareils

- Sauvegarde préalable `manual/pos-2027-01-02T102448Z.dump.gpg`, copie vérifiée sur B2.
- Déploiement de `7bd1995` à `c191f9d` (PR #63 et #64), aucune migration. API `healthy`, `check-db-roles.sh` OK, aucune erreur au démarrage. Image précédente gardée : `pos-mobile-api:rollback-7bd1995`.
- L'activation d'un employé augmente `roster_version` : il ne reste plus « à activer » sur les téléphones. Vérifié sur le staging avec l'app 1.9.0 (Android), pas rejoué en production.
- Les employés activés avant ce déploiement peuvent rester bloqués : le propriétaire change leur nom dans « Équipe », ce qui renvoie leur fiche aux téléphones.
- Déploiement lancé par `ssh … 'bash -s' < script` : `backup-now.sh` lit l'entrée standard et avale la suite du script. Lui donner `</dev/null`.

### À faire

- [x] Au déploiement de la formule Business en production : installer la ligne cron de `scripts/reconcile-plans.sh prod` dans la crontab de `deploy` (runbook, « Réconciliation horaire des formules »).
- [x] Avant le déploiement de la formule Business en production : générer `PIN_PEPPER` dans `.env` et le sauvegarder hors du serveur et de B2 (runbook, « Poivre des PIN »).
- [ ] Remplacer l'application key B2 (affichée en clair pendant la configuration de rclone) et supprimer l'ancienne — procédure « Remplacer la clé B2 » du runbook.
- [x] Autoriser l'IP du VPS dans Brevo (premier envoi refusé en 401). Vérifié le 2026-12-14 : 41 envois depuis le 1er décembre, 32 délivrés.
- [x] Renseigner `ANDROID_CERT_SHA256_FINGERPRINTS` (une première valeur sans guillemets a fait planter l'API au redémarrage : 502 jusqu'à correction).
- [x] Publier la 1.7.1 (15) sur le Play Store et l'App Store, puis `MIN_APP_BUILD=15`.
- [x] Publier la 1.8.1 (17) sur le Play Store et l'App Store.
- [x] Recette en production avec la 1.8.1 (connexion avec appareil, refresh, vente), et recette Business sur le staging (employé, PIN, vente, activité).
- [x] Quand la 1.8.1 (17) est disponible sur les deux stores et les recettes réussies : `MEMBERS_MIN_APP_BUILD=17`, puis PR `on_sale=True` pour Business.
- [ ] Quelques jours après, une fois les commerçants à jour : `MIN_APP_BUILD=17`.
- [ ] App : sur iPhone, le bouton « Mettre à jour » du blocage ouvre le Play Store au lieu de l'App Store (`update_required_gate.dart`).
- [x] Vérifier la première sauvegarde du cron dans `backup.log` (OK le 2026-12-01 et le 2026-12-02).

### Tests de restauration

| Date | Sauvegarde testée | Résultat |
| --- | --- | --- |
| 2026-11-30 | `manual/pos-2026-11-30T122448Z.dump.gpg` | OK (comptages identiques) |
