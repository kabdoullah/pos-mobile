# Conception sécurisée : employés, rôles et appareils partagés (Ma Caisse Business)

- **Date** : 2026-12-02
- **Statut** : décisions métier **validées** le 2026-12-02 (§1 bis) ; préparation de l'implémentation, avec les décisions complémentaires (RC-1, V-D1), les arbitrages en attente et les vérifications soumises à autorisation, au §20 ; décisions techniques TD-1 à TD-11 **validées** le 2026-12-02 (§19), avec leurs tests, leurs critères d'acceptation et les points qui demandent encore une vérification technique. Aucune ligne de code, migration, configuration ou ADR n'a été modifiée.
- **Base analysée** : backend `pos-mobile` à `main` (bb4b41c). La production tournait sur `0a706e6` lors des lectures du 2026-12-02 (code d'authentification identique, §20.7) ; la PR #28 y a été déployée le même jour (`d32f40f`) et app `pos-mobile-app` (dabb74a). `dabb74a` est la tête de la branche `fix/sync-caisse-ouverture-refusee`, alors en avance de 6 commits sur le `main` de l'app (`807895f`), fusionnée depuis (PR #37 de l'app, A1). Les références de l'app citées dans ce document viennent de cette branche (§20.3).
- **Révision du 2026-12-02** : la première version analysait `feat/business-off-sale` (8234f94), en retard de 8 commits sur `main`. Elle concluait à tort à un défaut de connexion sous `pos_app`, alors que `main` le corrige déjà (commit `e0d5822`) et que les logs de production montrent des connexions fonctionnelles (§2.1). Les sections 1, 2.1, 5.6, 7.2, 12, 13.1, 14, 15, 17, 19 et l'annexe B ont été corrigées en conséquence.
- **Documents d'entrée** : rapport d'audit `audit-multi-utilisateur.md` (2026-12-01), ADR 0002, 0003, 0006, 0007, 0008, 0010, 0011, 0012, 0013, 0015, 0016, 0017.
- **Exécutions** : requêtes et un script de connexion dans des transactions annulées (`ROLLBACK`) sur la base jetable `pos_test`, sous `pos_app` ; en production, lecture seule et autorisée des logs de l'API, de quatre réglages non secrets du conteneur (environnement, nom d'utilisateur de la base, `trusted_proxy_count`, `client_ip_header`) et du commit déployé (§2.1). Rien n'a été modifié ni redémarré.

Légende utilisée dans tout le document :

| Marque | Sens |
|---|---|
| **[Vérifié]** | lu dans le code, avec sa référence |
| **[Reproduit en test]** | observé sur `pos_test` sous `pos_app`, pas en production |
| **[Observé en prod]** | constaté dans les logs ou l'état du serveur de production, en lecture seule |
| **[Non confirmé en prod]** | plausible d'après le code, à vérifier sur le serveur |
| **DM-n** | décision **métier** validée le 2026-12-02 (§1 bis) |
| **TD-n** | décision **technique** validée le 2026-12-02 (§19) |
| **[Proposé]** | élément de conception de ce document qui n'est couvert par aucune décision DM ou TD ; il suit les décisions validées sans en ajouter |

---

## 1. Résumé exécutif

1. **La connexion sous `pos_app` fonctionne en production ; c'est l'angle mort des tests qui reste à corriger.** L'audit signalait que login et refresh ne trouvaient pas la boutique sous `pos_app`. C'est exact pour une branche en retard, mais `main` le corrige depuis le 2026-11-30 avec une fonction `SECURITY DEFINER`, `store_id_for_owner` (commit `e0d5822`). Ce correctif est déployé, et les logs de production montrent des jetons qui portent bien la boutique **[Observé en prod]**. Il reste deux points :
   - la plupart des tests tournent encore en superutilisateur (`get_db`), ce qui peut masquer un défaut du même type ;
   - la fonction n'a pas de `REVOKE … FROM PUBLIC`.

   C'est l'objet de la **phase 1**. La recherche des appartenances d'un compte, dont les employés auront besoin, reprendra ce même modèle `SECURITY DEFINER`.
2. **Quatre notions séparées, quatre mécanismes** :
   - **Appareil** (`store_devices`) : enrôlé par le propriétaire avec son mot de passe. Il détient un secret de rafraîchissement opaque, tourné à chaque usage et révocable.
   - **Personne dans la boutique** (`store_members`) : rôle, statut, PIN. Le compte `users` lié est facultatif.
   - **Authentification de la personne** : PIN à 6 chiffres. En ligne, il est vérifié par le serveur (Argon2id, blocage persistant). Hors ligne, il est vérifié sur l'appareil, contre un vérificateur local créé lors d'une vérification en ligne réussie.
   - **Autorisation** : une matrice de permissions fixe par rôle, dans le code backend. Le rôle est relu en base à chaque requête et réévalué à la synchronisation.
3. **Un `member_id` envoyé par l'app n'est pas une preuve.** C'est une **attestation d'un appareil enrôlé et non révoqué**. Le serveur la vérifie : appartenance à la boutique de l'appareil (garantie par une clé étrangère composite), statut, permission et position dans le temps. Un appareil compromis peut toujours attribuer une opération à un autre membre **actif** de la même boutique. Cette limite est explicite (§14) : aucune signature d'opération ne la lève sans secret propre à la personne, et un PIN à 6 chiffres n'en est pas un.
4. **La chronologie ne dépend pas de l'horloge du téléphone.** Chaque opération porte un **numéro de séquence d'appareil** (`device_seq`), strictement croissant. Le serveur enregistre des **points de contrôle** horodatés par sa propre horloge : la séquence atteinte par l'appareil et la version des membres qu'il a appliquée. Une opération d'un employé désactivé est ainsi classée sans ambiguïté dans l'un de trois cas : **antérieure prouvée** (acceptée), **fenêtre hors ligne** (acceptée et signalée au propriétaire) ou **postérieure à la connaissance** (refusée).
5. **Les migrations sont additives (expand/contract).** On ne réécrit aucune ligne immuable : ventes, retours, mouvements de stock et de caisse gardent leurs triggers. Chaque boutique reçoit un membre `owner` lié à son propriétaire actuel. Les anciennes versions de l'app continuent de fonctionner tant que la boutique n'a qu'un membre actif.
6. **Dix phases ordonnées.** Les phases 1 à 6 ne changent rien de visible pour les commerçants actuels. Les employés apparaissent en phase 7 (API) et 8 (app). Business ne sera remis en vente qu'après la phase 10.
7. **Le déclassement d'abonnement n'est pas un événement dans le code actuel.** Le plan effectif est calculé à la lecture, à partir des périodes payées (`subscriptions/service.py:116-121`), sans tâche planifiée. Pour respecter la règle « désactiver automatiquement au déclassement, réactiver seulement ceux-là au retour en Business », la conception ajoute un **motif de désactivation** (`manual` ou `plan_downgrade`) et une **réconciliation** idempotente, exécutée toutes les heures et sur les requêtes serveur importantes (TD-3), qui écrit ces changements comme de vrais événements (version des membres, journal). Voir §9.8.
8. **« Le caissier ne voit que ses ventes du jour » est garanti par le serveur, pas sur l'appareil.** Chaque appareil reçoit tout l'historique des ventes de la boutique (`sync/schemas.py:139-145`, app `pull_service.dart:135-143`), parce qu'un appareil partagé sert aussi au propriétaire. Sur l'appareil, la restriction est un filtre d'affichage ; le risque d'extraction de la base locale est accepté et documenté (TD-6, §18). Voir §16 bis.

---

## 1 bis. Décisions métier validées (2026-12-02)

Ces décisions **métier** sont **définitives** pour la V1. Le reste du document les applique. Les décisions **techniques** qui les mettent en œuvre sont distinctes : TD-1 à TD-11, validées elles aussi le 2026-12-02, au §19.

| # | Décision | Où elle est appliquée |
|---|---|---|
| **Authentification et PIN** | | |
| DM-1 | Le PIN d'un employé comporte exactement 6 chiffres | §6.4 |
| DM-2 | Le propriétaire autorise l'employé avant sa première activation | §6.1 (mécanisme : TD-1, code à usage unique) |
| DM-3 | L'employé choisit lui-même son premier PIN | §6.1 |
| DM-4 | Le PIN est vérifié par le serveur quand l'appareil est connecté | §6.2, §6.3 |
| DM-5 | Un employé doit s'être authentifié en ligne au moins une fois sur chaque appareil avant de l'utiliser hors ligne | §6.3 |
| DM-6 | Les PIN évidents sont refusés (répétitions, suites, dates prévisibles), avec des règles raisonnables et documentées, sans refuser toutes les dates | §6.4 |
| **Employés et appareils** | | |
| DM-7 | En V1, seul le propriétaire gère les employés et les appareils | §7.2, §8.1 |
| DM-8 | Une boutique peut utiliser plusieurs appareils, partagés entre les employés | §5.3, §7 |
| DM-9 | Pas de transfert de propriété en V1 | §5.2 |
| DM-10 | Un compte ne possède qu'une seule boutique active en V1 | §5.2 (`uq_store_members_user_single_store`) |
| **Sessions et sécurité** | | |
| DM-11 | Une session d'opérateur dure au maximum 12 h | §6.7 |
| DM-12 | Verrouillage après 5 min d'inactivité | §6.7 (valeur actuelle de l'app, `config.dart:53`) |
| DM-13 | La réinitialisation du mot de passe du propriétaire révoque tous les appareils de sa boutique | §7.5 |
| DM-14 | Les anciens refresh tokens restent échangeables pendant 60 jours après la publication de la nouvelle version | §9.7, §16.2 |
| DM-15 | Un employé peut travailler au plus 7 jours hors ligne | §9.4 |
| **Permissions du caissier** | | |
| DM-16 | Le caissier ne fait ni retours, ni entrées, ni sorties de caisse | §8.1 |
| DM-17 | Le caissier ne voit que ses propres ventes de la journée | §8.1 (limite : §16 bis, TD-6) |
| DM-18 | Au changement de caissier, l'app **propose** une passation de caisse, recommandée mais non obligatoire | §10 |
| **Désactivation et abonnement** | | |
| DM-19 | Les opérations enregistrées hors ligne par un employé désactivé entre-temps se synchronisent plus tard | §9.4 |
| DM-20 | Sur un appareil qui connaît déjà la désactivation, les nouvelles opérations de l'employé sont bloquées | §9.3, §9.4 |
| DM-21 | Les opérations hors ligne déjà en attente sont acceptées et signalées au propriétaire pour vérification | §9.4, §11 |
| DM-22 | Au passage de Business à une formule inférieure, tous les employés sont désactivés automatiquement, sauf le propriétaire | §9.8 |
| DM-23 | L'historique des employés et de leurs opérations est conservé | §5.2, §11 |
| DM-24 | Au retour en Business, seuls les employés désactivés par le déclassement sont réactivés automatiquement ; un employé désactivé manuellement ne l'est jamais | §5.2 (`disabled_reason`), §9.8 |

---

## 2. Constats de l'audit, revérifiés dans le code

### 2.1 Authentification et RLS

| # | Constat | Référence | Statut |
|---|---|---|---|
| C1 | Au login et au refresh, la boutique est cherchée hors contexte RLS (`DbSession`) par `StoreService.get_for_user` → `StoreRepository.get_by_owner_id` | `app/modules/auth/service.py:178-186`, `:188-223` ; `app/modules/stores/service.py` | [Vérifié] |
| C2 | La seule politique de lecture de `stores` pour un tenant est `id = current_setting('app.current_store_id')` : sans contexte, une requête directe ne voit aucune ligne | `alembic/versions/0001_initial_schema.py:162-168` | [Vérifié] |
| C3 | **Correctif en place sur `main`** : `get_by_owner_id` appelle d'abord `store_id_for_owner(owner_id)`, une fonction `SQL`, `STABLE`, `SECURITY DEFINER`, avec `search_path` figé, qui ne renvoie que l'identifiant. Elle pose ensuite `app.current_store_id` puis lit la boutique sous RLS. `create_for_user` pose aussi le contexte avant l'INSERT | `alembic/versions/c8e1f4a2b7d9_store_id_for_owner.py:37-46` ; `app/modules/stores/repository.py:25-45` ; `app/modules/stores/service.py:39,45` ; commit `e0d5822` (2026-11-30 16:06 UTC) | [Vérifié] |
| C3b | Sans ce correctif, le défaut se reproduit : le vrai `AuthService.login`, exécuté sous `pos_app` sur une base qui n'a pas la fonction, produit un jeton sans `store_id` ; une requête directe sur `stores` renvoie 0 ligne | script et requête du 2026-12-02 sur `pos_test`, transactions annulées | [Reproduit en test] |
| C3c | `store_id_for_owner` n'a **ni `REVOKE EXECUTE … FROM PUBLIC` ni `GRANT` ciblé** : tout rôle connecté peut obtenir l'identifiant de la boutique de n'importe quel `user_id`. L'exposition est faible (il faut connaître un `user_id`, et seul l'identifiant sort), mais ce n'est pas le moindre privilège | `alembic/versions/c8e1f4a2b7d9_store_id_for_owner.py` (aucune instruction `REVOKE`/`GRANT`) | [Vérifié] |
| C4 | Couverture de test : `tests/test_store_owner_lookup_rls.py` vérifie sous `pos_app` le login, l'absence de boutique, la création et la limitation à sa propre boutique. Mais l'angle mort général **demeure** : `override_get_db` fournit la session superutilisateur `pos`, et seul `override_get_tenant_db` passe en `pos_app`, quand le jeton porte un `store_id`. Toute autre route publique qui lirait une table tenant sans contexte échapperait aux tests | `tests/test_store_owner_lookup_rls.py:38-100` ; `tests/conftest.py:186-197` (inchangé sur `main`) | [Vérifié] |
| C5 | En production, les jetons de login et de refresh portent la boutique. `GET /stores/me` exige `store_id` dans le jeton : il répond 200 cinq secondes après un `POST /auth/login 200` (2026-12-02 11:14:08 → 11:14:13). `GET /sync/changes` répond 200 juste après un `POST /auth/refresh 200` (2026-12-02 13:29:56). Les seuls 401 précèdent un refresh, ce qui correspond à l'expiration normale du jeton d'accès. L'API tourne en `ENVIRONMENT=production` sous `pos_app`, version `0a706e6`, qui contient `e0d5822` | logs de l'API du 2026-12-01 16:12 au 2026-12-02 ; `app/modules/stores/router.py:37-40` | [Observé en prod] |
| C5b | Les logs ne remontent qu'au dernier démarrage du conteneur (2026-12-01 16:12 UTC). On ne sait pas si des connexions ont échoué entre la mise en service du VPS (2026-11-30) et le premier déploiement du correctif | rotation des logs Docker | [Non confirmé en prod] |
| C5c | Les journaux d'accès d'uvicorn montrent l'IP du proxy Caddy, ce qui est normal. Le limiteur, lui, lit la vraie IP du client dans `X-Forwarded-For` (`client_ip`), et la production le configure correctement (`trusted_proxy_count=1`). Il n'y a rien à corriger ; on note seulement que les logs techniques ne permettent pas de distinguer les clients | logs de l'API ; `app/core/rate_limit.py:101-119` ; configuration du conteneur | [Observé en prod] |
| C6 | `pos_app` a `SELECT, INSERT, UPDATE, DELETE` sur `users`, table **sans RLS** : une faille dans n'importe quelle route exposerait tous les comptes | `information_schema.role_table_grants` sur `pos_test` ; aucune politique sur `users` | [Reproduit en test] |
| C7 | Jeton d'accès de 60 min sans appareil ni rôle ; refresh JWT sans état de 30 jours, sans `jti`, **irrévocable** | `app/core/security.py:25-54` ; `app/core/config.py:35-36` | [Vérifié] |
| C8 | Le middleware ne vérifie ni `is_active` ni une révocation ; `get_tenant_db` vérifie seulement la suspension de la boutique | `app/core/middleware.py:23-40` ; `app/core/db.py:115-143` | [Vérifié] |
| C9 | Le reset du mot de passe ne révoque aucun jeton ; il n'existe aucun endpoint de déconnexion côté serveur | `app/modules/auth/service.py:254-264` | [Vérifié] |
| C10 | Le limiteur de débit est **en mémoire du process** et repart de zéro au redémarrage | `app/core/rate_limit.py:1-5` ; `scripts/entrypoint.sh:16` (un seul process uvicorn) | [Vérifié] |
| C11 | `DELETE /users/me` purge toute la boutique ; aucune vérification de rôle n'existe nulle part | `app/modules/auth/service.py:288-299` | [Vérifié] |

### 2.2 Synchronisation et attribution

| # | Constat | Référence | Statut |
|---|---|---|---|
| C12 | L'auteur d'une vente est **l'utilisateur du jeton au moment de la synchro** (commentaire du modèle : « Vendeur (utilisateur du JWT à la synchro) ») | `app/modules/sales/models.py:114-117` ; `app/modules/sync/router.py:31-43` ; `app/modules/sync/service.py:99-116` | [Vérifié] |
| C13 | Même chose pour les retours, l'ouverture, les mouvements et la clôture de caisse, et les mouvements de stock | `returns/service.py:111` ; `cash_register/service.py:147,231,299` ; `inventory/service.py:53,82,118,149,165` | [Vérifié] |
| C14 | La file locale `SyncQueue` ne porte aucune identité (ni auteur, ni appareil, ni séquence) | app `lib/database/app_database.dart:354-381` | [Vérifié] |
| C15 | L'app pousse d'abord (ouvertures de caisse, ventes, retours, mouvements, clôtures, catégories, produits), puis tire | app `lib/core/sync/sync_orchestrator.dart:257-285` | [Vérifié] |
| C16 | La mise à jour du stock est un lecture-modification-écriture en Python, malgré la docstring « delta atomique » : **mise à jour perdue** possible entre deux appareils | `app/modules/catalog/service.py:120-126` ; `app/modules/catalog/repository.py:117-137` | [Vérifié] |
| C17 | Le verrou `FOR UPDATE` sur la session de caisse existe à la clôture ; une session ouverte par appareil (index partiel) | `cash_register/repository.py:61-70` ; `cash_register/service.py:128-160,244-306` | [Vérifié] |

### 2.3 PIN et stockage local

| # | Constat | Référence | Statut |
|---|---|---|---|
| C18 | **Un seul PIN par appareil**, à 4 chiffres, PBKDF2-HMAC-SHA256 150 000 itérations, sel aléatoire, comparaison à temps constant | app `lib/core/storage/pin_storage.dart:11-120` ; `pin_login_page.dart:104-106` | [Vérifié] |
| C19 | Le blocage après 5 échecs se calcule avec `DateTime.now()` : **avancer l'horloge du téléphone lève le blocage** | app `pin_storage.dart:104,173` | [Vérifié] |
| C20 | `FlutterSecureStorage()` est utilisé avec ses options par défaut (Keystore sur Android, Keychain sur iOS) ; la sauvegarde Android est désactivée | app `pin_storage.dart:31` ; `android/app/src/main/AndroidManifest.xml:21-23` | [Vérifié] |
| C21 | Identifiant d'appareil `cash_device_id` (UUID v4 client) en stockage sécurisé, il survit à `wipeBusinessData` | app `lib/core/storage/device_id_storage.dart:1-25` | [Vérifié] |
| C22 | Dépendances disponibles : `crypto`, `flutter_secure_storage`, `drift`, `package_info_plus` côté app ; `pwdlib[argon2]` côté serveur. Aucune bibliothèque de clés matérielles (Keystore/Secure Enclave) | app `pubspec.yaml` ; `pyproject.toml:25` | [Vérifié] |

---

## 3. Décisions architecturales proposées

Ces choix de conception (AD) structurent le document. Ceux qui recoupent une décision validée en prennent le statut : AD-2b et TD-7 (fonctions `SECURITY DEFINER`), AD-3 et TD-11 (secret d'appareil rotatif), AD-4 et DM-4, DM-5, TD-2 (PIN vérifié par le serveur, Argon2id avec poivre), AD-10 et TD-5 (une session de caisse par appareil, passation par clôture puis ouverture). Les autres restent des propositions de conception [Proposé], cohérentes avec DM-1 à DM-24 et TD-1 à TD-11.

| # | Décision | Justification (code) | Alternative écartée |
|---|---|---|---|
| AD-1 | Une table d'appartenance **`store_members`**, distincte de `users` | `users.phone_number` est obligatoire et unique, l'email est exigé à l'inscription (ADR-0013), et `users` n'a pas de RLS (C6) : un caissier sans téléphone ni email ne peut pas être un `users` | faire de chaque employé un `users` (changement destructif de la table d'identité) |
| AD-2 | Un **membre `owner` par boutique**, créé par migration à partir de `stores.owner_id` ; `owner_id` est conservé jusqu'à la phase de contraction | `stores.owner_id` est utilisé partout (C1) ; une bascule progressive évite une coupure | supprimer `owner_id` tout de suite |
| AD-2b | **Recherche des appartenances au login par fonction `SECURITY DEFINER`**, sur le modèle de `store_id_for_owner`, qui renvoie seulement l'identifiant, avec `EXECUTE` réservé à `pos_app` | le modèle est déjà en production et testé sous `pos_app` (C3, C4) ; aucune variable de session de plus à protéger | variable `app.current_user_id` + politique RLS de recherche (proposée dans la première version, écartée : un second mécanisme pour le même besoin) |
| AD-3 | **Appareil enrôlé** (`store_devices`) avec un **secret de rafraîchissement opaque**, haché en base, tourné à chaque usage, avec détection de réutilisation | le refresh actuel est irrévocable (C7) ; le hachage SHA-256 d'un jeton aléatoire de 256 bits est déjà le modèle des liens de reset (`auth/service.py:256`) | paire de clés matérielle (nouvelle dépendance native, §7.4), refresh JWT avec liste noire |
| AD-4 | **Le PIN est vérifié par le serveur en ligne** (Argon2id + poivre), **et localement hors ligne**, contre un vérificateur créé sur l'appareil après une vérification en ligne réussie | blocage persistant côté serveur (le limiteur en mémoire ne suffit pas, C10) ; réinitialisation par le propriétaire ; aucun vérificateur cassable diffusé à tous les appareils ni présent dans les sauvegardes | garder « le PIN n'est jamais envoyé au backend » (§6.2) |
| AD-5 | **Rôles fixes** (`owner`, `manager`, `cashier`) et matrice de permissions **dans le code**, contrôlée par une dépendance FastAPI ; le rôle est relu en base à chaque requête | même schéma que `Feature`/`SubscriptionService.require` (ADR-0017) ; aucun rôle personnalisable demandé | permissions en base, politiques RLS par rôle |
| AD-6 | Chaque opération hors ligne porte **`member_id`, `device_id`, `device_seq`**, capturés à sa création ; l'attribution est vérifiée et **classée par séquence et points de contrôle serveur**, jamais par l'heure du téléphone | C12 à C15 | attribuer à l'envoi (situation actuelle), faire confiance à `created_at` client |
| AD-7 | **Clé étrangère composite `(store_id, member_id)`** sur toutes les colonnes d'auteur | la base garantit qu'un auteur appartient à la boutique de la ligne, même en cas de bogue applicatif | contrôle uniquement applicatif |
| AD-8 | **RLS = isolation entre boutiques uniquement.** Les rôles sont gérés par le backend | ADR-0002 ; des politiques par rôle compliqueraient chaque table sans protéger d'une autre boutique | RLS par rôle |
| AD-9 | **Journal métier** : on réutilise les tables qui portent un auteur ; `store_activity_log` (immuable) ne sert qu'aux événements sans table propre | évite la double écriture des ventes et des mouvements | journal universel dupliquant tout |
| AD-10 | **Une session de caisse par appareil** (ADR-0015 D1 inchangé), auteur porté par chaque opération | les verrous existants restent valides (C17) | session par personne (casse le modèle du tiroir) |
| AD-11 | **Incrément atomique du stock** en SQL (`SET current_stock = current_stock + :d RETURNING`) | C16 : plusieurs appareils rendent la mise à jour perdue probable | `FOR UPDATE` explicite (plus lourd, même effet) |

---

## 4. Architecture cible

### 4.1 Les quatre notions à ne pas confondre

| Notion | Question | Porté par | Prouvé par | Durée |
|---|---|---|---|---|
| **Identité de l'appareil** | quel appareil parle ? | `store_devices.id` (attribué par le serveur à l'enrôlement) | possession du secret de rafraîchissement d'appareil (tourné), puis du jeton d'accès émis pour lui | jusqu'à la révocation |
| **Identité de l'employé** | qui est cette personne dans la boutique ? | `store_members.id` | rien en soi : c'est un identifiant | permanente (jamais supprimée) |
| **Authentification de l'employé** | la personne devant l'écran est-elle bien ce membre ? | PIN : **en ligne** vérifié par le serveur (`auth_level = server`), **hors ligne** vérifié par l'appareil (`auth_level = device`) | Argon2id serveur ou vérificateur local | session d'opérateur (inactivité 5 min, maximum 12 h) |
| **Autorisation** | ce membre a-t-il le droit de faire cette opération ? | matrice `Role → Permission` du backend, avec le rôle relu en base | contrôle serveur à la requête, ou à la synchro pour le hors ligne | à chaque opération |

### 4.2 Diagramme global

```mermaid
flowchart LR
    subgraph Device["Appareil partagé (Flutter)"]
        UI["UI filtrée par permissions<br/>(confort, pas sécurité)"]
        OP["Session d'opérateur<br/>member_id courant"]
        PINL["Vérificateurs PIN locaux<br/>par membre (secure storage)"]
        Q["SyncQueue<br/>+ member_id, device_id, device_seq"]
        SEC["Secret d'appareil<br/>(Keystore / Keychain)"]
        UI --> OP
        OP --> PINL
        OP --> Q
    end

    subgraph API["Backend FastAPI"]
        MW["Middleware JWT<br/>store, device, member"]
        CTX["get_tenant_db étendu<br/>RLS + appareil non révoqué<br/>+ membre actif + rôle en base"]
        PERM["require_permission<br/>(matrice fixe)"]
        AUTH["auth : login, enrôlement,<br/>refresh tourné, PIN, step-up"]
        MEM["members : CRUD, PIN, version des membres"]
        DEV["devices : liste, révocation"]
        SYNC["sync : classement par<br/>device_seq + points de contrôle"]
        ACT["activity : journal + vue"]
        MW --> CTX --> PERM
    end

    subgraph DB["PostgreSQL (rôle pos_app)"]
        RLS["RLS par store_id"]
        T["store_members, store_devices,<br/>device_checkpoints, store_activity_log,<br/>colonnes d'auteur (FK composites)"]
        TRG["Triggers : immuabilité, anti-DELETE membres"]
    end

    SEC -- "refresh opaque" --> AUTH
    Q -- "POST /sync/*" --> SYNC
    OP -- "PIN en ligne" --> AUTH
    PERM --> MEM & DEV & SYNC & ACT
    API --> DB
```

### 4.3 Responsabilités par couche

- **PostgreSQL** : isolation entre boutiques (RLS), appartenance de l'auteur à la boutique (FK composites), immuabilité (triggers), unicité (un propriétaire actif, une caisse ouverte par appareil), incrément atomique du stock.
- **Backend** : seule autorité sur les appareils, les membres, le PIN en ligne, les jetons, les permissions, le classement des opérations hors ligne et le journal.
- **Flutter** : choix de l'opérateur, PIN hors ligne, capture de l'auteur et de la séquence à la création de chaque opération, file indépendante de l'opérateur, interface filtrée. **Rien de ce que fait l'app n'est une garantie pour le serveur.**

---

## 5. Modèle de données

### 5.1 Relations

```mermaid
erDiagram
    users ||--o{ store_members : "compte lié (facultatif)"
    stores ||--|{ store_members : "membres"
    stores ||--o{ store_devices : "appareils"
    store_members ||--o{ store_devices : "enrolled_by / revoked_by"
    store_devices ||--o{ device_checkpoints : "points de contrôle"
    store_members ||--o{ sales : "performed_by"
    store_devices ||--o{ sales : "device"
    store_members ||--o{ sale_returns : "performed_by"
    store_members ||--o{ cash_sessions : "opened_by / closed_by"
    store_members ||--o{ cash_movements : "performed_by"
    store_members ||--o{ stock_movements : "performed_by"
    store_members ||--o{ products : "updated_by"
    store_members ||--o{ store_activity_log : "actor / target"
    store_devices ||--o{ store_activity_log : "device"

    stores {
        uuid id PK
        uuid owner_id "conservé jusqu'à la contraction"
        bigint roster_version "nouveau"
    }
    store_members {
        uuid id PK
        uuid store_id FK
        uuid user_id FK "NULL si pas de compte"
        varchar display_name
        member_role role
        bool is_active
        text pin_hash "Argon2id poivré"
        int credential_version
        bigint roster_version
        timestamptz activated_at
        timestamptz disabled_at
        member_disabled_reason disabled_reason "manual | plan_downgrade"
    }
    store_devices {
        uuid id PK "attribué par le serveur"
        uuid store_id FK
        uuid installation_id "cash_device_id actuel"
        text refresh_hash
        bigint last_seq_head
        timestamptz revoked_at
    }
    device_checkpoints {
        uuid id PK
        uuid device_id FK
        bigint seq_head
        bigint roster_version
        timestamptz recorded_at "horloge serveur"
    }
    store_activity_log {
        uuid id PK "UUID client ou serveur"
        uuid actor_member_id FK
        uuid device_id FK
        varchar event_type
        jsonb details
        timestamptz recorded_at
    }
```

### 5.2 `store_members` [Proposé]

Esquisse SQL (référence pour la future migration, à écrire selon `.claude/rules/migrations-safety.md`) :

```sql
CREATE TYPE member_role AS ENUM ('owner', 'manager', 'cashier');
-- DM-24 : seul un employé désactivé par le déclassement est réactivable automatiquement.
CREATE TYPE member_disabled_reason AS ENUM ('manual', 'plan_downgrade');

ALTER TABLE stores ADD COLUMN roster_version BIGINT NOT NULL DEFAULT 1;
-- §9.8 : marqueur de la dernière réconciliation avec la formule (NULL = jamais déclassée).
ALTER TABLE stores ADD COLUMN members_plan_suspended_at TIMESTAMPTZ NULL;

CREATE TABLE store_members (
    id                     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id               UUID NOT NULL REFERENCES stores(id) ON DELETE RESTRICT,
    user_id                UUID NULL REFERENCES users(id) ON DELETE SET NULL,
    display_name           VARCHAR(80) NOT NULL CHECK (btrim(display_name) <> ''),
    role                   member_role NOT NULL,
    is_active              BOOLEAN NOT NULL DEFAULT true,
    pin_hash               TEXT NULL,             -- Argon2id(HMAC(poivre, PIN)) ; NULL = PIN à définir
    -- DM-2 / DM-3 : autorisation du propriétaire, puis PIN choisi par l'employé (mécanisme : TD-1)
    activation_code_hash   CHAR(64) NULL,         -- SHA-256 du code d'activation à usage unique
    activation_expires_at  TIMESTAMPTZ NULL,      -- horloge serveur
    activated_at           TIMESTAMPTZ NULL,      -- premier PIN défini ; NULL = jamais activé
    pin_failed_count       SMALLINT NOT NULL DEFAULT 0,
    pin_locked_until       TIMESTAMPTZ NULL,      -- horloge serveur
    credential_version     INTEGER NOT NULL DEFAULT 1,  -- +1 à chaque PIN défini ou réinitialisé
    roster_version         BIGINT NOT NULL,       -- stores.roster_version au dernier changement
    disabled_at            TIMESTAMPTZ NULL,
    disabled_roster_version BIGINT NULL,
    disabled_reason        member_disabled_reason NULL,
    disabled_by_member_id  UUID NULL,             -- NULL si disabled_reason = 'plan_downgrade'
    created_by_member_id   UUID NULL,
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_store_members_store_id_id UNIQUE (store_id, id),      -- cible des FK composites
    CONSTRAINT ck_store_members_disabled CHECK (
        (is_active AND disabled_at IS NULL AND disabled_roster_version IS NULL
             AND disabled_reason IS NULL)
        OR (NOT is_active AND disabled_at IS NOT NULL AND disabled_roster_version IS NOT NULL
             AND disabled_reason IS NOT NULL)),
    -- Le propriétaire n'est jamais désactivé par le déclassement (DM-22)
    CONSTRAINT ck_store_members_owner_not_plan_disabled CHECK (
        role <> 'owner' OR disabled_reason IS DISTINCT FROM 'plan_downgrade'),
    CONSTRAINT ck_store_members_owner_account CHECK (role <> 'owner' OR user_id IS NOT NULL),
    CONSTRAINT fk_store_members_disabled_by FOREIGN KEY (store_id, disabled_by_member_id)
        REFERENCES store_members(store_id, id),
    CONSTRAINT fk_store_members_created_by FOREIGN KEY (store_id, created_by_member_id)
        REFERENCES store_members(store_id, id)
);

CREATE INDEX ix_store_members_store ON store_members(store_id);
-- Un seul propriétaire actif par boutique
CREATE UNIQUE INDEX uq_store_members_one_owner ON store_members(store_id)
    WHERE role = 'owner' AND is_active;
-- Un compte au plus une fois par boutique
CREATE UNIQUE INDEX uq_store_members_store_user ON store_members(store_id, user_id)
    WHERE user_id IS NOT NULL;
-- V1 : un compte n'est membre actif que d'une seule boutique (DM-10, login sans choix de boutique)
CREATE UNIQUE INDEX uq_store_members_user_single_store ON store_members(user_id)
    WHERE user_id IS NOT NULL AND is_active;
-- Noms distincts parmi les membres actifs (sélecteur de profil, reçus)
CREATE UNIQUE INDEX uq_store_members_active_name ON store_members(store_id, lower(display_name))
    WHERE is_active;
```

Règles :

- **Unicité d'un employé dans la boutique** : `id` (technique) et nom affiché unique parmi les actifs. Deux homonymes doivent se distinguer (« Awa K. », « Awa D. »). Un membre désactivé libère son nom ; à la réactivation, un conflit renvoie 409.
- **Employé sans email ni téléphone** : `user_id` NULL. Il ne se connecte que par PIN, sur un appareil enrôlé.
- **Rôle** : modifiable par le propriétaire uniquement (DM-7, §8). Le rôle `owner` n'est ni attribuable ni retirable par l'API. Pas de transfert de propriété en V1 (DM-9).
- **Cycle de vie** : `créé` (par le propriétaire, `activated_at` NULL) → `activé` (premier PIN choisi par l'employé, DM-2/DM-3, §6.1) → `désactivé` (`manual` ou `plan_downgrade`) → éventuellement `réactivé`. Un membre créé mais jamais activé ne peut ouvrir aucune session.
- **Désactivation et réactivation** : `is_active`, `disabled_at`, `disabled_roster_version`, `disabled_reason`, puis l'opération inverse. Chaque changement incrémente `stores.roster_version` dans la même transaction (`UPDATE stores SET roster_version = roster_version + 1 RETURNING`). Cette ligne verrouillée sérialise aussi les modifications concurrentes des membres d'une même boutique.
- **Motif de désactivation (DM-22, DM-24)** :
  - le propriétaire qui désactive un membre écrit `manual`, **y compris** sur un membre déjà désactivé pour `plan_downgrade`, qui perd alors définitivement sa réactivation automatique ;
  - la réconciliation de formule (§9.8) n'écrit `plan_downgrade` que sur des membres actifs, et ne réactive que des membres en `plan_downgrade` ;
  - un membre `manual` n'est donc jamais réactivé automatiquement.
- **Conflit de nom à la réactivation automatique** : un employé désactivé libère son nom (`uq_store_members_active_name`). Pendant un déclassement, le propriétaire ne peut pas créer d'employé (`Feature.employees`), donc un conflit est quasi impossible. S'il survient, l'employé reste désactivé (motif inchangé) et le propriétaire est prévenu.
- **Historique** : un trigger `BEFORE DELETE` refuse la suppression, sauf pendant `purge_store` (même mécanisme `app.purging_store_id` que `cash_movements`, migration `b8f2d5a1c9e7:133`). Les FK d'auteur sont en `RESTRICT`.
- **Compte supprimé** : `user_id` passe à NULL (`SET NULL`). Le membre et son nom restent les auteurs de l'historique.
- **`ck_store_members_owner_account`** : le propriétaire garde un compte (mot de passe), seul moyen de l'authentification renforcée.

### 5.3 `store_devices` et `device_checkpoints` [Proposé]

```sql
CREATE TABLE store_devices (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),  -- 1 ligne = 1 enrôlement
    store_id              UUID NOT NULL REFERENCES stores(id) ON DELETE RESTRICT,
    installation_id       UUID NOT NULL,          -- cash_device_id de l'app (C21)
    name                  VARCHAR(60) NOT NULL,   -- « Tablette comptoir »
    platform              VARCHAR(16) NOT NULL CHECK (platform IN ('android', 'ios')),
    app_build             INTEGER NOT NULL,
    enrolled_by_member_id UUID NOT NULL,
    enrolled_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    refresh_hash          CHAR(64) NOT NULL,      -- SHA-256 hex du secret courant
    refresh_prev_hash     CHAR(64) NULL,          -- secret précédent, toléré pendant la période de grâce
    refresh_rotated_at    TIMESTAMPTZ NOT NULL,
    last_seen_at          TIMESTAMPTZ NOT NULL,
    last_seq_head         BIGINT NOT NULL DEFAULT 0,
    revoked_at            TIMESTAMPTZ NULL,
    revoked_by_member_id  UUID NULL,
    revoke_reason         VARCHAR(32) NULL,       -- owner_revoked, refresh_reuse, password_reset
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_store_devices_store_id_id UNIQUE (store_id, id),
    CONSTRAINT fk_store_devices_enrolled_by FOREIGN KEY (store_id, enrolled_by_member_id)
        REFERENCES store_members(store_id, id),
    CONSTRAINT fk_store_devices_revoked_by FOREIGN KEY (store_id, revoked_by_member_id)
        REFERENCES store_members(store_id, id)
);
CREATE INDEX ix_store_devices_store ON store_devices(store_id);
-- Une installation n'a qu'un enrôlement actif par boutique
CREATE UNIQUE INDEX uq_store_devices_active_installation ON store_devices(store_id, installation_id)
    WHERE revoked_at IS NULL;

CREATE TABLE device_checkpoints (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    store_id        UUID NOT NULL,
    device_id       UUID NOT NULL,
    seq_head        BIGINT NOT NULL,          -- dernière séquence allouée par l'appareil
    roster_version  BIGINT NOT NULL,          -- version des membres appliquée par l'appareil
    kind            VARCHAR(16) NOT NULL CHECK (kind IN ('contact', 'revocation_seen')),
    recorded_at     TIMESTAMPTZ NOT NULL DEFAULT now(),   -- horloge SERVEUR
    CONSTRAINT fk_device_checkpoints_device FOREIGN KEY (store_id, device_id)
        REFERENCES store_devices(store_id, id)
);
CREATE INDEX ix_device_checkpoints_device_time ON device_checkpoints(device_id, recorded_at);
CREATE INDEX ix_device_checkpoints_device_roster ON device_checkpoints(device_id, roster_version);
```

Choix :

- **Clé primaire attribuée par le serveur**, et non `installation_id`. Une ligne correspond à **un enrôlement** : réenrôler un appareil (après une révocation, une réinstallation ou une revente) crée un nouvel `id`, donc un **nouvel espace de séquences**. Les opérations restées en file sous l'ancien enrôlement restent classables avec les points de contrôle de cet ancien enrôlement. Un client ne peut pas non plus sonder l'existence d'un identifiant appartenant à une autre boutique.
- `cash_sessions.device_id` reste l'`installation_id` (ADR-0015 inchangée). Une colonne `cash_sessions.store_device_id` facultative fait le lien avec l'enrôlement.
- **Un point de contrôle n'est écrit que si `seq_head` ou `roster_version` a changé** : une ligne par synchronisation utile, et non par requête. Les lignes de plus de 180 jours peuvent être purgées, sauf pour les appareils qui ont encore des opérations non classées (à préciser en phase 6).

### 5.4 Colonnes d'auteur (ajouts, nullables) [Proposé]

| Table | Nouvelles colonnes | FK composite |
|---|---|---|
| `sales` | `performed_by_member_id`, `device_id`, `device_seq`, `auth_level` (`server`/`device`/`legacy`), `attribution_status`, `server_received_at` | `(store_id, performed_by_member_id) → store_members`, `(store_id, device_id) → store_devices` |
| `sale_returns` | mêmes colonnes | idem |
| `cash_sessions` | `opened_by_member_id`, `closed_by_member_id`, `store_device_id`, `open_device_seq`, `close_device_seq`, `attribution_status` | idem |
| `cash_movements` | `performed_by_member_id`, `device_id`, `device_seq`, `attribution_status` | idem |
| `stock_movements` | `performed_by_member_id`, `device_id` | idem |
| `products`, `categories` | `updated_by_member_id` (dernier auteur ; l'historique complet passe par le journal) | idem |

`attribution_status` prend l'une de ces valeurs :

- `verified` : membre actif et autorisé au moment prouvé de l'opération ;
- `offline_window` : opération créée hors ligne après une désactivation, une rétrogradation ou une révocation, mais avant que l'appareil le sache (§9.4) ;
- `legacy` : ancienne app, opération attribuée au propriétaire du jeton.

Les colonnes `created_by`, `opened_by` et `closed_by` (vers `users`) restent en lecture seule pour l'historique antérieur. **Aucun backfill** : les triggers d'immuabilité l'interdisent (ADR-0007, 0010, 0015), et l'historique se lit par `created_by → store_members.user_id` (§16.3).

### 5.5 `store_activity_log` [Proposé]

```sql
CREATE TABLE store_activity_log (
    id                UUID PRIMARY KEY,        -- UUID client (événement hors ligne) ou serveur
    store_id          UUID NOT NULL,
    actor_member_id   UUID NULL,               -- NULL : support plateforme ou système (réconciliation de formule, §9.8)
    target_member_id  UUID NULL,
    device_id         UUID NULL,
    device_seq        BIGINT NULL,
    event_type        VARCHAR(48) NOT NULL,
    details           JSONB NOT NULL DEFAULT '{}'::jsonb,   -- jamais de PIN, de mot de passe ni de jeton
    attribution_status VARCHAR(16) NOT NULL DEFAULT 'verified',
    recorded_at       TIMESTAMPTZ NOT NULL DEFAULT now(),   -- horloge serveur
    client_occurred_at TIMESTAMPTZ NULL,                    -- informatif uniquement
    CONSTRAINT fk_activity_actor FOREIGN KEY (store_id, actor_member_id) REFERENCES store_members(store_id, id),
    CONSTRAINT fk_activity_target FOREIGN KEY (store_id, target_member_id) REFERENCES store_members(store_id, id),
    CONSTRAINT fk_activity_device FOREIGN KEY (store_id, device_id) REFERENCES store_devices(store_id, id)
);
CREATE INDEX ix_activity_store_time ON store_activity_log(store_id, recorded_at DESC);
CREATE INDEX ix_activity_actor_time ON store_activity_log(actor_member_id, recorded_at DESC);
```

Le journal est immuable : un trigger refuse UPDATE et DELETE, sauf pendant `purge_store`, comme pour `sales`.

### 5.6 Politiques RLS [Proposé]

Toutes les nouvelles tables reçoivent les politiques standard : `ENABLE` + `FORCE ROW LEVEL SECURITY`, une politique `tenant_isolation` sur `store_id` et une politique de lecture `platform_admin_read` (modèle `a7c3e9f2b4d1_admin_audit_log.py:35,97`). En plus :

```sql
-- Recherche de l'appartenance active d'un compte au login, avant de connaître la boutique.
-- Même modèle que store_id_for_owner (c8e1f4a2b7d9), déjà en production : seuls les
-- identifiants et le rôle sortent ; la suite se lit sous RLS une fois le contexte posé.
CREATE FUNCTION active_membership_for_user(p_user_id uuid)
RETURNS TABLE (store_id uuid, member_id uuid, role member_role)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
    SELECT m.store_id, m.id, m.role
    FROM store_members m
    WHERE m.user_id = p_user_id AND m.is_active
$$;
REVOKE EXECUTE ON FUNCTION active_membership_for_user(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION active_membership_for_user(uuid) TO pos_app;

-- Même durcissement pour la fonction existante (C3c), dans la migration de la phase 1.
REVOKE EXECUTE ON FUNCTION store_id_for_owner(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION store_id_for_owner(uuid) TO pos_app;
```

`StoreRepository.get_by_owner_id` (`stores/repository.py:25-40`) devient une recherche par appartenance. Elle appelle la fonction, pose `app.current_store_id` par `set_store_context` (`stores/repository.py:42-45`), puis lit la boutique et le membre sous RLS. `store_id_for_owner` ne sert alors plus qu'à la purge ; on la supprime à la contraction, avec `stores.owner_id`. La fonction n'est appelée par `AuthService` qu'**après** la vérification du mot de passe.

Ordre de création du rôle, à respecter :

- **en production**, `pos_app` est créé à l'initialisation de la base, avant toute migration (`scripts/postgres-init/10-create-app-role.sh:25-39`) ;
- **dans les tests**, `alembic upgrade head` passe **avant** `CREATE ROLE pos_app` (`tests/conftest.py`, lignes 80 et 94 environ).

Le `GRANT EXECUTE` de la migration doit donc être conditionnel (`DO $$ … IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'pos_app') … $$`), et `conftest.py` doit ajouter `GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO pos_app` à ses droits. Sinon, les tests sous `pos_app` échouent après le `REVOKE … FROM PUBLIC`. `scripts/check-db-roles.sh` doit aussi vérifier `has_function_privilege('pos_app', 'active_membership_for_user(uuid)', 'EXECUTE')`.

Le refresh d'appareil n'a pas besoin de politique spéciale. Le secret est émis au format `<store_id>.<device_id>.<secret>` : le serveur pose `app.current_store_id` à partir du `store_id` annoncé, puis compare le haché. Un `store_id` mensonger ne donne accès à rien, puisque la RLS limite la recherche à cette boutique et que le haché ne correspond pas.

---

## 6. Authentification et PIN

### 6.1 Cycle de vie du PIN

| Étape | Déroulé | Où |
|---|---|---|
| **Création d'un employé** | le propriétaire, avec authentification renforcée (§6.7), crée le membre : nom et rôle. `pin_hash` NULL, `activated_at` NULL. Le membre existe mais ne peut ouvrir aucune session | `POST /stores/me/members` |
| **Autorisation de la première activation** (DM-2) | le propriétaire autorise l'activation. **Mécanisme validé (TD-1)** : un **code d'activation** de 8 chiffres, à usage unique, valable 24 h, généré par le serveur à la création (ou à la demande), affiché une seule fois au propriétaire et stocké haché (`activation_code_hash`, `activation_expires_at`). Le propriétaire le remet à l'employé | `POST /stores/me/members/{id}/activation` |
| **Premier PIN** (DM-3, DM-5) | l'employé, **sur un appareil enrôlé et en ligne**, sélectionne son profil, saisit le code d'activation, puis choisit son PIN (deux saisies). Le serveur vérifie le code (barème anti-force brute du §6.5, propre au code), contrôle la robustesse du PIN (§6.4), enregistre `pin_hash`, fixe `activated_at`, efface le code et renvoie un jeton d'opérateur. L'appareil crée alors son vérificateur local : cet appareil est utilisable hors ligne pour cet employé | `POST /auth/activate` |
| **Contrôle de robustesse** | côté serveur (autorité) et dans l'app (confort), §6.4 | serveur |
| **Stockage serveur** | `pin_hash = Argon2id(HMAC-SHA256(PIN_PEPPER, member_id ‖ PIN))` avec `pwdlib` (déjà utilisé pour les mots de passe). `credential_version` +1 | `store_members` |
| **Stockage local** | après chaque vérification en ligne réussie, l'appareil calcule son **vérificateur local** à partir du PIN qu'il vient de recevoir à l'écran : PBKDF2-HMAC-SHA256, sel aléatoire de 32 octets propre à l'appareil, itérations calibrées (≥ 150 000, code existant). Il l'enregistre en stockage sécurisé sous `pin:<member_id>` avec la `credential_version` | `flutter_secure_storage` |
| **Changement par l'employé** | en ligne, avec le PIN actuel ; mêmes règles de robustesse ; `credential_version` +1 | `PUT /members/me/pin` |
| **Réinitialisation (PIN oublié ou bloqué)** | le propriétaire, avec authentification renforcée, remet `pin_hash` à NULL et génère un **nouveau code d'activation**. L'employé choisit un nouveau PIN comme à la première activation : le propriétaire ne connaît jamais le PIN (DM-3). `credential_version` +1, `roster_version` +1. À la synchronisation suivante, les appareils effacent les vérificateurs locaux de version inférieure | `POST /members/{id}/pin/reset` |
| **Vérificateur local sur un autre appareil** (DM-5) | aucun transfert : la première connexion **en ligne** de l'employé sur cet appareil crée le vérificateur. Avant cela, l'appareil affiche « Connexion internet requise pour ce profil » | §6.3 |
| **PIN du propriétaire** (TD-10) | même mécanisme, sans code d'activation : le propriétaire s'authentifie par mot de passe. Le PIN local actuel à 4 chiffres (`pin_login_page.dart:104-106`) ne peut pas être converti. **Migration progressive** : à la première connexion en ligne après la mise à jour, l'app demande un PIN à 6 chiffres, enregistré par le serveur ; d'ici là, l'ancien PIN à 4 chiffres reste accepté hors ligne, sans jamais bloquer l'accès ; après la migration, il est effacé et refusé | phase 4 |

### 6.2 Pourquoi le serveur vérifie le PIN (changement d'une règle existante)

La règle actuelle « le PIN n'est jamais envoyé au backend » (`.claude/rules/mobile-conventions.md`) a été écrite pour un PIN de déverrouillage personnel, sur un appareil personnel. Avec des PIN individuels sur des appareils partagés :

| Critère | PIN vérifié **seulement en local** (proposition de l'audit, D7) | PIN vérifié **par le serveur en ligne + local hors ligne** (retenu : DM-4, TD-2) |
|---|---|---|
| Blocage contre la force brute | local uniquement, contournable sur un appareil compromis | **serveur, persistant** (`pin_failed_count`, `pin_locked_until`) en ligne ; local hors ligne |
| Nouvel appareil | il faut diffuser à tous les appareils un vérificateur cassable en quelques secondes (§6.6) | aucune diffusion : chaque appareil fabrique le sien après une vérification en ligne |
| Fuite de la base ou d'une sauvegarde B2 | vérificateurs PBKDF2 cassables hors ligne | Argon2id **poivré** : la base seule ne suffit pas (le poivre n'est que dans le `.env` du serveur, hors des sauvegardes) |
| Réinitialisation par le propriétaire | à distance, mais l'ancien vérificateur reste sur les appareils non synchronisés | idem, sans diffusion de vérificateur |
| Jeton d'accès lié au membre | émis sur la parole de l'appareil | émis après une preuve vérifiée par le serveur (`auth_level = server`) |
| Coût | aucun échange réseau | un appel à `POST /auth/operator` en ligne ; le PIN transite chiffré par TLS |

**Décision (DM-4, TD-2) : vérification serveur en ligne, locale hors ligne.** Côté serveur, `pin_hash = Argon2id(HMAC-SHA256(PIN_PEPPER, member_id ‖ PIN))`, poivre hors de la base. Il faudra une ADR, et la règle de `mobile-conventions.md` devra être modifiée. Le PIN n'est jamais journalisé ni stocké en clair, que ce soit côté serveur ou côté app.

**Décision validée (DM-5)** : un membre ne peut ouvrir une session **hors ligne** sur un appareil donné que s'il s'y est authentifié **en ligne au moins une fois** depuis son dernier changement de PIN.

### 6.3 Vérification en ligne et hors ligne

```text
Sélection du profil M, saisie du PIN P
├─ appareil en ligne ?
│   ├─ oui → POST /auth/operator {member_id: M, pin: P}   (jeton d'appareil requis)
│   │        serveur : appareil non révoqué, M actif dans la boutique de l'appareil,
│   │        M non bloqué, Argon2id OK → remise à zéro du compteur
│   │        → access token (store, device, member, auth_level=server)
│   │        app : recalcule le vérificateur local de M (version courante)
│   │        échec réseau en cours de route → bascule sur la branche hors ligne
│   └─ non → vérificateur local pin:M présent et credential_version à jour ?
│            ├─ non → « Connexion internet requise pour ce profil »
│            └─ oui → délai local respecté ? PBKDF2(P) == vérificateur ?
│                     → session d'opérateur (auth_level=device), sans appel réseau
```

### 6.4 Protection contre les PIN faibles (DM-1, DM-6)

Le serveur fait autorité : il refuse avec `422 PIN_TOO_WEAK` et un motif (`repeated`, `sequence`, `pattern`, `common`, `predictable_date`). L'app applique les mêmes règles pour prévenir l'utilisateur avant l'envoi. Le PIN a **exactement 6 chiffres** (`^[0-9]{6}$`).

| Règle | Exemples refusés | Taille approximative |
|---|---|---|
| R1 : un seul chiffre répété | `000000`, `777777` | 10 |
| R2 : suite croissante ou décroissante de pas 1 | `012345` … `456789`, `987654` … `543210` | 10 |
| R3 : motifs répétés `ABABAB`, `ABCABC`, `AABBCC`, `ABCCBA` | `121212`, `123123`, `112233`, `123321` | ≈ 3 000 (avec recouvrements) |
| R4 : liste figée des PIN les plus fréquents, versionnée dans le code | `159753`, `147258`, `789456`, `696969`, `520520` | quelques dizaines |
| R5 : **date prévisible sans connaître la personne** : date de l'année en cours ou de l'année précédente, aux formats `JJMMAA`, `AAMMJJ` et `MMJJAA` (date du jour, d'embauche, d'ouverture de la boutique) | `021226` le 2 décembre 2026 | ≈ 2 200 |
| R6 : jours symboliques, quelle que soit l'année : 1er janvier et 31 décembre (`0101AA`, `3112AA`, `AA0101`) | `010190`, `311299` | 300 |

**Ce qui reste autorisé, et pourquoi** : une date de naissance quelconque (`JJMMAA` d'une autre année, environ 36 000 combinaisons) n'est devinable que par quelqu'un qui connaît la personne. La refuser rejetterait environ 3,6 % des PIN, au prix d'une forte friction, pour un gain limité : le barème du §6.5 borne les essais en ligne, et l'attaque hors ligne (§6.6) casse de toute façon n'importe quel PIN. L'écran de choix du PIN **déconseille** d'utiliser sa date de naissance, sans l'interdire.

- Au total, les règles R1 à R6 refusent environ 0,6 % des 10⁶ combinaisons.
- « Année en cours » est évaluée avec l'**horloge du serveur**, au moment du choix du PIN, qui se fait toujours en ligne (DM-4, DM-5).
- Les règles sont dans une fonction pure, partagée par la validation de l'API ; l'app en garde une copie, couverte par des tests sur les mêmes cas.

**On ne contrôle pas l'unicité du PIN dans la boutique.** Répondre « ce PIN est déjà pris » révélerait le PIN d'un collègue, et l'unicité ne sert à rien puisque le profil est choisi avant la saisie du PIN.

### 6.5 Force brute et temporisation progressive [Proposé]

Le même barème vaut côté serveur (par membre, en base) et côté local (par membre et par appareil, en stockage sécurisé) :

| Échecs consécutifs | Attente avant l'essai suivant |
|---|---|
| 1 à 4 | aucune |
| 5 | 30 s |
| 6 | 1 min |
| 7 | 5 min |
| 8 | 15 min |
| 9 | 1 h |
| 10 et plus | **PIN bloqué** : réinitialisation par le propriétaire ; pour le propriétaire, connexion par mot de passe |

- **Serveur** : compteur en base (`pin_failed_count`, `pin_locked_until`), parce que le limiteur en mémoire repart de zéro au redémarrage (C10). S'ajoute le limiteur existant par IP et par appareil sur `POST /auth/operator`, contre le balayage de plusieurs membres. Le compteur est incrémenté **avant** la vérification, comme au login (`auth/router.py:89-92`). Les blocages sont écrits dans le journal.
- **Local** : correction de C19. La fin du blocage ne se calcule plus avec `DateTime.now()` seul. On garde le **temps restant** et on le décompte avec une horloge monotone. Après un redémarrage, le temps restant complet est réarmé ; si l'heure murale recule, on conserve le maximum des deux.
- **Un échec local n'est pas reporté au serveur** en v1. Un compteur fusionné demanderait un protocole de plus, pour un attaquant qui, de toute façon, a l'appareil en main (§6.6).

### 6.6 Attaque hors ligne sur la base locale : risques et limites

Scénario : un attaquant obtient une copie du stockage de l'app (appareil rooté ou jailbreaké, sauvegarde forcée, outil d'extraction).

| Élément | Exposition | Commentaire |
|---|---|---|
| Base Drift (ventes, produits, file) | **lisible en clair** | SQLite non chiffré (C20). Aucun secret d'authentification n'y est stocké : les vérificateurs PIN et les jetons sont en stockage sécurisé |
| Vérificateurs PIN (`flutter_secure_storage`) | chiffrés par une clé du Keystore Android ou du Keychain iOS | une copie des fichiers **sans** la clé matérielle est inutilisable. Sur un appareil rooté, en revanche, du code qui tourne sur l'appareil peut demander le déchiffrement |
| Une fois le vérificateur extrait | **le PIN est cassé presque instantanément** | 10⁶ combinaisons × 150 000 itérations PBKDF2 ≈ 1,5 × 10¹¹ itérations SHA-256. Sur un seul GPU grand public, cela prend de l'ordre de la minute. Passer à 6 chiffres multiplie le coût par 100 par rapport à 4, mais **ne suffit pas** contre une attaque hors ligne. Aucun réglage d'itérations raisonnable sur un téléphone d'entrée de gamme ne change cette conclusion |
| Secret d'appareil (refresh) | extractible sur un appareil rooté | la rotation et la détection de réutilisation (§7.3) révèlent un usage parallèle ; la révocation coupe l'accès |

**Ce que les protections apportent** : un vol de fichiers sans la clé matérielle, un appareil perdu verrouillé par son code système, ou un caissier curieux sans outils ne mènent à rien.

**Ce qu'elles n'apportent pas** : sur un appareil compromis (root), le PIN ne protège rien. Un PIN à 6 chiffres **identifie** un opérateur sur un appareil de confiance, il ne constitue pas un secret robuste. D'où les règles suivantes :

1. le PIN hors ligne ne donne jamais accès à une action sensible (§6.7) ;
2. le PIN cassé d'un collègue ne permet d'agir qu'avec les droits de ce collègue, et seulement sur les appareils de la boutique ;
3. la parade réelle est la **révocation de l'appareil** et la **réinitialisation des PIN** de la boutique (parcours §13.5).

Durcissements possibles plus tard, non retenus en v1 (YAGNI, nouvelle dépendance native) :

- HMAC du vérificateur par une clé non exportable du Keystore ou de la Secure Enclave. Le cassage devrait alors tourner sur l'appareil lui-même, à la vitesse du matériel sécurisé ;
- chiffrement de la base Drift (SQLCipher) ;
- attestation d'intégrité (Play Integrity, App Attest).

### 6.7 Sessions, changement d'opérateur et authentification renforcée

| Élément | Règle proposée | Existant |
|---|---|---|
| Jeton d'accès | 15 min (au lieu de 60), claims `store_id`, `dev` (appareil), `mid` (membre), `uid` (compte, facultatif), `alv` (`server`/`device`), `ver=2` | C7 |
| Session d'opérateur locale | verrouillage après 5 min d'inactivité (inchangé, DM-12) : le déverrouillage redemande le PIN **du même membre**, sans changer d'opérateur. **Durée maximale de 12 h** (DM-11) depuis l'ouverture par PIN, mesurée par l'horloge monotone de l'appareil (`elapsedRealtime`, insensible au changement d'heure), puis retour au choix du profil | `config.dart:53` |
| Session d'opérateur côté serveur (TD-8) | `POST /auth/operator` (et `/auth/activate`) émet des jetons signés portant `osid` (identifiant de session) et `osat` (heure serveur d'ouverture). Le renouvellement recopie ces claims sans les modifier ; le serveur refuse d'émettre ou d'accepter un jeton d'opérateur au-delà de `osat + 12 h` (`401 OPERATOR_SESSION_EXPIRED`). Pas de table de sessions. Les deux bornes, locale et serveur, s'appliquent ; la plus stricte gagne | nouveau |
| Changement d'opérateur | « Changer d'utilisateur » ou verrouillage → écran de **choix du profil** ; panier, brouillons et écran en cours vidés ; **file de synchro intacte** ; événement `operator_switched` mis en file. Si une caisse est ouverte sur l'appareil, l'app **propose** une passation (DM-18, TD-5, §10) avant d'afficher le choix du profil ; l'utilisateur peut la passer | `_resetStoreCache` (audit) |
| Opérateur hors ligne | jeton d'accès non renouvelable sans réseau : l'opérateur courant vit dans la session locale et est **recopié dans chaque opération** à sa création | |
| Retour du réseau | l'app rafraîchit le jeton de l'appareil puis demande `POST /auth/operator`. Faute de PIN en mémoire (il n'est jamais conservé), elle pousse la file avec un jeton **d'appareil** (`mid` absent) : c'est autorisé pour `/sync/*`, puisque chaque opération porte son propre auteur, vérifié | |
| **Authentification renforcée** du propriétaire | mot de passe du compte, **en ligne uniquement** → `POST /auth/step-up` → jeton `step_up` de 5 min, lié à l'appareil et au membre. Requis pour : gérer les membres (créer, changer de rôle, désactiver, réactiver, réinitialiser un PIN), enrôler et révoquer des appareils, l'abonnement, la suppression de la boutique, le changement d'email | modèle actuel : mot de passe dans le corps (`update_email`, `delete_me`) |
| Déconnexion de l'appareil | `POST /devices/me/unenroll` : révoque l'enrôlement ; refusée tant que la file n'est pas vide ou qu'une caisse est ouverte (extension de `cash_logout_guard`) | |

### 6.8 Keystore et Keychain

- **Android** : `flutter_secure_storage` 11 chiffre ses valeurs avec une clé du Keystore Android. `allowBackup=false` est déjà en place (C20).
- **iOS** : `KeychainAccessibility.first_unlock_this_device`. Le suffixe `_this_device` exclut les éléments des sauvegardes et des migrations vers un autre iPhone, ce qui évite qu'un appareil restauré hérite de l'enrôlement. **À noter** : contrairement à Android, le Keychain iOS **survit à la désinstallation**. Au premier lancement qui suit une réinstallation (marqueur absent dans les préférences de l'app), l'app doit purger les clés d'enrôlement et de PIN.
- Clés stockées : `device_refresh`, `device_id`, `pin:<member_id>` (vérificateur, sel, version), `pin_attempts:<member_id>`, `pin_lock_remaining:<member_id>`. Aucune dans Drift.

---

## 7. Gestion des appareils

### 7.1 Identité

- `installation_id` : l'UUID existant, `cash_device_id` (C21), généré à l'installation. Il n'est pas secret et ne prouve rien.
- `store_devices.id` : identifiant **d'enrôlement** attribué par le serveur. C'est lui qui figure dans les jetons et dans chaque opération.
- `device_seq` : compteur local strictement croissant pour un enrôlement donné (§9.2).

### 7.2 Enrôlement

- **Qui** : le propriétaire, avec téléphone et mot de passe, **en ligne**. En V1, seul le propriétaire enrôle un appareil (DM-7) ; ni un responsable ni un caissier ne le peuvent.
- **Requête** : `POST /auth/login` étendu (`installation_id`, `device_name`, `platform`, `app_build`).
- **Ce que fait le serveur** :
  - il trouve le membre actif lié au compte avec `active_membership_for_user` (§5.6), après la vérification du mot de passe ;
  - il pose `app.current_store_id` et crée la ligne `store_devices` ;
  - il génère un secret de 256 bits avec `secrets.token_urlsafe(32)` et en enregistre le haché SHA-256 ;
  - il renvoie `device_refresh`, un jeton d'accès (membre propriétaire, `alv=server`), la liste des membres actifs (noms, rôles, `credential_version`, sans aucun haché), la `roster_version` et `next_seq = 1`.
- **Plafond** : aucun nombre maximal d'appareils n'est imposé en v1. Le modèle permet de l'ajouter plus tard par formule (`PlanSpec`, ADR-0017) sans migration. Chaque enrôlement est journalisé.

### 7.3 Rafraîchissement, rotation et réutilisation

`POST /auth/device/refresh` reçoit `{refresh, seq_head, roster_version}`. Le serveur :

1. pose `app.current_store_id` à partir du préfixe du secret, puis charge l'appareil ;
2. si l'appareil est révoqué : `401 DEVICE_REVOKED`, et il enregistre un point de contrôle `kind = revocation_seen` (avec `seq_head`), qui sert au §9.4 ;
3. si le haché correspond au secret **courant** : rotation (nouveau secret, l'ancien passe dans `refresh_prev_hash`), puis il met à jour `last_seen_at`, `last_seq_head` et le point de contrôle ;
4. si le haché correspond au secret **précédent** et que la rotation date de moins de 2 minutes : nouvelle rotation (la réponse précédente a été perdue sur un réseau instable, cas fréquent hors ligne) ;
5. si le secret précédent arrive après la période de grâce, ou si un secret plus ancien est présenté : **réutilisation détectée**. L'appareil est révoqué (`refresh_reuse`), l'événement est journalisé et le propriétaire est alerté au prochain affichage ;
6. la réponse contient un jeton d'accès d'appareil (`mid` absent), la `roster_version`, le delta des membres et `min_next_seq`.

L'enrôlement expire après **60 jours sans contact** : il faut alors le refaire avec le mot de passe du propriétaire.

### 7.4 Authentification cryptographique de l'appareil : choix

| Option | Protège contre | Coût | Verdict v1 |
|---|---|---|---|
| Secret opaque tourné + détection de réutilisation | vol du secret suivi d'un usage parallèle (détecté), révocation immédiate | aucune dépendance ; même modèle que les liens de reset | **retenu (TD-11)** |
| Paire de clés non exportable (Keystore, Secure Enclave) + signature du refresh (preuve de possession) | vol du secret par copie de fichiers ou par une sauvegarde | plugin natif nouveau sur les deux plateformes ; inefficace contre du code exécuté sur un appareil rooté, qui peut demander la signature | **reporté** (durcissement, ADR distincte) |
| mTLS par appareil | idem | PKI, Caddy à reconfigurer, renouvellement | écarté |

### 7.5 Révocation

- **Qui** : le propriétaire, avec authentification renforcée. Route : `POST /devices/{id}/revoke`. Elle fixe `revoked_at`, `revoked_by_member_id` et `revoke_reason`, et journalise.
- **Effet en ligne** : le contrôle de `get_tenant_db` (§8.2) refuse **la requête suivante**, au plus tard à l'expiration du jeton d'accès (15 min) si la vérification par requête était un jour mise en cache. Le refresh est refusé immédiatement.
- **Effet hors ligne** : **aucun avant le prochain contact** ; c'est une limite inhérente. L'appareil continue de fonctionner hors ligne. Le premier contact suivant (refresh) est refusé, ce qui enregistre `revocation_seen`. L'app affiche alors « Appareil révoqué », bloque toute nouvelle opération et **conserve la file**.
- **Opérations en attente sur un appareil révoqué** : elles ne peuvent être envoyées qu'après un **réenrôlement explicite par le propriétaire** (mot de passe), avec l'option « Récupérer les opérations en attente ». Elles sont alors classées selon le §9.4 avec les points de contrôle de l'**ancien** enrôlement. Un appareil perdu ou volé n'enverra rien, et ses opérations non synchronisées sont perdues, comme aujourd'hui (ADR-0011).
- **Caisse ouverte sur un appareil révoqué** : clôture à distance (`cash.remote_close`, §10).
- **Reset du mot de passe du propriétaire** (DM-13, TD-4) : révoque tous les appareils de la boutique (`revoke_reason = password_reset`) **et toutes les sessions antérieures** : `users.password_changed_at` est fixé ; tout jeton sans `iat` (format actuel) est refusé dès que cette date existe, et tout jeton avec `iat ≤ password_changed_at` aussi, au refresh comme sur toutes les routes protégées (dépendance d'authentification commune, y compris `POST /stores`, qui n'utilise pas `get_tenant_db`). Un mot de passe compromis a pu servir à enrôler un appareil inconnu. Détail et historique des jetons : §19, TD-4.

### 7.6 Traçabilité

- `store_devices` : `enrolled_at`, `enrolled_by`, `last_seen_at`, `app_build` et révocation.
- Journal : `device_enrolled`, `device_revoked`, `device_refresh_reuse`, `operator_switched`, `pin_locked`.
- Écran propriétaire « Appareils » : nom, dernière activité, version de l'app et bouton de révocation.
- Logs techniques (structlog) : identifiants seulement, ni secret ni PIN.

---

## 8. Autorisations et permissions

### 8.1 Matrice [Proposé]

Les permissions sont déclarées une seule fois dans le code, sous forme d'énumération et de matrice figée, sur le modèle de `subscriptions/plans.py`. Une action doit être permise **par le rôle ET par la formule** (ADR-0017).

| Permission | Clé | owner | manager | cashier |
|---|---|:-:|:-:|:-:|
| Effectuer une vente | `sales.create` | ✔ | ✔ | ✔ |
| Consulter ses propres ventes | `sales.view_own` | ✔ | ✔ | ✔ ses ventes de la journée uniquement (DM-17 ; filtrage dans l'interface et par le serveur, TD-6) |
| Consulter l'historique de toutes les ventes | `sales.view_all` | ✔ | ✔ | ✘ |
| Effectuer un retour | `returns.create` | ✔ | ✔ | ✘ (DM-16) |
| Ouvrir une session de caisse | `cash.open` | ✔ | ✔ | ✔ |
| Fermer une session de caisse (comptage à l'aveugle, ADR-0016) | `cash.close` | ✔ | ✔ | ✔ |
| Entrée ou sortie d'espèces | `cash.movement` | ✔ | ✔ | ✘ (DM-16) |
| Consulter les mouvements de caisse | `cash.view` | ✔ | ✔ | sa session uniquement |
| Clôturer à distance la caisse d'un autre appareil | `cash.remote_close` | ✔ | ✔ | ✘ |
| Gérer les produits (créer, modifier, prix, supprimer) | `catalog.edit` | ✔ | ✔ | ✘ |
| Ajuster le stock | `stock.adjust` | ✔ | ✔ | ✘ |
| Consulter les rapports | `reports.view` | ✔ | ✔ | ✘ |
| Consulter l'activité des employés | `activity.view` | ✔ | ✔ | ✘ |
| Gérer les employés (créer, désactiver, PIN) | `members.manage` | ✔ | ✘ (DM-7) | ✘ |
| Modifier les rôles (= « les permissions ») | `members.assign_role` | ✔ | ✘ | ✘ |
| Enrôler un appareil | `devices.enroll` | ✔ | ✘ (DM-7) | ✘ |
| Révoquer un appareil | `devices.revoke` | ✔ | ✘ | ✘ |
| Paramètres de la boutique (profil, logo, reçus) | `store.settings` | ✔ | ✘ | ✘ |
| Abonnement | `subscription.manage` | ✔ | ✘ | ✘ |
| Supprimer la boutique ou le compte | `store.delete` | ✔ | ✘ | ✘ |

Règles transversales :

- Personne ne peut modifier, désactiver ou rétrograder le membre `owner` par l'API.
- « Modifier les permissions » se résume à changer le rôle d'un membre, et c'est réservé au propriétaire. Aucune permission individuelle en v1. Si le besoin apparaît, une table de dérogations s'ajoutera sans toucher aux routes.

### 8.2 Contrôle centralisé côté backend

- `app/core/permissions.py` contient le code pur : `Role`, `Permission` et `ROLE_PERMISSIONS: dict[Role, frozenset[Permission]]`. Il n'importe aucun module, ce qui respecte la règle de découplage.
- `get_tenant_db` (`core/db.py:128`) est **étendu**, puisqu'il porte déjà les contrôles par requête (suspension). Une seule requête indexée vérifie que l'appareil n'est pas révoqué et que le membre est actif, et lit le **rôle en base**. Le résultat est placé dans `request.state.ctx = RequestContext(store_id, device_id, member_id, role, auth_level)`.
- `require_permission(Permission.X)` (dans `core/dependencies.py`) lève `ForbiddenError` (code `PERMISSION_DENIED`) si la permission manque. `require_step_up()` vérifie le jeton de step-up.
- **Test de couverture des routes** (phase 5) : un test parcourt `app.routes` et échoue si une route métier n'a ni `require_permission` ni une inscription explicite dans une liste de routes publiques. Une nouvelle route ne peut donc pas être oubliée.
- Les routes `/sync/*` vérifient la permission **opération par opération**, selon le rôle applicable à l'opération (§9.4), et non selon le jeton.

### 8.3 Cohérence entre l'app et le serveur

- Le serveur envoie au membre courant **la liste de ses permissions** (et non le rôle seul), avec la `roster_version` : dans la réponse de `POST /auth/operator`, du refresh, et dans la phase `members` de `GET /sync/changes`. L'app masque ce qui n'y figure pas.
- Un `403 PERMISSION_DENIED` déclenche une resynchronisation des membres : l'interface se corrige d'elle-même.
- Hors ligne, l'app applique les permissions en cache. Le serveur les **réévalue à la synchronisation** (§9.4) : l'interface locale ne fait jamais autorité.
- L'app ne contient **aucune matrice** en dur, seulement les clés. Un changement de matrice ne demande donc pas de publier une nouvelle version.

---

## 9. Synchronisation hors ligne et attribution des opérations

### 9.1 Enveloppe d'une opération

Chaque entité mise en file (vente, retour, ouverture, mouvement et clôture de caisse, produit, catégorie, événement de journal) reçoit, **dans la même transaction Drift que sa création** :

| Champ | Source | Rôle |
|---|---|---|
| `id` | UUID v4 client (existant) | idempotence |
| `performed_by_member_id` | opérateur de la session locale **au moment de la création** | attribution |
| `device_id` | `store_devices.id` de l'enrôlement courant | portée de la séquence |
| `device_seq` | compteur local +1 | chronologie fiable |
| `auth_level` | `server` si la session d'opérateur vient d'un `POST /auth/operator`, `device` si elle vient d'un PIN local | qualité de l'attribution |
| `client_created_at` | horloge du téléphone | **informatif uniquement** (affichage, reçus) |

Ces champs sont ajoutés aux tables locales (migration Drift 11 → 12) **et** à la charge utile JSON. La file ne dépend plus jamais de l'opérateur : changer d'opérateur ne la vide pas, ne la filtre pas et ne la réécrit pas.

### 9.2 Le compteur `device_seq`

- Il est stocké dans une table Drift `device_state(device_id, next_seq)`, que `wipeBusinessData` ne doit pas effacer, et incrémenté dans la transaction qui crée l'opération. Il est strictement croissant et ne revient jamais en arrière, même si l'heure change.
- Le serveur renvoie `min_next_seq = last_seq_head + 1` à chaque contact. L'app retient `max(local, min_next_seq)`, ce qui la protège d'un effacement local accidentel.
- Après une réinstallation ou un réenrôlement, le nouvel `device_id` ouvre un nouvel espace de séquences.

### 9.3 Points de contrôle

Chaque requête de synchronisation (refresh, `/sync/*`, `GET /sync/changes`) envoie deux en-têtes : `X-Device-Seq-Head`, la dernière séquence allouée, et `X-Roster-Version`, la version des membres **appliquée**. Quand l'une des deux valeurs a changé, le serveur écrit `device_checkpoints(seq_head, roster_version, recorded_at = now() serveur)`.

L'app **applique** une nouvelle version des membres de façon atomique :

1. effacer les vérificateurs PIN des membres désactivés ou réinitialisés ;
2. mettre fin à la session de l'opérateur courant s'il est concerné ;
3. mettre à jour les permissions en cache ;
4. **ensuite seulement**, annoncer la nouvelle version dans `X-Roster-Version`.

Dès que l'app a appliqué la version qui désactive un membre, elle ne peut plus créer d'opération en son nom : c'est l'exigence « empêcher la création de nouvelles opérations dès que l'appareil peut vérifier le statut ».

**Ordre au retour du réseau** (modifie C15) : refresh de l'appareil → **application immédiate** du delta des membres reçu dans la réponse → push de la file → pull. L'employé désactivé est arrêté avant même l'envoi de la file.

### 9.4 Classement d'une opération (désactivation, rétrogradation, révocation)

Pour une opération `o` du membre `M`, venue de l'appareil `D` avec la séquence `s` :

- `Td` = heure **serveur** de l'événement : désactivation manuelle de `M`, désactivation pour déclassement (`Td` = fin des droits Business, lue sur `subscriptions.expires_at`, §9.8), changement de rôle de `M` ou révocation de `D` ;
- `Vd` = `roster_version` créée par cet événement ;
- **`h0`** = plus grand `seq_head` parmi les points de contrôle de `D` enregistrés **avant `Td`** : à `Td`, l'appareil avait déjà atteint au moins `h0` ;
- **`h1`** = `seq_head` du **premier** point de contrôle de `D` avec `roster_version ≥ Vd` (ou `kind = revocation_seen` pour une révocation) : à ce moment-là, l'appareil savait.

| Condition | Classement | Décision |
|---|---|---|
| `s ≤ h0` | **antérieure prouvée** : créée avant l'événement | acceptée, `attribution_status = verified`, évaluée avec l'**ancien** rôle |
| `h0 < s` et (`h1` inconnu ou `s ≤ h1`) | **fenêtre hors ligne** : créée après l'événement, sans que l'appareil le sache | **acceptée et signalée** (`offline_window`), évaluée avec l'**ancien** rôle, listée au propriétaire dans « Opérations à vérifier » |
| `s > h1` | **postérieure à la connaissance** : l'appareil savait | **refusée** (`rejected`, `member_disabled` / `permission_denied` / `device_revoked`). Ce cas n'arrive qu'avec une app modifiée ou défaillante : il est journalisé comme anomalie de sécurité |

Propriétés :

- **Aucune horloge du téléphone n'intervient.** `Td` et `recorded_at` viennent du serveur, `s` d'un compteur monotone. Avancer ou reculer l'heure du téléphone ne change aucun classement.
- **L'historique n'est jamais supprimé.** Les opérations antérieures et celles de la fenêtre arrivent normalement, conformément à la décision métier.
- **La fenêtre est bornée** par le premier contact de l'appareil après l'événement. Un appareil qui ne se reconnecte jamais ne pose pas de problème d'attribution, puisqu'il n'envoie rien.
- **Durée maximale hors ligne** (DM-15) : au-delà de 7 jours sans contact réussi, mesurés à la fois par l'horloge monotone et par l'horloge murale (le maximum des deux, durée monotone cumulée et sauvegardée, TD-9), l'appareil refuse toute nouvelle session d'opérateur hors ligne, sauf celle du propriétaire. La fenêtre a ainsi une durée maximale ; un recul de l'horloge combiné à un redémarrage ne fait gagner que la durée pas encore sauvegardée (quelques minutes). La limite reste appliquée par l'appareil : le serveur, lui, classe les opérations par séquence (§9.4).
- Les rôles successifs d'un membre se retrouvent dans `store_activity_log` (`member_role_changed`, avec l'ancien rôle, le nouveau et `roster_version`). Aucune table d'historique supplémentaire n'est nécessaire.

### 9.5 Validation serveur, opération par opération

L'ordre des contrôles est le suivant. Le premier refus est définitif (`rejected` + `error_code`), dans le SAVEPOINT existant (`sync/service.py:99-116`).

1. **Idempotence** : l'UUID existe déjà → `already_exists`. Si le contenu diffère, conflit d'idempotence ; c'est le mécanisme existant (ADR-0015).
2. **Appareil** : `o.device_id` doit être l'appareil du jeton, ou un ancien enrôlement de la **même installation** réenrôlé par le propriétaire (§7.5). Sinon `device_mismatch`.
3. **Appartenance** : la FK composite `(store_id, performed_by_member_id)` garantit l'appartenance à la boutique ; une violation donne `member_not_in_store`.
4. **Classement** du §9.4 → décision et rôle applicable.
5. **Permission** du rôle applicable (§8.1), puis **formule** (`SubscriptionService.require`, inchangé).
6. **Règles métier** existantes (session de caisse, quantités de retour, etc.).

**L'argent encaissé n'est jamais perdu silencieusement.** Une vente ou un retour refusé reste visible localement dans un écran « Opérations refusées » (statut `rejected` de la file, déjà présent, C14), avec son motif, pour le propriétaire. Il n'est jamais renvoyé automatiquement.

### 9.6 Signature cryptographique des opérations : analyse

| Ce qu'on voudrait prouver | Avec quoi | Conclusion |
|---|---|---|
| « L'opération vient d'un appareil enrôlé » | jeton lié à l'appareil, sur TLS | **déjà prouvé** par le canal ; une signature par opération n'ajoute qu'une non-répudiation au niveau de l'appareil, utile seulement avec une clé matérielle (§7.4) |
| « L'opération a été faite par le membre M » | un secret que **seul M** détient | **impossible hors ligne avec un PIN** : une clé dérivée d'un PIN à 6 chiffres se casse en secondes (§6.6), et l'appareil qui vérifie le PIN connaît de toute façon de quoi le reproduire. Une signature fondée sur le PIN donnerait une **fausse assurance** |
| « L'opération n'a pas été modifiée après coup » | chaîne de hachage par appareil | utile contre l'altération de la file sur un appareil compromis, mais l'attaquant qui contrôle l'appareil peut aussi bien créer des opérations fausses dès le départ. Gain faible pour un coût réel (ordre strict d'envoi, blocage si un maillon est rejeté) |

**Décision : pas de signature par opération en v1.** L'attribution repose sur l'attestation de l'appareil enrôlé, les contrôles serveur du §9.5, la FK composite et le niveau `auth_level`. La limite est documentée : **un appareil compromis peut attribuer des opérations à un autre membre actif de sa boutique.** La détection passe par le journal (changements de profil, `auth_level = device` majoritaire, anomalies `s > h1`) et la parade par la révocation de l'appareil.

### 9.7 Compatibilité avec les anciennes versions et les anciennes données

| Cas | Comportement |
|---|---|
| Ancienne app (charge utile sans `performed_by_member_id`) dans une boutique **à un seul membre actif** | attribuée au membre lié à l'utilisateur du jeton, `attribution_status = legacy`. C'est exact, puisqu'il n'y a qu'une personne |
| Ancienne app dans une boutique **à plusieurs membres actifs** | `426 UPGRADE_REQUIRED` sur `/sync/*` : aucune attribution silencieusement fausse |
| Création du premier employé | refusée (`409 DEVICES_OUTDATED`) tant qu'un appareil actif de la boutique a un `app_build` antérieur à la version qui gère les membres |
| Entrées déjà en file au moment de la mise à jour de l'app | charge utile sans auteur → cas `legacy` ; **on ne réécrit pas la file** |
| Historique en base (avant migration) | inchangé ; lecture via `created_by → store_members.user_id` (§16.3) |
| Refresh JWT actuels (sans état) | acceptés pendant une période de transition, **uniquement** sur `POST /devices/enroll`, pour échanger le jeton contre un enrôlement sans redemander le mot de passe ; refusés après la date de fin de transition (DM-14, 60 jours) |

### 9.8 Déclassement et réactivation de l'abonnement Business (DM-22 à DM-24)

**Constat dans le code** : aucun événement ne signale la fin d'un abonnement. Le plan effectif est recalculé à chaque appel, à partir des périodes payées (`SubscriptionService.effective_plan`, `subscriptions/service.py:116-121`, `_best` l. 98-102). Une période se termine par sa date `expires_at`, et une nouvelle période naît d'une validation par l'admin (`approve`, l. 330-356). Il n'y a ni tâche planifiée ni file de travaux dans l'API (`scripts/entrypoint.sh` : un seul process uvicorn).

**Mécanisme validé (TD-3) : réconciliation idempotente, exécutée automatiquement toutes les heures et vérifiée sur les requêtes serveur importantes** :

1. `MemberService.reconcile_plan(store_id)` compare le plan effectif (`Feature.employees` permis ou non) avec `stores.members_plan_suspended_at`.
2. **Déclassement constaté** (Business perdu et marqueur NULL), dans une seule transaction qui verrouille `stores` :
   - chaque membre actif non propriétaire passe à `is_active = false`, `disabled_reason = 'plan_downgrade'` ;
   - `disabled_at` = fin des droits Business (`expires_at` de la dernière période Business), lue côté serveur ;
   - `roster_version` est incrémentée une fois, `members_plan_suspended_at = now()` ;
   - un événement `members_plan_suspended` est journalisé, avec la liste des membres.
3. **Retour en Business constaté** (Business permis et marqueur non NULL) : seuls les membres en `plan_downgrade` sont réactivés, puis `roster_version` +1, marqueur remis à NULL et événement `members_plan_restored`. Les membres en `manual` ne sont jamais touchés (DM-24).
4. **Déclencheurs**, tous côté serveur :
   - **une tâche automatique toutes les heures**, qui traite les boutiques dont l'état Business a changé, même sans activité (mode d'exécution et accès sous RLS : points à vérifier, §19 TD-3) ;
   - **les requêtes serveur importantes** : login, refresh d'appareil, `/auth/operator`, `/auth/activate`, chaque envoi `/sync/*`, la gestion des membres et la validation d'un paiement par l'admin (`approve`, pour réactiver aussitôt). Les autres requêtes ne déclenchent pas la réconciliation.

   Comme tout envoi de synchronisation la déclenche, aucun appareil ne peut pousser d'opérations sans que la réconciliation ait eu lieu juste avant ; la tâche horaire garantit en plus qu'une boutique inactive est traitée en moins d'une heure.
5. **Opérations hors ligne** : le déclassement est un événement de désactivation comme les autres (§9.4). Les opérations créées après la fin des droits, mais avant que l'appareil le sache, sont acceptées et signalées (DM-19, DM-21) ; celles créées après sont refusées (DM-20).
6. **Côté app** : un membre réactivé doit se reconnecter **en ligne** sur chaque appareil, puisque ses vérificateurs locaux ont été effacés lors de la désactivation (DM-5).
7. **Tolérance hors ligne existante** : le serveur évalue déjà les droits de formule d'une opération à sa date client, si elle a moins de 7 jours (`OFFLINE_GRACE`, `subscriptions/service.py:49,119`). Cette date est fournie par le téléphone. Elle ne sert pas à classer les opérations des employés désactivés : ce classement repose sur la séquence de l'appareil et les points de contrôle serveur (§9.4).

---

## 10. Sessions de caisse et concurrence

| Sujet | Règle proposée |
|---|---|
| Modèle | **une session par appareil** (ADR-0015 D1 et index partiel existants, inchangés). Le tiroir est physique, et la session suit le tiroir, pas la personne |
| Ouverture et clôture | `opened_by_member_id` et `closed_by_member_id` capturés à l'opération (§9.1). Un caissier peut ouvrir et fermer (clôture à l'aveugle, ADR-0016) |
| Mouvements d'espèces | `performed_by_member_id` par mouvement ; `cash.movement` réservé à owner et manager (DM-16) |
| Ventes et retours | auteur par opération ; le reçu affiche `store_members.display_name` (amende ADR-0008) |
| Changement d'opérateur en cours de session | **autorisé sans clôture** (DM-18). Le tiroir reste ouvert et chaque opération garde son auteur. Le rapport de clôture détaille les encaissements en espèces **par membre** |
| **Passation de caisse** (DM-18, TD-5) | proposée par l'app à chaque changement de caissier quand une caisse est ouverte, **jamais imposée**. La passation consiste à **clôturer** la session du sortant (clôture à l'aveugle, écart calculé par le serveur) puis à **ouvrir une nouvelle session** pour l'entrant : l'écart de chaque session est imputable à une seule personne. Le **transfert du fond** est distinct et **facultatif** : l'entrant saisit son propre fond d'ouverture, qui n'est pas nécessairement égal au montant de clôture précédent, et cette différence n'est pas un écart (§19, TD-5). Trois choix : « Clôturer et rouvrir », « Continuer sans passation » ou « Annuler ». Le choix « Continuer sans passation » est journalisé (`cash_handover_skipped`, sortant, entrant, session) pour que le propriétaire sache quelles périodes ne sont pas imputables individuellement |
| Écart de caisse | constaté sur la session (calcul serveur inchangé, `cash_register/service.py:244-306`), attribué à la **session** et à son **responsable** (le membre qui l'a ouverte), avec le détail des encaissements en espèces par membre. Sans passation, l'écart reste attribué à la session, pas à une personne |
| Caissier et clôture | un caissier ouvre et clôture (clôture à l'aveugle, ADR-0016) ; il ne fait ni entrée ni sortie d'espèces (DM-16). Le fond d'ouverture n'est pas un mouvement : un caissier peut donc ouvrir une caisse, ce qui rend la passation possible sans responsable présent |
| Concurrence entre appareils | sessions indépendantes. `receipt_number` reste généré par le trigger atomique. La clôture garde `FOR UPDATE` sur la session et le `KEY SHARE` des ventes par FK (`cash_register/service.py:248-252`) : rien ne change |
| Clôture à distance (appareil perdu ou révoqué) | `cash.remote_close` passe par le **même** chemin de clôture verrouillé, avec `closed_by_member_id` = le responsable distant, et un événement `cash_session_remote_closed`. Les opérations de l'appareil qui arrivent ensuite suivent la règle des ventes tardives (`late_impact`, ADR-0015 D4) |
| Stock | **incrément atomique** en SQL (C16, AD-11) : `UPDATE products SET current_stock = current_stock + :d WHERE id = :id AND store_id = :sid AND current_stock IS NOT NULL RETURNING current_stock`. Les ajustements sont des deltas qui s'additionnent. La saisie d'une valeur absolue (PATCH, sync produit) reste en dernier-écrit-gagne, mais avec un auteur et réservée à `stock.adjust` |
| Catalogue | dernier-écrit-gagne conservé (ADR-0003), réservé à `catalog.edit`, avec `updated_by_member_id` et un événement `product_updated` (anciens et nouveaux champs sensibles : prix, prix d'achat) |

---

## 11. Journal d'activité

### 11.1 Sources

| Question | Source | Auteur |
|---|---|---|
| Qui a effectué cette vente ? | `sales.performed_by_member_id` | membre (ou `legacy` → propriétaire) |
| Qui a effectué ce retour ? | `sale_returns.performed_by_member_id` | idem |
| Qui a ouvert ou fermé la caisse ? | `cash_sessions.opened_by_member_id` / `closed_by_member_id` | idem |
| Qui a fait une sortie d'espèces ? | `cash_movements.performed_by_member_id` | idem |
| Qui a ajusté le stock ? | `stock_movements.performed_by_member_id` (hors `reason = sale`, déjà couvert par la vente) | idem |
| Qui a modifié un produit ou un prix ? | `store_activity_log` `product_created` / `product_updated` / `product_deleted` | membre |
| Qui a désactivé un employé ? | `store_activity_log` `member_disabled` (acteur, cible) | propriétaire |
| Qui a changé un rôle ? | `store_activity_log` `member_role_changed` (ancien et nouveau rôle, `roster_version`) | propriétaire |
| Qui a enrôlé ou révoqué un appareil ? | `store_activity_log` `device_enrolled` / `device_revoked` | propriétaire |
| Qui s'est connecté sur quel appareil ? | `store_activity_log` `operator_switched`, `pin_locked` | membre |
| Qui a autorisé et activé un employé ? | `store_activity_log` `member_activation_issued` (propriétaire), `member_activated` (employé, appareil) | propriétaire, puis membre |
| Quels employés le déclassement a-t-il désactivés, puis réactivés ? | `store_activity_log` `members_plan_suspended` / `members_plan_restored` (liste des membres) ; `store_members.disabled_reason` | système (acteur NULL) |
| Quand une passation a-t-elle été ignorée ? | `store_activity_log` `cash_handover_skipped` (sortant, entrant, session) | membre sortant |
| Quelles opérations d'un employé désactivé sont à vérifier ? | `attribution_status = offline_window` (§9.4), écran « Opérations à vérifier » | membre d'origine |

### 11.2 Règles

- **Pas de duplication.** Ventes, retours, caisse et stock ne sont pas recopiés dans le journal. La vue d'activité les lit dans leurs tables (`UNION ALL` paginé par date serveur), sur le modèle déjà utilisé par l'audit admin (ADR-0012).
- **Immuabilité** par trigger, conservation après désactivation (FK `RESTRICT` vers des membres jamais supprimés). Pas de purge, sauf `purge_store`.
- **Événements serveur** (membres, appareils, step-up) : écrits par le service, dans la même transaction que l'action. **Événements appareil** (changement d'opérateur) : mis en file avec UUID client et `device_seq`, idempotents, classés comme les autres opérations.
- **Journal métier et logs techniques** :
  - le journal métier est une table en base, visible par le propriétaire, conservée et soumise à la RLS ;
  - les logs techniques (structlog, stdout Docker) servent au diagnostic, ont une rétention courte, ne sont **jamais** exposés au commerçant et ne contiennent ni PIN, ni mot de passe, ni jeton, ni secret d'appareil.
  - Le journal ne contient pas non plus de donnée sensible : `details` est rempli à partir d'une **liste blanche** de champs.

---

## 12. Sécurité et RLS

### 12.1 État vérifié

| Point | Constat | Statut |
|---|---|---|
| Politiques des tables tenant | `ENABLE` + `FORCE`, `store_id = NULLIF(current_setting(...), '')::uuid`, avec `USING` et `WITH CHECK` sur toutes les tables tenant (`0001:162-412`, `b8f2d5a1c9e7:89-92`, `a8d3c1f0e2b4:79-84`, etc.) | [Vérifié] |
| Rôle applicatif | `pos_app` non superutilisateur, propriétaire d'aucune table ; démarrage refusé sinon (`core/db.py:73-112`) ; contrôle `scripts/check-db-roles.sh` | [Vérifié] |
| Login et refresh sans contexte | corrigés sur `main` par `store_id_for_owner` (C3) ; fonctionnels en production (C5) ; défaut reproduit seulement sans le correctif (C3b) | [Vérifié], [Observé en prod] |
| `POST /stores` (création manuelle) | contexte posé avant l'INSERT (`stores/service.py:39`) ; couvert sous `pos_app` par `test_creation_de_boutique_sous_rls` | [Vérifié] |
| Fonctions `SECURITY DEFINER` | `store_id_for_owner` : `search_path` figé, ne renvoie que l'identifiant, mais `EXECUTE` ouvert à `PUBLIC` (C3c) ; `purge_store` (ADR-0011) suit la même logique | [Vérifié] |
| `users` sans RLS, avec DML complet pour `pos_app` | C6 : aucune route tenant ne doit lire `users` sans filtre par identifiant ; la liste des employés vient uniquement de `store_members` | [Reproduit en test] |
| Contexte RLS posé par interpolation | `f"SET LOCAL app.current_store_id = '{store_id}'"` avec un `UUID` typé : sûr aujourd'hui (`core/db.py:141`, `stores/repository.py:45`) ; la conception n'ajoute aucune nouvelle variable de session | [Vérifié] |
| Contournement par le code applicatif | tout code qui peut poser `app.current_store_id` peut lire la boutique correspondante. La RLS protège des requêtes oubliées, pas d'un code malveillant. Seuls `get_tenant_db`, `StoreRepository.set_store_context`, `create_default_for_user`, l'enrôlement et le refresh d'appareil ont le droit de la poser : un test de recherche textuelle peut le vérifier | [Proposé] |

### 12.2 Ce qui reste à faire en phase 1 (avant les employés)

La correction de la connexion elle-même est déjà faite et déployée (C3, C5). Restent :

- **fermer l'angle mort des tests** (C4) : toute la suite doit tourner sous `pos_app` (§12.3, point 1) ;
- **moindre privilège sur les fonctions `SECURITY DEFINER`** (C3c) : `REVOKE EXECUTE … FROM PUBLIC`, puis `GRANT` à `pos_app` seul, avec un `GRANT` conditionnel dans la migration et un `GRANT` dans `conftest.py` (§5.6) ;
- **révocation des sessions après une réinitialisation du mot de passe** (TD-4, §19) : `iat` dans les nouveaux jetons, `users.password_changed_at`, refus des jetons sans `iat` après un reset ;
- clore le « point ouvert » d'ADR-0012 en citant `e0d5822`.

**Vérifications à mener sur chaque fonction `SECURITY DEFINER`** (aujourd'hui une seule, `store_id_for_owner` ; `purge_store` n'en est pas une, vérifié par recherche dans `alembic/versions/`) :

| Point | État actuel de `store_id_for_owner` | Règle pour les fonctions existantes et futures |
|---|---|---|
| **Propriétaire** | le rôle des migrations, `pos`, qui est superutilisateur (docstring de `c8e1f4a2b7d9`, l. 14-16) **[Vérifié]** | la fonction s'exécute avec tous les droits de ce rôle ; son corps doit donc rester une requête SQL fixe, sans SQL dynamique (`EXECUTE format(...)`). **Décision TD-7** : `pos` reste propriétaire, avec les restrictions de ce tableau et leur vérification automatisée |
| **`search_path`** | fixé à `public, pg_temp` (l. 44) **[Vérifié]** | obligatoire, `pg_temp` en dernier : sans cela, un appelant pourrait créer un objet homonyme dans un schéma placé plus tôt et détourner la fonction |
| **Droits d'exécution effectifs** | `EXECUTE` accordé à `PUBLIC`, puisque c'est le comportement par défaut de `CREATE FUNCTION` et qu'aucun `REVOKE` n'a été fait (C3c) **[Vérifié dans la migration]** | `REVOKE EXECUTE … FROM PUBLIC`, puis `GRANT EXECUTE … TO pos_app` seul |
| **Sortie** | un seul `uuid` | ne renvoyer que des identifiants, jamais de données métier |

Requêtes de contrôle, en lecture seule, à ajouter à `scripts/check-db-roles.sh` :

```sql
-- Propriétaire, search_path et SECURITY DEFINER de chaque fonction du schéma public
SELECT p.proname, pg_get_userbyid(p.proowner) AS owner, p.prosecdef, p.proconfig
FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname = 'public' AND p.prosecdef;

-- Doit renvoyer false pour PUBLIC, true pour pos_app
SELECT has_function_privilege('public', 'store_id_for_owner(uuid)', 'EXECUTE') AS public_can,
       has_function_privilege('pos_app', 'store_id_for_owner(uuid)', 'EXECUTE') AS app_can;
```

Le script échoue si une fonction `SECURITY DEFINER` n'a pas de `search_path` dans `proconfig`, ou si `PUBLIC` peut l'exécuter. Ces requêtes n'ont pas été lancées en production : l'état « `PUBLIC` peut exécuter » est déduit de la migration, pas observé sur le serveur.

### 12.3 Tests exécutés avec le vrai rôle applicatif

1. **`override_get_db` passe en `SET LOCAL ROLE pos_app`** (`tests/conftest.py:186`). C'est la correction de C4 : toute la suite s'exécute alors sous le rôle de production. Les fixtures qui préparent des données sous `pos` le font avant de basculer de rôle, ou par une session distincte.
2. **Test de bout en bout de connexion** sous `pos_app` : inscription → login → le jeton porte `store_id` → refresh → une route de la boutique répond 200. Le login seul est déjà couvert (`test_login_sous_rls_le_token_porte_la_boutique`) ; il manque l'enchaînement complet avec le refresh.
3. **Tests d'isolation** pour chaque nouvelle table, sur le modèle de `tests/test_rls_isolation.py` : A ne lit, ne modifie et ne supprime pas les données de B, et un INSERT avec le `store_id` de B est refusé.
4. **Fonctions `SECURITY DEFINER`** : `active_membership_for_user(A)` ne renvoie que l'appartenance active de A ; un membre désactivé n'est pas renvoyé ; un rôle autre que `pos_app` reçoit `permission denied` (`EXECUTE` retiré à `PUBLIC`) ; après l'appel, seule la boutique de A est lisible.
5. **FK composite** : une vente de la boutique A qui cite un membre de B est refusée par la base.
6. **`scripts/check-db-roles.sh` étendu** (lecture seule, transaction annulée) : reproduction du login sous `pos_app` (boutique trouvée par la politique de recherche) et présence de la RLS sur `store_members`, `store_devices`, `device_checkpoints` et `store_activity_log`.

---

## 13. Parcours

### 13.1 Enregistrement d'un appareil

```mermaid
sequenceDiagram
    actor P as Propriétaire
    participant App as App (nouvel appareil)
    participant API as API
    participant DB as PostgreSQL (pos_app)
    P->>App: téléphone + mot de passe, nom « Tablette comptoir »
    App->>API: POST /auth/login {phone, password, installation_id, device_name, platform, app_build}
    API->>API: limiteur (IP, téléphone), vérif. Argon2 du mot de passe
    API->>DB: SELECT active_membership_for_user(uid) (SECURITY DEFINER)
    alt aucun membre / rôle non autorisé à enrôler
        API-->>App: 403 DEVICE_ENROLLMENT_FORBIDDEN
    else boutique suspendue
        API-->>App: 403 STORE_SUSPENDED
    else propriétaire
        API->>DB: set_config(app.current_store_id), INSERT store_devices (refresh haché), journal device_enrolled
        API-->>App: device_refresh, access(store, dev, mid=owner, alv=server), membres, roster_version, next_seq=1
        App->>App: secret et device_id en Keystore/Keychain, liste des membres en cache
    end
```

### 13.2 Connexion d'un employé

```mermaid
sequenceDiagram
    actor E as Employé
    participant App as App (appareil enrôlé)
    participant API as API
    E->>App: choisit son profil, saisit son PIN
    alt en ligne
        App->>API: POST /auth/operator {member_id, pin} (jeton d'appareil)
        API->>API: appareil non révoqué ? membre actif dans la boutique ? délai respecté ?
        alt PIN correct
            API-->>App: access(mid, alv=server, 15 min), permissions, roster_version
            App->>App: (re)calcule le vérificateur local, ouvre la session d'opérateur
        else PIN faux
            API-->>App: 401 PIN_INVALID + délai (barème §6.5), journal si blocage
        end
    else hors ligne
        App->>App: vérificateur local présent et à jour ? délai local respecté ?
        alt PIN correct
            App->>App: session d'opérateur (alv=device), permissions en cache
        else pas de vérificateur sur cet appareil
            App-->>E: « Connexion internet requise pour ce profil »
        end
    end
```

### 13.3 Vente hors ligne et synchronisation

```mermaid
sequenceDiagram
    actor A as Caissière A
    actor B as Caissier B
    participant App as App
    participant Q as SyncQueue
    participant API as API
    A->>App: vente #1 (hors ligne)
    App->>Q: {id, …, member=A, device=D, seq=41, alv=device}
    A->>App: Changer d'utilisateur
    App->>App: panier vidé, choix du profil
    B->>App: PIN (local)
    App->>Q: événement operator_switched {member=B, seq=42}
    B->>App: vente #2
    App->>Q: {id, …, member=B, device=D, seq=43}
    Note over App,API: retour du réseau
    App->>API: POST /auth/device/refresh {seq_head=43, roster_version=7}
    API-->>App: access d'appareil, delta des membres (aucun), min_next_seq
    App->>API: POST /sync/sales [#1, #2] (jeton d'appareil, X-Device-Seq-Head=43)
    API->>API: idempotence, appareil = D, FK (store, member), classement §9.4, permission sales.create
    API-->>App: created ×2 — #1 attribuée à A, #2 à B
```

### 13.4 Désactivation d'un employé

```mermaid
sequenceDiagram
    actor P as Propriétaire
    participant API as API
    participant DB as PostgreSQL
    participant T as Tablette (hors ligne)
    T->>API: (dernier contact) checkpoint seq_head=100, roster=7
    P->>API: POST /auth/step-up (mot de passe)
    P->>API: PATCH /stores/me/members/X {is_active:false}
    API->>DB: roster_version 7→8, X.disabled_at=Td (serveur), disabled_roster_version=8, journal member_disabled
    Note over T: X continue hors ligne : seq 101..120 (fenêtre)
    T->>API: refresh {seq_head=120, roster=7}
    API-->>T: delta : X désactivé (roster 8)
    T->>T: efface le vérificateur de X, termine sa session
    T->>API: POST /sync/sales (X-Roster-Version=8, X-Device-Seq-Head=120)
    API->>API: h0=100, h1=120 : seq ≤100 verified ; 101..120 offline_window (acceptées, signalées)
    Note over T,API: une opération de X avec seq > 120 serait refusée (member_disabled) et journalisée comme anomalie
    API-->>P: « 20 opérations de X à vérifier » (écran Activité)
```

### 13.5 Révocation d'un appareil

```mermaid
sequenceDiagram
    actor P as Propriétaire
    participant API as API
    participant D as Appareil révoqué
    P->>API: step-up puis POST /devices/D/revoke
    API->>API: revoked_at, journal device_revoked
    opt caisse ouverte sur D
        P->>API: POST /cash-sessions/{id}/remote-close (cash.remote_close)
    end
    alt D en ligne
        D->>API: requête suivante
        API-->>D: 401 DEVICE_REVOKED
    else D hors ligne
        Note over D: fonctionne jusqu'au prochain contact (limite inhérente)
        D->>API: refresh {seq_head=N}
        API->>API: checkpoint revocation_seen (h1=N)
        API-->>D: 401 DEVICE_REVOKED
    end
    D->>D: écran « Appareil révoqué », nouvelles opérations bloquées, file conservée
    opt récupération voulue par le propriétaire
        P->>D: réenrôlement (mot de passe) + « Récupérer les opérations en attente »
        D->>API: push de l'ancienne file → classement §9.4 avec l'ancien enrôlement
    end
```

---

## 14. Mécanismes de sécurité : risque traité et limites

| Mécanisme | Risque traité | Limites |
|---|---|---|
| RLS par `store_id` + `pos_app` non superutilisateur | lecture ou écriture dans une autre boutique, par une requête oubliée | ne protège pas d'un code qui pose un mauvais contexte ; `users` reste hors RLS (C6) |
| Fonctions `SECURITY DEFINER` de recherche (`store_id_for_owner`, puis `active_membership_for_user`) | trouver la boutique au login sans donner à `pos_app` un droit de lecture hors RLS (C1-C3) | la fonction s'exécute avec les droits du propriétaire des tables : `search_path` figé, colonnes de sortie minimales, `EXECUTE` réservé à `pos_app`, appel seulement après la vérification du mot de passe |
| FK composites `(store_id, member_id)` | attribuer une opération à un membre d'une autre boutique | aucune contre un membre de la même boutique (cf. ligne « attestation de l'appareil ») |
| Secret d'appareil opaque, haché, tourné, avec détection de réutilisation | vol d'un refresh, appareil perdu, absence de révocation (C7) | extractible sur un appareil rooté ; la détection exige que l'appareil légitime se reconnecte ; période de grâce de 2 min |
| Contrôle de révocation et du statut du membre par requête | jeton encore valide après révocation ou désactivation (C8) | aucun effet hors ligne avant le prochain contact |
| PIN 6 chiffres, Argon2id poivré côté serveur, barème progressif persistant | force brute en ligne, fuite de la base ou d'une sauvegarde | le PIN transite par TLS (changement de règle) ; poivre à protéger ; perte du poivre = réinitialisation de tous les PIN |
| Vérificateur local par appareil, en stockage sécurisé | session hors ligne sans diffuser de vérificateur | cassable en minutes sur un appareil compromis (§6.6) |
| Barème local sur horloge monotone | contournement du blocage en avançant l'heure (C19) | réarmé au redémarrage ; un attaquant root contourne tout |
| Authentification renforcée (mot de passe, 5 min, en ligne) | action sensible avec un PIN volé ou un appareil laissé ouvert | jeton de 5 min réutilisable sur l'appareil pendant sa validité |
| Matrice de permissions côté serveur, rôle relu en base | élévation de privilèges, interface contournée par appel direct | rôles fixes ; un changement de matrice touche toutes les boutiques |
| Attestation de l'auteur par l'appareil enrôlé + `auth_level` | attribution à l'envoi (C12), confusion d'opérateurs | **un appareil compromis peut attribuer à un autre membre actif de la boutique** ; seule la détection a posteriori est possible |
| `device_seq` + points de contrôle serveur | antidatage par l'horloge du téléphone, opérations d'un employé désactivé | une app modifiée peut mentir sur `seq_head` ; elle ne gagne alors que la possibilité de faire passer des opérations pour « fenêtre », qui restent signalées |
| Journal immuable | répudiation, modifications non tracées | n'enregistre que ce que le serveur reçoit ; les opérations d'un appareil perdu n'y figurent jamais |
| Incrément atomique du stock | mise à jour perdue entre appareils (C16) | une valeur absolue saisie (inventaire) écrase toujours, en dernier-écrit-gagne |

---

## 15. Plan d'implémentation

Règles communes à toutes les phases :

- chaque phase est livrable seule, backend avant app (`CLAUDE.md`, section Production) ;
- sauvegarde avant chaque migration de production ;
- `upgrade` et `downgrade` testés ;
- `make format && make lint && make type-check && make test` ;
- **la suite de tests tourne sous `pos_app` dès la phase 1**.

### Phase 1 : durcissement de l'authentification et de la RLS

La connexion sous `pos_app` est déjà corrigée et déployée (`e0d5822`, C3, C5). Cette phase ferme ce qui reste ouvert ; elle n'est plus urgente, mais elle conditionne la suite.

- **Objectif** : toute la suite de tests tourne sous `pos_app` ; les fonctions `SECURITY DEFINER` ne sont exécutables que par `pos_app` (TD-7) ; une réinitialisation du mot de passe révoque toutes les sessions antérieures (TD-4).
- **Backend** :
  - configuration de test (`conftest.py`) sous `pos_app` ;
  - TD-4 : `iat` dans tous les jetons émis ; `password_changed_at` fixé par la réinitialisation et le changement de mot de passe ; refus, au refresh et dans la dépendance d'authentification commune à toutes les routes protégées (pas seulement `get_tenant_db`, que `POST /stores` n'utilise pas), de tout jeton sans `iat` quand `password_changed_at` est renseigné, et de tout jeton avec `iat ≤ password_changed_at`.
- **Flutter** : rien.
- **Base** : migration `REVOKE EXECUTE ON FUNCTION store_id_for_owner(uuid) FROM PUBLIC` + `GRANT` conditionnel à `pos_app` ; `downgrade` = `GRANT … TO PUBLIC`. Migration additive `users.password_changed_at TIMESTAMPTZ NULL` (TD-4) ; `downgrade` = suppression de la colonne. `purge_store` n'est pas `SECURITY DEFINER` et n'est pas concernée.
- **ADR** : amender ADR-0012 (clore le « point ouvert » en citant `e0d5822`) et ADR-0002 (motif `SECURITY DEFINER` pour les recherches hors contexte).
- **Dépendances** : aucune.
- **Tests** :
  - `override_get_db` sous `pos_app` (toute la suite) ;
  - enchaînement inscription → login → refresh → route de la boutique ;
  - TD-7 : tests du §19 (droits, `search_path`, `permission denied`, non-régression de la connexion) ; `check-db-roles.sh` étendu aux droits sur les fonctions ;
  - TD-4 : tests du §19 (ancien jeton sans `iat` refusé après reset, au refresh et sur toutes les routes protégées, dont `POST /stores` ; test exhaustif sur `app.routes` ; accepté sans reset ; jeton antérieur au reset refusé ; égalité à la seconde).
- **Acceptation** : suite verte sous `pos_app` ; `has_function_privilege('public', …)` faux en production après déploiement (vérifié par `check-db-roles.sh`) ; après une réinitialisation, aucune session antérieure ne donne accès à la boutique.
- **Risques** :
  - des tests jusqu'ici verts « grâce » au superutilisateur peuvent échouer, ce qui révélerait d'autres défauts du même type, à traiter dans cette phase ;
  - un `REVOKE` mal ordonné couperait la connexion en production : on teste sur une copie de la base sauvegardée ;
  - retour arrière : `GRANT … TO PUBLIC`.

### Phase 2 : modèle des membres et migration des propriétaires

- **Objectif** : `store_members` existe ; chaque boutique a son membre `owner` ; la boutique est résolue par l'appartenance.
- **Backend** : module `members` (models, repository, service, schemas). `StoreService.get_for_user` et le login passent par l'appartenance ; `get_by_owner_id` ne sert plus qu'à la purge. `purge_store` est mis à jour.
- **Flutter** : rien.
- **Base** : `store_members`, `stores.roster_version`, RLS (tenant, admin), trigger anti-DELETE, `updated_at` ; fonction `active_membership_for_user` (`SECURITY DEFINER`, `EXECUTE` réservé à `pos_app`) qui remplace `store_id_for_owner` dans `get_by_owner_id`. Données : `INSERT … SELECT` d'un `owner` par boutique (`display_name = COALESCE(users.display_name, 'Propriétaire')`, `pin_hash` NULL), `ON CONFLICT DO NOTHING`, contrôle `count(stores) = count(owners)` avant commit.
- **ADR** : nouvelle ADR « Membres, appareils et opérateurs », qui remplace en partie 0006 et amende 0002 et 0011.
- **Dépendances** : phase 1.
- **Tests** : migration (un owner par boutique, idempotence, downgrade) ; isolation ; `active_membership_for_user` limitée au compte demandé et aux membres actifs ; DELETE refusé ; unicités (un owner actif, nom actif) ; login inchangé.
- **Acceptation** : aucune différence visible ; suite verte.
- **Risques** : bascule du login ; on peut redéployer l'image précédente, puisque la migration est additive.

### Phase 3 : enregistrement et révocation des appareils

- **Objectif** : refresh révocable, liste et révocation des appareils.
- **Backend** :
  - module `devices` : `POST /devices/enroll` (transition), `GET /devices`, `POST /devices/{id}/revoke`, `POST /devices/me/unenroll` ;
  - `POST /auth/device/refresh` avec secret opaque rotatif, grâce de 2 min et détection de réutilisation (TD-11) ; `login` étendu ; contrôle de révocation dans `get_tenant_db` ;
  - jeton d'accès de 15 min (`dev`) ; révocation des appareils au reset du mot de passe ; authentification renforcée (`/auth/step-up`).
- **Flutter** : `installation_id`, `device_name` et `app_build` au login ; enrôlement automatique au premier lancement par le jeton existant ; stockage du secret ; écran « Appareil révoqué » (file conservée) ; options iOS `first_unlock_this_device` et purge après réinstallation ; écran propriétaire « Appareils ».
- **Base** : `store_devices`, `device_checkpoints`, RLS, `cash_sessions.store_device_id` ; **`store_activity_log`** (table immuable, RLS tenant et lecture admin), créée dès cette phase (A5) pour enregistrer `device_enrolled`, `device_revoked`, `device_refresh_reuse`, puis les événements des phases 4 à 8.
- **ADR** : la même ADR (section appareils) ; amender ADR-0015 (lien entre la session et l'enrôlement).
- **Dépendances** : phase 2.
- **Tests** : ceux de TD-11 au §19 (rotation ; grâce de 2 min ; réutilisation → révocation) ; reset du mot de passe → tous les appareils révoqués (TD-4) ; appareil révoqué → 401 à la requête suivante ; appareil d'une autre boutique ; préfixe `store_id` falsifié ; refresh JWT ancien accepté seulement sur `/devices/enroll` ; isolation.
- **Acceptation** : le propriétaire voit et révoque une tablette ; elle est bloquée à sa requête suivante.
- **Risques** : déconnexions massives si l'enrôlement automatique échoue. On garde l'ancien refresh pendant la transition (DM-14, 60 jours), on suit le taux d'enrôlement, et la publication sur les stores est progressive.

### Phase 4 : authentification par PIN et sessions individuelles

- **Objectif** : PIN à 6 chiffres par membre, vérifié en ligne par le serveur et hors ligne en local ; sessions d'opérateur.
- **Backend** : `POST /auth/operator`, `POST /auth/activate` (code d'activation puis premier PIN, TD-1), `POST /members/me/pin/initialize` (premier PIN serveur du propriétaire, route à usage unique, A4, §20.9), `PUT /members/me/pin`, `POST /members/{id}/pin/reset` (nouveau code d'activation, jamais de PIN choisi par le propriétaire) ; borne serveur de 12 h (claims signés `osid` et `osat`, recopiés au renouvellement, TD-8) ; Argon2id d'un HMAC avec le poivre `PIN_PEPPER` (`.env`, hors de la base, obligatoire en staging et production, TD-2) ; barème progressif en base ; règles de robustesse ; jeton à `mid` et `alv`.
- **Flutter** : `PinStorage` réécrit **par membre** (clés `pin:<member_id>`), barème local sur horloge monotone (correction de C19), pavé à 6 chiffres, migration progressive du PIN du propriétaire (4 → 6 à la première connexion en ligne après la mise à jour, ancien PIN accepté hors ligne d'ici là, TD-10), session d'opérateur (inactivité 5 min, maximum 12 h), « Changer d'utilisateur » (panier vidé, file intacte).
- **Base** : aucune (colonnes créées en phase 2).
- **ADR** : nouvelle ADR « PIN des membres » ; modifier `.claude/rules/mobile-conventions.md` (« Le PIN n'est jamais envoyé au backend » devient « le PIN n'est envoyé qu'à `POST /auth/operator`, `POST /auth/activate` et `PUT /members/me/pin`, par TLS, jamais stocké en clair ni journalisé »).
- **Dépendances** : phase 3.
- **Tests** : ceux de la route d'initialisation du propriétaire (§20.9, point 9) ; règles R1 à R6 du §6.4 (y compris une date de naissance d'une autre année **acceptée**) ; code d'activation expiré, déjà utilisé ou faux ; membre non activé → aucune session ; tests de TD-1, TD-2, TD-8 et TD-10 au §19 ; barème serveur, persistant après redémarrage ; barème local (heure avancée → toujours bloqué) ; vérificateur local créé seulement après succès en ligne ; `credential_version` → vérificateur effacé ; aucun PIN dans les logs (test de capture) ; temps constant.
- **Acceptation** : le propriétaire se connecte par PIN à 6 chiffres en ligne et hors ligne ; un PIN bloqué survit à un redémarrage de l'API.
- **Risques** : friction du changement de PIN du propriétaire (communication dans l'app) ; perte du poivre (sauvegarde du `.env` hors B2, procédure dans le runbook).

### Phase 5 : rôles et permissions

- **Objectif** : contrôle centralisé ; rien ne change pour le propriétaire, qui a toutes les permissions.
- **Backend** : `core/permissions.py`, `RequestContext` dans `get_tenant_db`, `require_permission` sur **toutes** les routes métier, `DELETE /users/me` réservé à `store.delete` ; liste des permissions renvoyée au membre.
- **Flutter** : garde générique d'interface fondée sur la liste des permissions reçue ; gestion du `403 PERMISSION_DENIED` (resynchronisation).
- **ADR** : nouvelle ADR « Rôles et permissions » ; amender ADR-0011.
- **Dépendances** : phase 2 ; elle peut avancer en parallèle de la phase 4.
- **Tests** : test de couverture des routes ; matrice rôle × route paramétrée (membres fictifs manager et cashier) ; le rôle relu en base prime sur celui du jeton.
- **Acceptation** : 100 % des routes métier déclarent une permission ; aucune régression.
- **Risques** : une route oubliée ; le test de couverture l'empêche.

### Phase 6 : attribution fiable des opérations hors ligne

- **Objectif** : chaque opération porte un auteur vérifié, capturé à sa création.
- **Backend** :
  - colonnes d'auteur et FK composites ;
  - en-têtes `X-Device-Seq-Head` / `X-Roster-Version` et points de contrôle ;
  - classement du §9.4 et validation du §9.5 pour `/sync/*` et les routes de caisse ; repli `legacy` ;
  - `426` quand la boutique a plusieurs membres ; nom du vendeur pris sur le membre (ADR-0008) ;
  - **incrément atomique du stock** (C16).
- **Flutter** : migration Drift 11 → 12 (colonnes d'auteur, table `device_state`) ; mesure des 7 jours hors ligne par le maximum de l'horloge système et du temps monotone cumulé, sauvegardé (TD-9) ; capture de `member_id`, `device_id`, `device_seq` et `auth_level` dans la transaction d'insertion ; nouvel ordre de synchro (refresh → application des membres → push → pull) ; écran « Opérations refusées ».
- **Base** : colonnes nullables + FK composites (`NOT VALID` puis `VALIDATE` pour éviter un verrou long sur `sales`) ; aucun backfill.
- **ADR** : amender ADR-0003 (auteur dans l'événement, séquence), ADR-0007 (incrément atomique), ADR-0010, ADR-0015.
- **Dépendances** : phases 3, 4 et 5.
- **Tests** :
  - vente hors ligne de A envoyée avec le jeton de B → attribuée à A ;
  - membre d'une autre boutique → refusé par la base ;
  - classement `s ≤ h0` / fenêtre / `s > h1` ;
  - heure du téléphone avancée ou reculée → même classement ;
  - ancienne charge utile → `legacy` ; plusieurs membres → 426 ;
  - 50 ajustements de stock concurrents → `current_stock` = somme des deltas ;
  - TD-9 : tests du §19 (7 jours, heure reculée, redémarrage, remise à zéro) ;
  - TD-5 : clôture puis ouverture hors ligne sur le même appareil rejouées dans l'ordre de `device_seq`, avec un fond d'ouverture différent du montant de clôture.
- **Acceptation** : chaque nouvelle opération a un `performed_by_member_id` non NULL et un `attribution_status` ; une session d'employé hors ligne est refusée au-delà de 7 jours, même avec l'heure reculée.
- **Risques** : charge utile plus grosse (négligeable) ; erreur de classement qui refuserait des ventes légitimes. Les tests de propriété sur le classement, et la règle « la fenêtre est acceptée », limitent ce risque.

### Phase 7 : API de gestion des employés

- **Objectif** : le propriétaire crée, modifie, désactive et réactive des membres et réinitialise leur PIN.
- **Backend** :
  - `GET/POST /stores/me/members` et `PATCH /stores/me/members/{id}` (nom, rôle, statut), tous avec authentification renforcée ;
  - phase `members` dans `GET /sync/changes` ;
  - `SubscriptionService.require(Feature.employees)`, `409 DEVICES_OUTDATED` (§9.7) ;
  - `POST /stores/me/members/{id}/activation` (code d'activation, TD-1) ;
  - réconciliation de formule `reconcile_plan` (§9.8, TD-3) : tâche automatique toutes les heures, et appel sur les requêtes importantes (login, refresh, `/auth/operator`, `/auth/activate`, `/sync/*`, gestion des membres, `approve`) ; motif `disabled_reason` ;
  - création d'employé refusée tant que le propriétaire n'a pas migré son PIN (RC-1, validée) ;
  - journal `member_*`, `members_plan_suspended`, `members_plan_restored`.
- **Flutter** : rien d'autre que le client d'API (préparation de la phase 8).
- **ADR** : amender ADR-0017 (droits Business effectifs, réconciliation horaire) ; amender ADR-0018 si la tâche horaire ajoute un mécanisme au serveur.
- **Dépendances** : phases 5 et 6.
- **Tests** :
  - un caissier ou un responsable → 403 ;
  - sans step-up → 403 `STEP_UP_REQUIRED` ;
  - propriétaire non modifiable ;
  - formules Découverte et Starter → `PLAN_REQUIRED` ;
  - homonyme actif → 409 ;
  - désactivation → `roster_version` +1 ;
  - déclassement : tous les membres actifs non propriétaires passent en `plan_downgrade`, le propriétaire reste actif ; deux réconciliations successives n'écrivent qu'une fois (idempotence) ;
  - retour en Business : seuls les membres `plan_downgrade` sont réactivés ; un membre `manual`, y compris un membre passé de `plan_downgrade` à `manual` pendant le déclassement, reste désactivé ;
  - historique et opérations des membres désactivés intacts et lisibles ;
  - isolation.
- **Acceptation** : parcours complet par l'API, journalisé ; cycle déclassement → retour en Business vérifié sous `pos_app` ; au plus une heure après la fin des droits Business, aucun employé non propriétaire n'est actif, même sans activité (TD-3).
- **Exploitation** : la tâche horaire est un changement de configuration du serveur : runbook et `docs/serveur-production.md` à mettre à jour (mode d'exécution à vérifier, §19 TD-3).

### Phase 8 : interface Flutter de gestion des employés et appareil partagé

- **Objectif** : usage réel sur une tablette partagée.
- **Flutter** : écran de choix du profil ; activation d'un employé (code puis PIN) ; proposition de passation de caisse au changement d'opérateur (clôture puis ouverture d'une nouvelle session), facultative (DM-18, TD-5) ; écran « Employés » (propriétaire) ; écran « Appareils » ; interface filtrée par permissions ; vue caissier (ses ventes) ; « Opérations à vérifier » (fenêtres hors ligne) ; verrouillage → choix du profil ; durée maximale hors ligne (DM-15).
- **Backend** : ajustements éventuels.
- **Dépendances** : phase 7.
- **Tests** : tests de widgets et d'intégration (changement d'opérateur avec une file non vide, auteurs corrects ; passation proposée, acceptée ou ignorée, l'ignorer étant journalisé, TD-5), blocage du PIN par membre, filtrage des ventes du caissier dans tous les écrans (TD-6), accessibilité.
- **Acceptation** : un caissier ne voit aucune vente hors de son périmètre ; la passation est proposée à chaque changement de caissier, peut être ignorée, et le fond d'ouverture saisi par l'entrant est libre (TD-5).
- **Sécurité** : appel direct à une route interdite → 403, même si l'écran est masqué.

### Phase 9 : journal d'activité

- **Objectif** : répondre aux questions du §11.
- **Backend** : `store_activity_log`, `POST /sync/activity`, `GET /activity` (`activity.view` + `Feature.employee_activity`), événements produits et catégories.
- **Flutter** : écran « Activité » par employé et par période ; mise en file de `operator_switched`.
- **Base** : aucune ; la table `store_activity_log` existe depuis la phase 3 (A5). Seuls des index de consultation peuvent s'ajouter, si besoin.
- **Dépendances** : phases 6 et 8 ; la table vient de la phase 3.
- **Tests** : immuabilité, idempotence, aucune duplication des ventes, filtres, isolation, absence de champ sensible dans `details`.

### Phase 10 : tests de sécurité et validation globale

- **Objectif** : prouver l'ensemble avant de remettre Business en vente.
- **Contenu** :
  - campagne de scénarios (§17) sur une préproduction sous `pos_app` ;
  - revue de sécurité (agents `flutter-security-reviewer`, `security-review`) ;
  - test sur appareils réels (Android d'entrée de gamme pour le coût PBKDF2, iOS pour le Keychain après réinstallation) ;
  - mise à jour du runbook (révocation d'urgence, rotation du poivre) ;
  - puis `PlanSpec.on_sale = True` pour Business et règle de rétrogradation (DM-22, DM-24, §9.8) ;
  - contraction (retrait de `stores.owner_id`) seulement plus tard, quand plus aucune lecture n'en dépend.
- **Dépendances** : toutes ; app publiée et approuvée sur les deux stores, `MIN_APP_BUILD` relevé ensuite.

```mermaid
flowchart LR
    P1["1 Auth / RLS"] --> P2["2 Membres"]
    P2 --> P3["3 Appareils"]
    P2 --> P5["5 Permissions"]
    P3 --> P4["4 PIN / sessions"]
    P3 & P4 & P5 --> P6["6 Attribution hors ligne"]
    P5 & P6 --> P7["7 API employés"]
    P7 --> P8["8 UI employés"]
    P6 & P8 --> P9["9 Journal"]
    P9 --> P10["10 Validation + Business"]
```

---

## 16. Stratégie de migration

### 16.1 Principes

- **Expand / contract** : on ajoute, on lit des deux côtés, on bascule, et l'on ne retire qu'à la fin (`stores.owner_id`, ancien refresh JWT, chemin `legacy`).
- **Aucune réécriture de ligne immuable** et aucune désactivation de trigger d'immuabilité.
- Colonnes nullables et FK `NOT VALID` puis `VALIDATE CONSTRAINT`, pour éviter les verrous longs.
- Une migration par phase. Données en SQL brut dans la migration, jamais avec les modèles SQLAlchemy (règle `migrations-safety.md`).
- Sauvegarde (`scripts/backup-now.sh`) avant chaque déploiement qui migre.

### 16.2 Calendrier des bascules

| Étape | Ancien chemin | Nouveau chemin | Retrait de l'ancien |
|---|---|---|---|
| Résolution de la boutique | `owner_id` | `store_members` (phase 2) | contraction, après la phase 10 |
| Refresh | JWT sans état | secret d'appareil (phase 3) | 60 jours après la publication de l'app qui enrôle les appareils (DM-14). Chaque refresh JWT expire après 30 jours, mais le refresh en émet un nouveau : une app active garde donc une chaîne valide. La date de fin est un réglage serveur (`LEGACY_REFRESH_UNTIL`) ; après elle, l'app non mise à jour redemande le mot de passe |
| PIN | local, 4 chiffres, unique | par membre, 6 chiffres, serveur + local (phase 4) | au premier lancement de la nouvelle app |
| Auteur | utilisateur du jeton | membre de la charge utile (phase 6) | `legacy` refusé dès que la boutique a plusieurs membres ; maintenu pour les boutiques à un seul membre jusqu'au relèvement de `MIN_APP_BUILD` |

### 16.3 Lecture de l'historique

Auteur affiché = `COALESCE(performed_by_member_id, membre de la boutique dont user_id = created_by)`. Toutes les lignes antérieures ont un auteur, puisque chaque `created_by` non NULL est un propriétaire, qui a désormais un membre `owner`. Les lignes à `created_by` NULL (ventes très anciennes, comptes supprimés) s'affichent « Inconnu ».

### 16.4 Données locales et file d'attente

- Migration Drift additive : les colonnes d'auteur restent NULL pour l'existant, et la table `device_state` démarre à `next_seq = 1`.
- **On ne réécrit pas les entrées déjà en file** : elles partent en `legacy`, ce qui est correct puisqu'il n'y avait qu'une personne.
- Aucune condition supplémentaire n'est posée à la mise à jour de l'app (caisse ouverte, file non vide) : le chemin `legacy` couvre les entrées déjà en file.

### 16.5 Retour arrière

| Phase | Retour arrière |
|---|---|
| 1, 2 | redéploiement de l'image précédente : schéma additif, ancien code compatible |
| 3 | réactivation de l'ancien refresh (indicateur de transition) ; les tables restent |
| 4 | aucun retour simple côté app (les PIN locaux ont changé) : à tester en préproduction ; côté serveur, l'ancien code ignore les colonnes |
| 6 | `downgrade` refusé si des valeurs d'auteur existent (comme ADR-0010/0015) ; redéploiement du code précédent possible, les colonnes étant ignorées |
| 9 | table conservée ; `downgrade` refusé dès qu'une ligne existe |

---

## 16 bis. Cohérence des décisions métier avec le code existant

Chaque ligne confronte une décision validée à ce que fait le code aujourd'hui. « Compatible » veut dire que la conception l'absorbe sans contredire l'existant ; « Écart » veut dire que l'existant devra changer, et comment.

| Domaine | Existant (vérifié) | Décision concernée | Verdict et traitement |
|---|---|---|---|
| **`users` et `stores.owner_id`** | une boutique par utilisateur, contrainte unique sur `owner_id` (`stores/models.py:16-22`) ; toutes les recherches passent par `owner_id` (`store_id_for_owner`) | DM-9 (pas de transfert), DM-10 (une boutique active par compte) | **Compatible.** `owner_id` reste la source de vérité du propriétaire en V1 et ne change jamais (DM-9). Le membre `owner` en est le miroir, créé dans la même transaction que la boutique. Un trigger de cohérence (`owner_id` = `user_id` du membre `owner` actif) évite toute divergence. `uq_store_members_user_single_store` étend DM-10 aux comptes d'employés |
| **Authentification** | login par téléphone et mot de passe uniquement ; **aucune route PIN côté serveur** (`auth/router.py`), malgré la mention « PIN login » dans `CLAUDE.md` ; le PIN est vérifié seulement dans l'app, sur 4 chiffres (`pin_login_page.dart:104-106`) | DM-1, DM-4, DM-5 | **Écart.** Le PIN devient une donnée serveur, alors que la règle actuelle (`mobile-conventions.md` : « le PIN n'est JAMAIS envoyé au backend ») l'interdit. Il faut un ADR qui remplace cette règle (§6.2, annexe B) et corriger `CLAUDE.md`. Le PIN du propriétaire passe de 4 à 6 chiffres à la mise à jour |
| **Refresh tokens** | JWT sans état, 30 jours, sans `jti`, irrévocables (C7) ; un reset de mot de passe n'invalide aucune session (`auth/service.py:254-264` ne touche qu'au hash) | DM-13 (reset → révocation des appareils), DM-14 (60 jours) | **Écart.** DM-13 est **impossible** avec les jetons actuels seuls : un JWT sans état ne se révoque pas, et rien ne relie un jeton au mot de passe en vigueur. **Décision TD-4** : `users.password_changed_at`, `iat` sur tous les nouveaux jetons, et **refus de tout jeton sans `iat` dès qu'un reset a eu lieu**. La stratégie ne déduit pas la date d'émission de `exp`, car la durée effective des refresh en production n'est pas vérifiée (historique : §19, TD-4). La révocation des sessions après reset est donc fiable dès la phase 1 ; la révocation des appareils enrôlés s'y ajoute en phase 3 |
| **Règles RLS** | `app.current_store_id` posé par `get_tenant_db` ; recherches hors contexte par `store_id_for_owner` (`SECURITY DEFINER`, C3) | AD-2b, DM-7 | **Compatible.** `store_members`, `store_devices`, `device_checkpoints` et `store_activity_log` sont des tables tenant classiques. La recherche au login passe par `active_membership_for_user`. Les permissions par rôle ne sont **pas** dans la RLS (elle isole les boutiques, pas les rôles) : elles sont dans le service (§8.2) |
| **Synchronisation** | push append-only, UUID client (ADR-0003) ; **pull de toutes les ventes de la boutique vers chaque appareil** (`sync/schemas.py:139-145`, app `pull_service.dart:135-143`) ; aucun auteur dans les charges utiles, auteur = utilisateur du jeton (`sales.created_by`) | DM-17 (le caissier ne voit que ses ventes du jour), DM-19 à DM-21 | **Écart partiel.** DM-19 à DM-21 sont absorbés par `device_seq` et le classement du §9.4. DM-17 ne peut pas être une garantie **sur l'appareil** : un appareil partagé doit aussi servir au propriétaire, donc il détient l'historique complet. Le serveur filtre les routes de lecture (`sales.view_own`) ; l'app filtre l'affichage. **Décision TD-6** : filtrage dans l'interface, données locales conservées ; le risque d'extraction de la base locale est accepté et documenté (§18) |
| **Base locale Drift** | `schemaVersion` 11 (`app_database.dart:354-381`) ; ventes et file sans auteur ; PIN unique dans `flutter_secure_storage` | DM-5, DM-15, DM-20 | **Écart, maîtrisé.** Migration Drift 12 : table `members` (miroir lecture seule : nom, rôle, statut, `roster_version`), colonnes `performed_by_member_id` et `device_seq` sur la file. Les entrées en file avant la migration restent `legacy` (§9.7). Les vérificateurs de PIN restent hors de Drift (§6.8) |
| **Sessions de caisse** | une session par appareil (`uq_cash_sessions_open_per_device`), `opened_by` et `closed_by` vers `users.id` (`cash_register/models.py:106-129`) ; fond d'ouverture porté par la session (`opening_amount`), pas par un mouvement | DM-16, DM-18 | **Compatible.** On ajoute `opened_by_member_id` et `closed_by_member_id` sans toucher aux colonnes existantes. Le fond d'ouverture n'étant pas un mouvement, un caissier peut ouvrir une caisse malgré DM-16, ce qui rend la passation praticable |
| **Abonnements** | plan effectif calculé à la lecture, aucun événement de fin (`subscriptions/service.py:98-121`) ; Business hors vente (`on_sale = False`, commit `8234f94`) | DM-22 à DM-24 | **Écart.** Il faut un événement « déclassement » qui n'existe pas : réconciliation idempotente, horaire et sur les requêtes importantes (§9.8, TD-3), et motif `disabled_reason`. Business ne revient en vente qu'après la phase 10 |
| **Durée hors ligne** | côté serveur, `OFFLINE_GRACE` = 7 jours (`subscriptions/service.py:49,119`) : les droits de formule d'une opération synchronisée sont évalués à sa date client si elle a moins de 7 jours, sinon à l'heure du serveur ; côté app, aucune limite de session hors ligne | DM-15 | **Compatible.** Même valeur, mais pour les sessions d'employé elle est mesurée par le maximum de l'horloge monotone et de l'horloge murale depuis le dernier contact réussi (§9.4), pour qu'on ne puisse pas la prolonger en reculant l'heure |

---

## 17. Scénarios de tests

### 17.1 Sécurité (serveur, sous `pos_app`)

| # | Scénario | Attendu | Test |
|---|---|---|---|
| S1 | login, refresh et `POST /stores` sous `pos_app` | jeton avec `store_id` | `test_store_owner_lookup_rls.py` : `test_login_sous_rls_le_token_porte_la_boutique`, `test_creation_de_boutique_sous_rls` |
| S2 | membre de la boutique B cité dans une vente de la boutique A | refus par la FK composite | `test_business_scenarios.py::test_s2_…` (base) ; `test_attribution.py::test_refus_de_l_auteur` (API) |
| S3 | `GET /stores/me/members` avec le jeton de A | seulement les membres de A | `test_members_management.py::test_isolation` |
| S4 | `active_membership_for_user(A)`, puis appel de la même fonction par un rôle autre que `pos_app` | seulement l'appartenance active de A ; `permission denied` pour l'autre rôle | `test_store_members.py` : `test_active_membership_for_user_droits`, `…_limitee_au_compte_et_aux_actifs` |
| S5 | refresh rejoué après rotation (hors grâce) | appareil révoqué, 401, journal | `test_devices.py::test_reutilisation_apres_le_delai_revoque_l_appareil` |
| S6 | refresh avec un préfixe `store_id` d'une autre boutique | 401, aucune fuite | `test_devices.py::test_secret_inconnu_ou_boutique_falsifiee_sans_revocation` |
| S7 | appareil révoqué, jeton d'accès encore valide | 401 à la requête suivante | `test_devices.py::test_toutes_les_routes_protegees_refusent_un_appareil_revoque` |
| S8 | 10 PIN faux en ligne, puis redémarrage de l'API | toujours bloqué | `test_member_pin.py::test_bareme_progressif_persistant` (compteur et blocage en base, aucun état en mémoire) |
| S9 | caissier : `POST /inventory/movements` par appel direct | 403 `PERMISSION_DENIED` | `test_permissions.py::test_chaque_route_refuse_exactement_les_roles_sans_permission` |
| S10 | rétrogradation manager → cashier pendant la session | 403 à la requête suivante (rôle relu en base) | `test_permissions.py::test_le_role_relu_en_base_prime_sur_le_jeton` |
| S11 | gestion des membres sans step-up | 403 `STEP_UP_REQUIRED` | `test_members_management.py::test_step_up_et_permissions` |
| S12 | tentative de désactivation ou de rétrogradation du propriétaire | 403 | `test_members_management.py::test_modification_et_desactivation` (`OWNER_NOT_EDITABLE`) |
| S13 | `DELETE /users/me` par un membre non propriétaire | 403 | `test_permissions.py` (matrice : `store.delete`) |
| S14 | recherche de PIN, mot de passe ou secret dans les logs capturés d'une suite complète | aucune occurrence | `test_business_scenarios.py::test_s14_…` ; `test_member_pin.py::test_aucun_pin_ni_code_dans_les_logs` |

### 17.2 Hors ligne et attribution

| # | Scénario | Attendu | Test |
|---|---|---|---|
| O1 | A vend hors ligne, B se connecte, synchro avec le jeton d'appareil | vente attribuée à A | `test_attribution.py::test_retours_pousses_avec_le_jeton_d_appareil` ; `test_activity.py::test_activite_sans_duplication_filtres_et_pages` |
| O2 | X désactivé ; l'appareil (dernier contact `seq=100`) a fait des opérations de X avec `seq` 90, 110 ; synchro | 90 `verified`, 110 `offline_window` | `test_offline_classification.py::test_desactivation_classement` |
| O3 | après application de la nouvelle version des membres, une app modifiée envoie une opération de X avec `seq > h1` | `rejected member_disabled`, anomalie journalisée | `test_offline_classification.py` : `test_desactivation_classement`, `test_anomalie_conservee_sur_route_directe` |
| O4 | O2 avec l'heure du téléphone avancée d'un an | même classement | `test_offline_classification.py::test_desactivation_classement` (heure −30 j et +4 min). Au-delà de +5 min, la vente est refusée à la validation (règle antérieure à Business) : voir §18 |
| O5 | appareil révoqué hors ligne, réenrôlé, récupération de la file | opérations avant le contact acceptées (`verified` / `offline_window`) | `test_offline_classification.py::test_revocation_classement_et_recuperation` |
| O6 | ancienne app, boutique à un seul membre | `legacy`, attribuée au propriétaire | `test_attribution.py::test_ancienne_app_seul_membre_legacy` |
| O7 | ancienne app, boutique à deux membres | 426 | `test_attribution.py::test_ancienne_app_plusieurs_membres_426` |
| O8 | même vente envoyée deux fois | `already_exists` | `test_attribution.py::test_renvoi_jamais_refuse` |
| O9 | réponse du refresh perdue, nouvel essai dans les 2 min | nouvelle rotation, pas de révocation | `test_devices.py::test_secret_precedent_dans_le_delai_de_grace` |
| O10 | `wipeBusinessData` puis nouvelle opération | `device_seq` ≥ `min_next_seq` | `test_attribution.py::test_points_de_controle` (`min_next_seq`) ; allocation côté app (§17.4) |

### 17.3 Concurrence

| # | Scénario | Attendu | Test |
|---|---|---|---|
| K1 | 50 ajustements de stock parallèles sur deux appareils | somme exacte | `test_offline_classification.py::test_cinquante_ajustements_de_stock_concurrents` |
| K2 | clôture à distance pendant que l'appareil pousse des ventes | ventes comptées ou `late_impact`, jamais perdues | `test_cash_register.py::test_close_concurrent_with_sale_insert_counts_it_or_reports_it_late` |
| K3 | deux modifications concurrentes de membres dans une boutique | `roster_version` strictement croissante (sérialisation par la ligne `stores`) | `test_business_scenarios.py::test_k3_modifications_concurrentes_des_membres` |
| K4 | ventes simultanées sur deux appareils | numéros de reçu uniques | `test_business_scenarios.py::test_k4_numeros_de_recu_uniques_en_concurrence` |

Phase 10 : chaque scénario renvoie à son test (fichiers sous `tests/`, sous `pos_app`).

### 17.4 Flutter

- **Tests unitaires** : barème du PIN sur horloge monotone ; règles de PIN faible ; application atomique des membres ; allocation de `device_seq` dans la transaction.
- **Tests de widgets** : choix du profil ; masquage par permission ; « Connexion internet requise pour ce profil ».
- **Tests d'intégration** : changement d'opérateur avec une file non vide ; révocation (file conservée) ; iOS après réinstallation (secrets purgés).

### 17.5 Tests et critères d'acceptation des décisions techniques

Chaque décision TD-1 à TD-11 a ses tests et son critère d'acceptation au §19 ; ils font partie de la phase indiquée et sont repris dans la validation globale (phase 10). Les tests serveur s'exécutent sous `pos_app`.

| Décision | Tests (détail au §19) | Critère d'acceptation | Phase |
|---|---|---|---|
| TD-1 | code correct, réutilisé, expiré, faux, d'une autre boutique ; membre non activé sans session | aucune première session sans code émis par le propriétaire | 4, 7 |
| TD-2 | hash invérifiable sans poivre ; démarrage refusé sans poivre ; temps constant | une copie de la base seule ne livre aucun PIN | 4 |
| TD-3 | exécution horaire ; réconciliation avant le classement d'un envoi ; concurrence ; retour en Business | aucun employé non propriétaire actif plus d'une heure après la fin des droits | 7 |
| TD-4 | ancien jeton sans `iat` refusé après reset au refresh et sur **toutes** les routes protégées (test exhaustif sur `app.routes`), accepté sans reset ; jeton antérieur au reset refusé ; égalité à la seconde ; appareils révoqués | aucune session antérieure valide après un reset | 1, 3 |
| TD-5 | clôture puis ouverture, en ligne et hors ligne ; fond d'ouverture différent ou égal à la clôture précédente ; proposition à chaque changement ; passation ignorée journalisée | écart imputable à une personne avec passation ; changement libre sans elle ; aucune égalité de fond exigée | 6, 8 |
| TD-6 | aucun écran ne montre au caissier une vente hors périmètre ; routes de lecture filtrées | périmètre respecté à l'écran et par le serveur ; risque écrit au §18 | 5, 8 |
| TD-7 | droits `PUBLIC` et `pos_app` ; `search_path` ; `permission denied` ; non-régression de la connexion | `check-db-roles.sh` vert en production ; CI rouge sur toute fonction non conforme | 1 |
| TD-8 | renouvellement avant et après 12 h ; `osat` falsifié ; nouvelle session au PIN | aucune session d'opérateur de plus de 12 h | 4 |
| TD-9 | 7 jours ; heure reculée ; redémarrage ; remise à zéro | heure reculée sans effet sur la limite | 6 |
| TD-10 | ancien PIN hors ligne avant migration ; migration en ligne ; interruption ; ancien PIN refusé après | aucun propriétaire bloqué hors ligne ; tous à 6 chiffres après connexion en ligne | 4 |
| TD-11 | rotation ; grâce de 2 min ; réutilisation → révocation ; secret d'une autre boutique | usage parallèle d'un secret volé détecté au refresh suivant | 3 |

---

## 18. Risques résiduels et compromis

| Risque ou compromis | Pourquoi il est accepté | Atténuation |
|---|---|---|
| Un appareil compromis peut attribuer des opérations à un autre membre actif de sa boutique | aucune preuve par personne n'est possible hors ligne avec un PIN (§9.6) | `auth_level`, journal, détection d'anomalies, révocation |
| Le PIN d'un collègue se casse en minutes sur un appareil rooté | 6 chiffres saisis à chaque vente : la robustesse est bornée par l'usage | aucune action sensible au PIN ; réinitialisation de masse ; durcissement matériel plus tard |
| Un employé désactivé peut encore travailler hors ligne jusqu'au prochain contact | décision métier : les opérations faites hors ligne doivent être synchronisables | opérations signalées, durée maximale hors ligne (DM-15) |
| Une révocation n'a aucun effet sur un appareil qui reste hors ligne | aucune solution sans réseau | révocation immédiate au contact ; données métier seulement, pas de secret serveur sur l'appareil |
| La base locale est en clair | chiffrement = nouvelle dépendance et coût de performance | aucun secret d'authentification dans Drift ; SQLCipher à envisager plus tard |
| Le PIN transite vers le serveur | change une règle existante | TLS, aucun journal, Argon2id poivré |
| Sans passation, une session de caisse partagée rend l'écart attribuable à la session, pas à une personne | DM-18 : la passation est facultative | passation par clôture puis ouverture proposée à chaque changement (TD-5) ; passation ignorée journalisée ; détail des encaissements par membre |
| Dernier-écrit-gagne sur le catalogue | ADR-0003 conservée | auteur, journal des prix, droit réservé à owner et manager |
| Vérification de révocation et de statut à chaque requête (une requête SQL de plus) | coût faible, tables petites et indexées | cache possible plus tard, au prix d'un délai de propagation |
| **Extraction de la base locale** : un caissier qui extrait la base Drift d'un appareil voit les ventes de tous les membres | TD-6 : un appareil partagé sert aussi au propriétaire, les données locales sont conservées | filtrage dans l'interface et par le serveur ; verrouillage de l'appareil ; `allowBackup=false` (C20) ; risque mentionné dans la documentation des commerçants Business |
| Le PIN du propriétaire reste à 4 chiffres hors ligne tant que la migration n'est pas faite | TD-10 : ne jamais bloquer l'accès hors ligne à cause de la mise à jour | migration à la première connexion en ligne ; création d'employés impossible avant |
| Une boutique sans activité peut garder des employés actifs jusqu'à une heure après la fin des droits Business | TD-3 : exécution horaire | vérification sur chaque requête importante, dont tout envoi de synchronisation |
| La perte du poivre invalide tous les PIN ; sa fuite avec la base rend les PIN cassables | TD-2 : le poivre est hors de la base | sauvegarde séparée, procédure de rotation par codes d'activation (runbook, « Poivre des PIN ») |
| Les fonctions `SECURITY DEFINER` s'exécutent avec les droits de `pos`, superutilisateur | TD-7 : pas de nouveau rôle en production | `EXECUTE` réservé à `pos_app`, `search_path` fixé, corps SQL fixe, contrôle automatisé en CI et par `check-db-roles.sh` |
| Le premier usage d'un membre sur un appareil exige le réseau | aucune diffusion de vérificateurs (§6.2) | message clair ; premier PIN fait en ligne à la création |
| Une opération dont l'heure du téléphone dépasse celle du serveur de plus de 5 min est refusée à la validation (422), et tout son lot de synchronisation avec elle (règle antérieure à Business, ventes, retours, caisse) | l'heure du téléphone sert aux rapports du jour ; le classement, lui, n'en dépend jamais (§9.4) | constaté en phase 10, à trancher : refus de l'opération seule ou acceptation avec l'heure serveur |

---

## 19. Décisions techniques validées (2026-12-02)

Les **décisions métier** sont au §1 bis (DM-1 à DM-24). Cette section regroupe les **décisions techniques** TD-1 à TD-11, toutes validées le 2026-12-02 : ce ne sont plus des recommandations. Les options écartées ne sont plus décrites. Pour chaque décision, la section donne ses conséquences sur l'architecture, ses tests, ses critères d'acceptation et les **points qui demandent encore une vérification technique**.

| # | Décision technique validée | Décisions métier servies | Sections appliquées | Phase |
|---|---|---|---|---|
| TD-1 | Activation d'un employé par **code à usage unique** | DM-2, DM-3 | §5.2, §6.1, annexe A | 4, 7 |
| TD-2 | PIN haché en **Argon2id d'un HMAC avec un poivre** stocké hors de la base | DM-4 | §6.1 | 4 |
| TD-3 | Réconciliation de formule **automatique toutes les heures**, complétée par des vérifications sur les requêtes serveur importantes | DM-22 à DM-24 | §9.8 | 7 |
| TD-4 | **Révocation fiable de toutes les sessions** après une réinitialisation du mot de passe, y compris les anciens jetons sans `iat` | DM-13, DM-14 | §7.5, §16 bis | 1, 3 |
| TD-5 | **Passation** entre caissiers par clôture de la session du sortant puis ouverture d'une nouvelle session, proposée à chaque changement mais jamais imposée ; **transfert du fond de caisse facultatif** (fond d'ouverture libre) | DM-18 | §6.7, §10 | 6, 8 |
| TD-6 | Ventes filtrées par caissier **dans l'interface**, données locales conservées ; risque d'extraction documenté | DM-17 | §8.1, §16 bis, §18 | 5, 8 |
| TD-7 | `pos` reste **propriétaire** des fonctions `SECURITY DEFINER`, avec restrictions explicites et vérification automatisée des droits | — (C3c, AD-2b) | §5.6, §12.2 | 1 |
| TD-8 | Limite de **12 h** par des claims signés par le serveur, conservés au renouvellement | DM-11 | §6.7 | 4 |
| TD-9 | **7 jours hors ligne** contrôlés par l'horloge système et le temps monotone cumulé, en protection complémentaire | DM-15 | §9.4 | 6 |
| TD-10 | **Migration progressive** du PIN du propriétaire de 4 à 6 chiffres, à la première connexion en ligne après la mise à jour, sans bloquer l'accès hors ligne avant | DM-1 | §6.1 | 4 |
| TD-11 | Authentification de l'appareil par **secret opaque rotatif** avec détection de réutilisation | DM-8, DM-13 | §7.3, §7.4 | 3 |

### TD-1 : activation par code à usage unique

- **Décision** :
  - à la création d'un employé, ou à la réinitialisation de son PIN, le serveur génère un code d'activation de 8 chiffres, à usage unique, valable 24 h ;
  - le code est affiché **une seule fois** au propriétaire, et stocké haché (`activation_code_hash`, `activation_expires_at`) ;
  - l'employé le saisit sur un appareil enrôlé et en ligne, puis choisit son PIN (`POST /auth/activate`) ;
  - il n'existe pas d'autre voie d'activation.
- **Tests** :
  - code correct → PIN enregistré, `activated_at` fixé, code effacé, jeton d'opérateur renvoyé ;
  - code réutilisé, expiré (horloge serveur), faux, ou d'une autre boutique → refusé avec la même réponse ;
  - barème anti-force brute propre au code (§6.5) ;
  - membre jamais activé → aucune session possible (`/auth/operator` refusé) ;
  - un nouveau code invalide le précédent ;
  - ni le code ni le PIN ne figurent dans les logs (test de capture).
- **Acceptation** : un employé ne peut ouvrir sa première session qu'avec un code émis par le propriétaire, et le propriétaire ne connaît jamais le PIN.
- **À vérifier techniquement** : rien de bloquant.

### TD-2 : Argon2id avec poivre HMAC hors de la base

- **Décision** :
  - `pin_hash = Argon2id(HMAC-SHA256(PIN_PEPPER, member_id ‖ PIN))`, avec `pwdlib`, déjà utilisé pour les mots de passe ;
  - `PIN_PEPPER` est dans le `.env` du serveur, jamais dans la base ;
  - il est obligatoire en staging et en production : l'API refuse de démarrer sans lui.
- **Tests** :
  - le hash stocké ne se vérifie pas sans le poivre ;
  - deux membres avec le même PIN ont des hashes différents ;
  - démarrage refusé sans `PIN_PEPPER` en production ;
  - vérification en temps constant, y compris pour un membre inconnu.
- **Acceptation** : une copie de la base seule ne permet pas de retrouver un PIN par force brute.
- **À vérifier techniquement** :
  - la sauvegarde du poivre doit être **séparée** de celle de la base (B2), sinon une seule fuite donne les deux. À documenter dans le runbook avant la mise en production ;
  - procédure de rotation : changer de poivre invalide tous les PIN. Le runbook doit donc prévoir l'émission d'un code d'activation (TD-1) pour chaque membre.

### TD-3 : réconciliation horaire et vérifications ponctuelles

- **Décision** :
  - **tâche automatique toutes les heures** : pour chaque boutique dont l'état Business a changé, elle appelle `MemberService.reconcile_plan(store_id)` (§9.8). Sont concernées les boutiques qui ont perdu leurs droits et gardent des membres actifs non propriétaires, et celles qui les ont retrouvés avec des membres `plan_downgrade` ;
  - **vérifications sur les requêtes serveur importantes** : le même appel, idempotent, a lieu sur ces requêtes :
    - connexion par mot de passe et refresh de l'appareil ;
    - ouverture de session par PIN (`/auth/operator`, `/auth/activate`) ;
    - chaque envoi de synchronisation (`/sync/*`) ;
    - gestion des membres ;
    - validation d'un paiement par l'admin (`approve`).

    Les autres requêtes ne déclenchent pas la réconciliation.
- **Tests** :
  - fin de la période Business → après l'exécution horaire :
    - membres non propriétaires en `plan_downgrade`, propriétaire actif ;
    - `roster_version` +1 ;
    - événement `members_plan_suspended` ;
  - envoi de synchronisation juste après la fin, avant l'exécution horaire → réconciliation faite dans la requête, avant le classement des opérations ;
  - exécutions concurrentes (tâche horaire et requête) → une seule écriture (verrou sur `stores`) ;
  - `approve` d'un paiement Business → seuls les membres `plan_downgrade` réactivés ;
  - la tâche horaire ne modifie que les boutiques à traiter et ne lit aucune donnée métier.
- **Acceptation** : au plus une heure après la fin des droits Business, aucun employé non propriétaire n'est actif, même dans une boutique sans activité ; aucune opération n'est classée avant la réconciliation.
- **À vérifier techniquement** :
  - **mode d'exécution de la tâche** :
    - l'API ne fait tourner qu'un process uvicorn (`scripts/entrypoint.sh:16`) ;
    - le seul mécanisme planifié existant est le cron du serveur pour les sauvegardes (`/etc/cron.d/pos-backup`, `docs/runbook.md:324`) ;
    - le choix reste à faire à la conception de la phase 7, et le mécanisme doit être reproductible en test ;
  - **accès sous RLS** : la tâche se connecte en `pos_app`.
    - Pour trouver les boutiques à traiter, elle peut réutiliser le contexte admin (`app.is_platform_admin`), dont les politiques additionnelles donnent la lecture de `stores` et de `subscriptions` (migrations `f3a9b1c7d2e5`, `b5d8e2f4a6c1`).
    - Elle traite ensuite chaque boutique dans sa propre transaction, sous `app.current_store_id`.
    - Reste à confirmer que la politique admin de `subscriptions` couvre la lecture nécessaire ;
  - mettre à jour `docs/serveur-production.md` et le runbook, comme l'exige `CLAUDE.md` pour tout changement de configuration du serveur.

### TD-4 : révocation fiable de toutes les sessions après une réinitialisation du mot de passe

**Historique vérifié des jetons (2026-12-02)** :

| Fait | Source |
|---|---|
| Contenu des jetons : `sub`, `exp` et `type` pour le refresh ; `sub`, `exp`, `type` et `store_id` pour l'accès. Ni `iat`, ni `jti` | `app/core/security.py:25-54` **[Vérifié]** |
| Format inchangé depuis le commit `103a35c` (2026-08-14). Seul `bbf22da` (admin) a modifié le fichier depuis, sans toucher à ces jetons | `git log --follow app/core/security.py` **[Vérifié]** |
| Durée par défaut de 30 jours dans le code depuis `103a35c`, mais **modifiable** par `JWT_REFRESH_TOKEN_EXPIRE_DAYS` (`.env.example:31` = 30) | `app/core/config.py:36` **[Vérifié]** |
| Valeur effective en production **non vérifiée**, car sa lecture sort du périmètre autorisé pour la production | **[Non confirmé en prod]** |
| Chaque refresh émet un nouveau refresh JWT sans invalider l'ancien ; il ne contrôle que `users.is_active` | `auth/service.py:208-221` **[Vérifié]** |

**Conséquence sur la stratégie** : calculer la date d'émission d'un ancien jeton par `exp − 30 jours` ne serait fiable que si la durée a toujours valu 30 jours en production, ce qui n'est pas établi. La stratégie retenue **ne fait donc aucune hypothèse sur la date d'émission** :

- **Décision** :
  1. nouvelle colonne `users.password_changed_at`, fixée par la réinitialisation et par le changement de mot de passe ;
  2. tout jeton émis à partir de cette version porte `iat` ;
  3. **un jeton sans `iat` est refusé dès que `password_changed_at` est renseigné** pour son utilisateur : après une réinitialisation, tous les anciens jetons du compte sont refusés, quelle que soit leur date ;
  4. un jeton avec `iat` est refusé si `iat ≤ password_changed_at` ;
  5. la réinitialisation révoque aussi tous les appareils enrôlés de la boutique (`revoke_reason = password_reset`, DM-13) ;
  6. le contrôle s'applique au refresh **et à toutes les routes protégées**. Le placer seulement dans `get_tenant_db` ne suffirait pas, pour deux raisons vérifiées :
   - `POST /stores` est protégé (`CurrentUserId`) mais utilise `DbSession`, pas `TenantDbSession` (`stores/router.py:21-25`) ;
   - `get_tenant_db` ne rejette rien quand le jeton ne porte pas de `store_id` (`core/db.py:138-142`).

   Le contrôle est donc fait dans la **dépendance d'authentification commune** à toutes les routes protégées (celle qui fournit `CurrentUserId` et `CurrentStoreId`, `core/dependencies.py`), qui devient asynchrone et lit `users.password_changed_at` **en réutilisant la session SQLAlchemy de la requête, sans ouvrir de seconde connexion** (décision V-D1, §20.1). Un jeton d'accès ne reste donc pas valable 60 minutes après la réinitialisation. Les routes admin (jeton admin distinct, ADR-0012) et les routes publiques (login, inscription, demande et confirmation de réinitialisation) ne sont pas concernées ;
7. un test parcourt toutes les routes de l'application (`app.routes`) et vérifie que chaque route qui exige un utilisateur refuse un ancien jeton sans `iat` après une réinitialisation : une nouvelle route protégée ne peut pas échapper au contrôle sans faire échouer la suite.
- **Tests** :
  - ancien refresh sans `iat`, utilisé après une réinitialisation → 401 ; le même jeton sans réinitialisation → accepté pendant la transition (DM-14) ;
  - ancien jeton d'accès sans `iat` après une réinitialisation → 401 sur une route de la boutique, sur `POST /stores` et sur `/users/me` ;
  - test exhaustif sur `app.routes` : toute route qui exige un utilisateur refuse l'ancien jeton après réinitialisation ;
  - nouveau jeton émis avant la réinitialisation → 401 ; émis après → accepté ;
  - appareils enrôlés révoqués par la réinitialisation, file d'opérations conservée sur l'appareil (§7.5) ;
  - jeton émis dans la même seconde que la réinitialisation → refusé : en cas d'égalité, la comparaison penche vers la révocation.
- **Acceptation** : après une réinitialisation, aucune session antérieure, quel que soit son format, ne donne plus accès à la boutique.
- **À vérifier techniquement** :
  - durée réelle des refresh en production (`JWT_REFRESH_TOKEN_EXPIRE_DAYS`). Elle ne change pas la stratégie, mais elle fixe la date où le dernier ancien jeton expire de lui-même. Sa lecture demande une autorisation distincte ;
  - `users.password_changed_at` demande une migration additive en phase 1, à écrire selon `.claude/rules/migrations-safety.md`.

### TD-5 : passation entre caissiers et transfert du fond de caisse

TD-5 couvre deux notions distinctes, qu'il ne faut pas confondre :

| Notion | Ce qu'elle est | Statut |
|---|---|---|
| **1. Passation entre caissiers** | **clôture** de la session de caisse du caissier sortant (clôture à l'aveugle, ADR-0016 ; écart calculé par le serveur, ADR-0015), puis **ouverture d'une nouvelle session** pour le caissier suivant | **proposée** à chaque changement de caissier ; **jamais imposée** (DM-18) |
| **2. Transfert du fond de caisse** | reprise, comme fond d'ouverture de la nouvelle session, de l'argent compté à la clôture de la précédente | **facultatif** : le montant initial de la nouvelle session **n'est pas nécessairement égal** au montant final de la précédente |

- **Décision, passation** :
  - à chaque changement de caissier sur un appareil dont la caisse est ouverte, l'app propose trois choix : « Clôturer et rouvrir », « Continuer sans passation » ou « Annuler » ;
  - aucun parcours ne l'impose : on peut toujours changer d'opérateur sans passation, et ce choix est journalisé (`cash_handover_skipped` : sortant, entrant, session) ;
  - sans passation, la session continue et chaque opération garde son auteur (§10).
- **Décision, fond de caisse** :
  - à l'ouverture de la nouvelle session, l'entrant compte et saisit son propre fond d'ouverture ; le serveur l'accepte tel quel, comme aujourd'hui (`opening_amount` fourni par la requête, `cash_register/service.py:144`), sans le comparer au montant de clôture précédent ;
  - une différence entre la clôture de la session A et l'ouverture de la session B n'est **ni une erreur ni un écart de caisse** : l'écart d'une session reste calculé sur cette seule session ;
  - le document ne prévoit aucun pré-remplissage ni aucune règle supplémentaire sur ce montant : ce serait une décision non prise.
- **Tests** :
  - passation acceptée → session A clôturée par le sortant, session B ouverte par l'entrant sur le même appareil, sans violer `uq_cash_sessions_open_per_device` ;
  - fond de B **différent** du montant de clôture de A → ouverture acceptée, aucun écart créé sur A ni sur B du seul fait de cette différence ;
  - fond de B égal au montant de clôture de A → accepté de la même façon ;
  - passation hors ligne → clôture et ouverture mises en file dans l'ordre (`device_seq`) et rejouées dans cet ordre. **Ce test échouerait aujourd'hui** : l'app envoie toutes les ouvertures avant toutes les clôtures, et `dabb74a` classe le refus qui en résulte comme définitif (§20.5, arbitrage A6) ;
  - passation ignorée → session conservée, auteur correct pour chaque opération, événement `cash_handover_skipped` ;
  - la proposition apparaît à **chaque** changement de caissier quand une caisse est ouverte, et n'apparaît pas quand aucune caisse n'est ouverte ;
  - un caissier peut clôturer et ouvrir une caisse, puisque DM-16 ne lui interdit que les entrées et sorties d'espèces.
- **Acceptation** :
  - avec passation, l'écart de chaque session est imputable à une seule personne ;
  - sans passation, aucun parcours ne bloque le changement d'opérateur ;
  - aucun contrôle n'exige l'égalité entre le fond d'ouverture et la clôture précédente.
- **À vérifier techniquement** :
  - la file actuelle gère-t-elle une clôture et une ouverture hors ligne successives sur le même appareil ? À lire dans `cash_sync_closure.dart` et `cash_session_restore.dart`. Sinon, l'ordre de rejeu sera adapté en phase 6 ;
  - l'argent retiré entre la clôture de A et l'ouverture de B n'est pas un mouvement d'espèces : il n'apparaît que comme la différence entre deux comptages. Le rapport de caisse doit permettre au propriétaire de la voir (affichage à préciser en phase 8, sans nouvelle règle).

### TD-6 : filtrage des ventes dans l'interface, données locales conservées

- **Décision** : chaque appareil continue de recevoir toutes les ventes de la boutique. L'app n'affiche au caissier que **ses** ventes **de la journée**, et le serveur applique `sales.view_own` sur ses routes de lecture.
- **Risque documenté et accepté** :
  - la base Drift d'un appareil contient les ventes de tous les membres ;
  - quelqu'un qui extrait cette base (appareil rooté, outils de débogage, sauvegarde non chiffrée) voit tout l'historique ;
  - la protection repose sur l'appareil (verrouillage, `allowBackup=false`, C20), pas sur l'app ;
  - ce risque est à mentionner dans la documentation destinée aux commerçants Business.
- **Tests** :
  - app : un caissier ne voit ni les ventes d'un autre membre, ni ses propres ventes de la veille. Cela vaut pour les listes, la recherche, les statistiques et la réimpression de reçu ;
  - serveur : avec un jeton de caissier, les routes de lecture ne renvoient que ses ventes de la journée ;
  - après un changement d'opérateur, aucune donnée de l'opérateur précédent ne reste affichée.
- **Acceptation** : aucun écran de l'app ne montre à un caissier une vente hors de son périmètre, et la limite est écrite au §18.
- **À vérifier techniquement** : la « journée » doit suivre le fuseau de la boutique, comme les rapports existants. À confirmer dans le code des rapports au moment de la phase 5.

### TD-7 : `pos` propriétaire des fonctions `SECURITY DEFINER`

- **Décision** : `store_id_for_owner` et la future `active_membership_for_user` restent la propriété de `pos`, avec des restrictions explicites :
  - `REVOKE EXECUTE … FROM PUBLIC`, puis `GRANT EXECUTE … TO pos_app` seul ;
  - `SET search_path = public, pg_temp` ;
  - corps SQL fixe, sans SQL dynamique ; sortie limitée à des identifiants.

  Vérification automatisée : les requêtes du §12.2, dans `scripts/check-db-roles.sh` pour la production, et un test équivalent dans la suite pour la CI.
- **Tests** :
  - `has_function_privilege('public', …)` faux, `has_function_privilege('pos_app', …)` vrai ;
  - un rôle de test sans droit reçoit `permission denied` ;
  - le test échoue si une fonction `SECURITY DEFINER` n'a pas de `search_path` dans `proconfig` ;
  - la connexion sous `pos_app` fonctionne toujours après le `REVOKE` (non-régression de C3).
- **Acceptation** : `check-db-roles.sh` passe en production après le déploiement, et la CI échoue si une nouvelle fonction `SECURITY DEFINER` ne respecte pas ces règles.
- **À vérifier techniquement** : l'état réel des droits en production n'a pas été observé (§12.2). Il le sera par `check-db-roles.sh`, après autorisation.

### TD-8 : limite de 12 heures par claims signés

- **Décision** :
  - `POST /auth/operator` et `/auth/activate` émettent des jetons d'opérateur signés par le serveur, avec deux claims : `osid` (identifiant de la session d'opérateur) et `osat` (heure serveur d'ouverture) ;
  - le renouvellement **recopie** ces deux claims sans les modifier ;
  - le serveur refuse d'émettre ou d'accepter un jeton d'opérateur après `osat + 12 h` (`401 OPERATOR_SESSION_EXPIRED`) ;
  - il n'y a pas de table de sessions ;
  - l'app applique aussi la limite localement, avec l'horloge monotone.
- **Tests** :
  - renouvellement à 11 h 59 → accepté, `osat` inchangé ; à 12 h 01 → refusé ;
  - `osat` modifié par le client → signature invalide ;
  - une nouvelle saisie du PIN crée un nouvel `osid` et un nouvel `osat` ;
  - l'app verrouille la session à 12 h, même si l'heure du téléphone a été reculée.
- **Acceptation** : aucune session d'opérateur ne dure plus de 12 h, ni côté serveur, ni dans l'app.
- **À vérifier techniquement** : rien de bloquant.

### TD-9 : 7 jours hors ligne, horloge système et temps monotone cumulé

- **Décision** :
  - l'appareil mesure la durée écoulée depuis le dernier contact réussi comme le **maximum** de deux valeurs : l'écart d'horloge système, et le temps monotone **cumulé**, sauvegardé régulièrement en stockage sécurisé ;
  - au-delà de 7 jours, il refuse toute nouvelle session d'opérateur hors ligne, sauf celle du propriétaire (§9.4) ;
  - c'est une **protection complémentaire** : l'autorité reste le classement serveur par séquence (§9.4).
- **Tests** :
  - 7 jours sans contact → session d'employé refusée hors ligne, session du propriétaire acceptée ;
  - heure système reculée → le temps monotone cumulé l'emporte ;
  - redémarrage → le temps cumulé sauvegardé est repris ;
  - premier contact réussi → compteur remis à zéro.
- **Acceptation** : reculer l'heure du téléphone ne prolonge pas l'usage hors ligne d'un employé au-delà de 7 jours, à la précision de la sauvegarde près.
- **À vérifier techniquement** : la fréquence de sauvegarde du temps cumulé (compromis entre précision et nombre d'écritures) et la disponibilité d'une source monotone en Flutter, sur Android et iOS. À vérifier en phase 6.

### TD-10 : migration progressive du PIN du propriétaire

- **Décision** :
  - à la **première connexion en ligne après la mise à jour**, l'app demande au propriétaire de choisir un PIN à 6 chiffres (règles du §6.4), vérifié et enregistré par le serveur ;
  - **avant cette migration, l'ancien PIN local à 4 chiffres reste accepté hors ligne** : l'accès n'est jamais bloqué faute de réseau ;
  - après la migration, l'ancien PIN est effacé et refusé.
- **Tests** :
  - mise à jour hors ligne → l'ancien PIN à 4 chiffres ouvre toujours l'app ;
  - premier contact en ligne → écran de choix du nouveau PIN. Après succès, le PIN à 4 chiffres est refusé et effacé du stockage sécurisé ;
  - migration interrompue → l'ancien PIN reste valable, et la migration est proposée à nouveau ;
  - tant que la migration n'est pas faite, le propriétaire ne peut pas créer d'employé, puisque le serveur ne connaît pas encore son PIN.
- **Acceptation** : tous les propriétaires qui se connectent en ligne passent à 6 chiffres, et aucun n'est bloqué hors ligne par la mise à jour.
- **Règle validée (RC-1, §20.1)** : la création d'employés est bloquée tant que le propriétaire n'a pas migré son PIN.
- **Route de premier PIN du propriétaire** : validée (A4), décrite au §20.9 : route dédiée, utilisable une seule fois, avec appareil enrôlé et authentification renforcée par mot de passe.

### TD-11 : secret opaque rotatif pour l'appareil

- **Décision** :
  - à l'enrôlement, le serveur remet à l'appareil un secret opaque aléatoire, stocké haché en base (`store_devices`) et en clair dans le stockage sécurisé de l'appareil ;
  - chaque refresh **remplace** le secret (§7.3) ;
  - si l'ancien secret est présenté de nouveau dans les 2 minutes, le serveur fait une nouvelle rotation : la réponse précédente a pu se perdre sur un réseau instable ;
  - au-delà de ce délai, ou pour un secret plus ancien, c'est une **réutilisation** : l'enrôlement est révoqué et l'événement `device_refresh_reuse` journalisé.
- **Tests** :
  - refresh normal → nouveau secret, l'ancien refusé au-delà de 2 minutes ;
  - secret précédent présenté dans les 2 minutes → nouvelle rotation, sans révocation ;
  - ancien secret présenté après 2 minutes → enrôlement révoqué, tous les secrets refusés, événement journalisé ;
  - secret d'une autre boutique → refusé ;
  - appareil révoqué → refresh refusé, file d'opérations conservée.
- **Acceptation** : un secret volé puis utilisé en parallèle de l'appareil légitime est détecté au plus tard au refresh suivant.
- **À vérifier techniquement** : rien de bloquant.

### Points qui demandent encore une vérification technique (récapitulatif)

| Point | Décision | Bloquant pour | Comment |
|---|---|---|---|
| Mode d'exécution de la tâche horaire et accès admin sous RLS | TD-3 | phase 7 | conception de la phase 7, puis runbook et `docs/serveur-production.md` |
| Durée réelle des refresh JWT en production | TD-4 | rien : la stratégie n'en dépend pas | lecture d'un réglage non secret, sur autorisation distincte |
| Droits effectifs des fonctions `SECURITY DEFINER` en production | TD-7 | déploiement de la phase 1 | `check-db-roles.sh`, après autorisation |
| Sauvegarde et rotation du poivre | TD-2 | mise en production de la phase 4 | runbook |
| Ordre de rejeu d'une clôture puis d'une ouverture hors ligne | TD-5 | phase 6 | lecture de `cash_sync_closure.dart` et `cash_session_restore.dart` |
| Fuseau de la « journée » du caissier | TD-6 | phase 5 | code des rapports |
| Source monotone en Flutter, fréquence de sauvegarde | TD-9 | phase 6 | prototype sur Android et iOS |

---

## 20. Préparation de l'implémentation (2026-12-02)

Cette section suit la préparation du plan d'implémentation. Chaque point y est rangé dans l'une de quatre catégories, et n'en change pas sans votre validation :

| Catégorie | Sens | Où |
|---|---|---|
| **1. Validé** | décision prise, à ne pas remettre en question | §1 bis (DM-1 à DM-24), §19 (TD-1 à TD-11), §20.1 |
| **2. Point technique à examiner** | vérification faisable dans les dépôts, en lecture seule | §20.6 |
| **3. Arbitrage nécessaire** | choix qui vous revient avant la phase indiquée | §20.8 |
| **4. Autorisation nécessaire** | lecture de la production, ou toute action sur une branche, une PR ou le serveur | §20.7 |

État des dépôts au moment de cette section :
- backend `pos-mobile` à `main` = `bb4b41c` ; ce document n'est pas encore versionné ;
- app `pos-mobile-app` sur `fix/sync-caisse-ouverture-refusee` = `dabb74a`, branche alors non fusionnée (§20.3) ; le `main` de l'app était à `807895f`. Branche fusionnée depuis (PR #37 de l'app, A1).

### 20.1 Décisions validées en plus des DM et des TD

| # | Décision | Statut |
|---|---|---|
| RC-1 | La création d'employés est **bloquée** tant que le propriétaire n'a pas migré son PIN de 4 à 6 chiffres (TD-10) | **validée** |
| V-D1 | Contrôle de révocation des sessions (TD-4), détaillé ci-dessous | **validée** |
| A1 | La branche Flutter `fix/sync-caisse-ouverture-refusee` est **fusionnée par PR dans `main` de l'app, avant la phase 3**, sans cherry-pick (§20.3) | **validée, exécutée** (PR #37 de l'app) |
| A2 | La PR #26 (ADR-0015) est **fusionnée en même temps que la branche Flutter**, avant la phase 3 ; P3 puis P6 amendent ADR-0015 à partir de cette version (§20.4) | **validée, exécutée** (`0e17e93`) |
| A4 | Le premier PIN serveur du propriétaire s'initialise par une **route dédiée, utilisable une seule fois** (appareil enrôlé, authentification renforcée par mot de passe, seulement si `pin_hash IS NULL`, écriture atomique), décrite au §20.9 | **validée** |
| A5 | La table `store_activity_log` est **créée dès la phase 3**, et non en phase 9 : les événements serveur des phases 3 à 8 y sont écrits dès leur introduction | **validée** |

**V-D1 : contrôle de `users.password_changed_at` (complète TD-4)**
- Une **dépendance d'authentification commune et asynchrone** vérifie `users.password_changed_at` sur **toutes** les routes protégées.
- Elle **réutilise la session SQLAlchemy de la requête** et **n'ouvre pas de seconde connexion** à la base. Le pool actuel est de 10 connexions, plus 5 en débordement (`core/config.py:29-30`).
- Elle couvre aussi `POST /api/v1/stores`. C'est la seule route utilisateur protégée qui utilise `DbSession` au lieu de `TenantDbSession`. L'inventaire de `app.routes` l'a vérifié : les 37 autres passent par `get_tenant_db`.
- La couverture est **exhaustive et testée**. Un test parcourt `app.routes` et vérifie que chaque route qui exige un utilisateur refuse un ancien jeton sans `iat` après une réinitialisation.
- Le refresh applique le même contrôle.

Une contrainte découle de V-D1 : `get_db` et `get_tenant_db` sont deux dépendances distinctes, et chacune ouvre sa propre session. La dépendance commune doit donc **recevoir la session déjà ouverte** par la route : celle de `get_tenant_db`, ou celle de `get_db` pour `POST /stores`. Elle ne doit pas en demander une nouvelle. Le câblage relève de l'implémentation de la phase 1 ; il sera décrit dans la PR et revu avant la fusion.

### 20.2 Vérifications déjà faites pendant la préparation

| # | Vérification | Résultat | Statut |
|---|---|---|---|
| V-R8 | Les parcours de réinitialisation passent-ils tous par `reset_password` ? | **Oui.** Le seul code qui écrit un mot de passe est `UserRepository.update_password` (`auth/repository.py:51-53`), et seul `AuthService.reset_password` l'appelle (`auth/service.py:262`). Le lien remis par le support (`issue_password_reset_link`, `auth/service.py:301` ; route admin `admin/router.py:150`) émet un jeton de réinitialisation, qui aboutit à la même route `POST /api/v1/auth/reset-password`. Il n'existe aucune route de changement de mot de passe. TD-4 n'a donc qu'un seul endroit où écrire `password_changed_at` | **[Vérifié]** |
| V-R7 | Stratégie de tests sous `pos_app` | voir §20.6 : mesuré le 2026-12-02, aucun test existant à adapter ; reste à compter les tests touchés par TD-4 | **[Vérifié]** |
| — | Politique admin de lecture sur `subscriptions`, nécessaire à TD-3 | elle existe : `rls_subscriptions_platform_admin_read` (`b5d8e2f4a6c1`) ; de même sur `stores` | **[Vérifié]** |
| E6 | Titre de l'ADR-0016 | le fichier s'intitule « Billetterie de caisse (comptage par coupure) » et contient bien la clôture à l'aveugle (l. 21). Le libellé est corrigé dans l'annexe B | **corrigé dans ce document** |

### 20.3 E1 : branche Flutter `fix/sync-caisse-ouverture-refusee` (fusionnée le 2026-12-02)

**Contenu : 6 commits, datés du 2026-11-30 au 2026-12-01**

| Commit | Objet | Fichiers | Utilité | Lien avec Business |
|---|---|---|---|---|
| `d0a0c04` | version 1.7.1+15 (`main` est en 1.7.0+14) | `pubspec.yaml` | numéro de version | aucun |
| `79feaa6` | une requête rejouée après rafraîchissement du jeton ne reste plus bloquée ; un seul rejeu, pas de boucle sur un second 401 | `refresh_interceptor.dart`, plus 118 lignes de tests | corrige un vrai défaut (chargement infini, synchro bloquée) | **P3** réécrit le refresh (secret d'appareil) dans ce même fichier ; partir de cette version évite de réintroduire le blocage |
| `1d49d59` | une erreur interne n'est plus présentée comme une absence de réseau | `error_mapper.dart`, plus tests | corrige un vrai défaut | P3 et P4 ajouteront des codes d'erreur dans ce fichier (`DEVICE_REVOKED`, `OPERATOR_SESSION_EXPIRED`) |
| `2995c01` | message clair pour un compte sans boutique (jeton sans `store_id`) | `auth_providers.dart`, plus tests | corrige un vrai défaut, lié au bogue de connexion sous `pos_app` (C3) | P2 change la façon de retrouver la boutique, mais un jeton sans boutique reste possible : ce traitement reste utile |
| `fcea971` | le bouton « Ouvrir la caisse » n'apparaît plus quand le catalogue est vide | `new_sale_page.dart`, plus tests | confort d'utilisation | aucun |
| `dabb74a` | les ventes d'une ouverture de caisse refusée partent sans `cash_session_id` ; clôture correcte avec une horloge reculée | `push_service.dart`, `pull_service.dart`, `cash_sync_closure.dart`, `cash_register_repository_impl.dart`, plus 855 lignes de tests | corrige de vrais blocages de synchronisation | **interaction directe avec TD-5 et P6** (§20.5) |

**Constats**
- Les cinq premiers commits sont aussi sur `chore/release-1.7.1` ; `dabb74a` vient s'y ajouter.
- Une fusion à blanc avec `main` (`git merge-tree`, qui n'écrit rien) **ne montre aucun conflit**.
- La branche a été fusionnée dans le `main` de l'app par la PR #37 (A1, exécuté le 2026-12-02). L'ADR qui documente `dabb74a` est la PR #26 du backend (§20.4), fusionnée le même jour.
- **Non vérifié** : la version 1.7.1+15 a-t-elle été publiée sur les stores ? La réponse fixe la plus ancienne version de l'app en circulation, utile pour P3 et P6.

**Stratégie validée (A1, 2026-12-02)**
- **Fusionner par PR** la branche entière dans `main` de l'app, **avant la phase 3**.
- Pas de cherry-pick : les commits forment un ensemble cohérent, testé et sans conflit, et `dabb74a` s'appuie sur la correction du rejeu réseau.
- Ne pas laisser la branche de côté : P3 modifie `refresh_interceptor.dart` et `error_mapper.dart`, P6 modifie `push_service.dart`. Développer ces phases sur un `main` privé de ces corrections créerait des conflits et réintroduirait des blocages déjà corrigés.

**Exécuté** : la branche a été fusionnée dans le `main` de l'app (PR #37) le 2026-12-02.

### 20.4 E7 : PR #26 et ADR-0015

**Contenu de la PR #26** (`docs/adr-0015-limites-sync` vers `main`, un seul commit `ad60d10`, ouverte le 2026-12-01) : elle ajoute à ADR-0015 deux règles, « ouverture refusée définitivement » et « horloge reculée ». Elle ne touche à aucun code backend. Elle décrit exactement le comportement de l'app introduit par `dabb74a` (§20.3).

**Interactions avec les phases**
- **P3** amende ADR-0015 : lien entre la session de caisse et l'enrôlement de l'appareil (`cash_sessions.store_device_id`), clôture à distance.
- **P6** amende ADR-0015 : auteurs des opérations (`opened_by_member_id`, `closed_by_member_id`, `performed_by_member_id`) et ordre de rejeu.
- **P6 et TD-5** devront aussi revoir la règle « ouverture refusée définitivement » de la PR #26, à cause de l'interaction décrite au §20.5. La PR #26 n'est pas fausse, mais elle ne couvre pas le cas de la passation hors ligne.

**Ordre validé (A2, 2026-12-02)**
1. Fusionner **ensemble** la branche de l'app (§20.3) et la PR #26 : l'ADR décrit alors un comportement réellement présent dans `main`.
2. Versionner ce document (branche `docs/business-architecture`).
3. P3 amende ADR-0015 à partir de la version fusionnée.
4. P6 amende ADR-0015 pour les auteurs et l'ordre de rejeu, passation comprise.

Ainsi, aucune des trois modifications d'ADR-0015 ne part d'une version périmée. **Exécuté** : la PR #26 a été fusionnée le 2026-12-02 (`0e17e93`), après la branche de l'app. P3 puis P6 amenderont ADR-0015 à partir de cette version.

### 20.5 Interaction trouvée : ordre d'envoi des opérations de caisse et passation hors ligne (TD-5)

**Faits vérifiés dans l'app (`dabb74a`)**
- La synchronisation envoie d'abord **toutes** les ouvertures de caisse, puis les ventes, les retours et les mouvements, et **seulement ensuite** toutes les clôtures (`sync_orchestrator.dart:257-274`).
- Au sein de chaque type, l'ordre suit `createdAt`, c'est-à-dire l'horloge du téléphone (`sync_queue_repository.dart:148,305`).
- Le serveur refuse une deuxième session ouverte sur le même appareil (`uq_cash_sessions_open_per_device`, `CASH_SESSION_ALREADY_OPEN`).
- `dabb74a` traite ce refus comme **définitif** : les ventes de la session refusée partent alors sans `cash_session_id`.

**Conséquence** : une passation **hors ligne** (clôture de A, puis ouverture de B sur le même appareil) serait renvoyée dans l'ordre « ouverture de B, puis clôture de A ». L'ouverture de B serait refusée définitivement, et ses ventes enregistrées hors caisse. Le test prévu par TD-5 (« rejouées dans l'ordre de `device_seq` ») échouerait.

**Portée** : ce cas existe déjà aujourd'hui sans employés, dès qu'on clôture puis rouvre une caisse hors ligne sur un même appareil. TD-5 le rendra fréquent.

**Statut** : point technique à traiter en **P6**, qui doit rejouer les opérations de caisse dans l'ordre de la séquence de l'appareil. La manière de corriger n'est pas décidée ici. Faut-il corriger plus tôt, puisque le défaut existe déjà sans employés ? C'est l'arbitrage A6.

### 20.6 Points techniques à examiner (dans les dépôts, en lecture seule)

**V-R7 : tests sous `pos_app` (phase 1).** Constat fait et mesure réalisée le 2026-12-02.
- **Une seule session par test.** Chaque test utilise une seule session (`db_session`), annulée à la fin (`tests/conftest.py:156-196`). Les données de préparation sont écrites en superutilisateur.
- **Le rôle bascule pour le reste du test.** `override_get_tenant_db` fait ensuite `SET LOCAL ROLE pos_app`, qui reste actif jusqu'à la fin de la transaction. `override_get_db` renvoie la même session sans changer de rôle.
- **Conséquence du passage en `pos_app`.** Faire passer `override_get_db` en `pos_app` changera donc aussi le rôle de toute écriture de préparation faite après la première requête d'un test.
- **Formules d'abonnement neutralisées.** La fixture automatique `_all_plan_features` neutralise `SubscriptionService.require`, sauf pour les tests marqués `real_plans` (l. 113-134). Les tests de TD-3 et de `Feature.employees` devront donc porter ce marqueur.
- **Mesure du 2026-12-02.** Sur une copie jetable du dépôt (`bb4b41c`), avec la base locale `pos_test` seulement (rien en production), la suite complète a été lancée quatre fois en modifiant `tests/conftest.py` :

  | Essai | Modification | Résultat |
  |---|---|---|
  | Référence | aucune | 522 réussis |
  | `DbSession` sous `pos_app` | `override_get_db` fait `SET LOCAL ROLE pos_app` (routes publiques, login, `POST /stores`) | **522 réussis** |
  | Droit d'exécution réservé (phase 1) | `REVOKE EXECUTE ON FUNCTION store_id_for_owner(uuid) FROM PUBLIC`, puis `GRANT EXECUTE … TO pos_app` | **522 réussis** |
  | Droit retiré sans GRANT | même `REVOKE`, sans le `GRANT` | 20 échecs dans 9 fichiers : `test_stores` (4), `test_store_owner_lookup_rls` (4), `test_store_suspension` (3), `test_account_deletion` (2), `test_rate_limit` (2), `test_receipts` (2), `test_admin_password_reset_link`, `test_admin_stores`, `test_images` |

- **Conclusions.**
  - V-D1 est réalisable dans le cadre de tests actuel. Lire `users` sous `pos_app` dans la session de la requête fonctionne, y compris sur les routes `DbSession`. Aucune session distincte n'est nécessaire.
  - Faire passer `override_get_db` en `pos_app` et réserver le droit d'exécution de `store_id_for_owner` à `pos_app` ne demande d'adapter aucun test existant.
  - Un oubli du `GRANT` dans la migration de phase 1 serait détecté par la suite (20 échecs).
- **Reste à mesurer en phase 1.** Le contrôle de `password_changed_at` (TD-4) n'existe pas encore. Les tests qui fabriquent des jetons sans `iat` après un reset ne pourront être comptés qu'une fois ce contrôle écrit.

**V-R1 : exécution de la tâche horaire (TD-3, phase 7).** Options décrites ; le choix relève de l'arbitrage A3.
- **Contraintes vérifiées.**
  - L'API tourne dans un seul process uvicorn (`scripts/entrypoint.sh:16`), sans planificateur intégré.
  - Seul le cron du serveur est utilisé, pour les sauvegardes (`/etc/cron.d/pos-backup`, `docs/runbook.md:324`).
- **Fonctionnement prévu.** La tâche tourne en `pos_app`. Elle liste les boutiques sous le contexte admin (les politiques de lecture existent déjà sur `stores` et `subscriptions`), puis traite chaque boutique dans sa propre transaction, sous `app.current_store_id`.
- **À ajouter en P2.** Une politique admin de lecture sur `store_members`.
- **Options d'exécution.**
  - (a) le cron du serveur lance une commande dans le conteneur API, comme pour les sauvegardes ;
  - (b) un service supplémentaire dans `docker-compose.yml` ;
  - (c) une tâche de fond dans le process uvicorn.

**Autres points**

| # | Point | Phase | État |
|---|---|---|---|
| V-R2 | Comportement de l'app sur un 401 au refresh, à lire **sur la branche retenue en A1** (`79feaa6` modifie `refresh_interceptor.dart`) ; ordre de rejeu de la caisse (§20.5) | P1, P3, P6 | ordre de la caisse vérifié (§20.5) ; 401 à lire |
| V-R3 | Fuseau horaire utilisé pour la « journée » dans les rapports de ventes (TD-6) | P5 | à faire |
| V-R4 | Source de temps monotone disponible en Flutter, et fréquence de sauvegarde du temps cumulé (TD-9) | P6 | à faire |
| V-R5 | Définition actuelle de `purge_store` (redéfinie par `_create_purge_store`, `b8f2d5a1c9e7`) et ordre des suppressions, pour y ajouter les nouvelles tables | P2 | à faire |
| V-R9 | Les triggers d'immuabilité de `sales`, `sale_returns` et `cash_movements` acceptent-ils des colonnes nullables ajoutées, et des FK composites créées `NOT VALID` puis `VALIDATE` ? | P6 | à faire |

### 20.7 Vérifications et actions qui demandent votre autorisation

**Lectures en production, en lecture seule.** V-P1 et V-P6 ont été faites le 2026-12-02, avec votre autorisation (résultats ci-dessous). Les autres n'ont pas été faites.

| # | Lecture | Avant | Pourquoi |
|---|---|---|---|
| ~~V-P1~~ | droits effectifs sur `store_id_for_owner` | déploiement de P1 | **fait** le 2026-12-02, voir ci-dessous |
| V-P2 | valeur de `JWT_REFRESH_TOKEN_EXPIRE_DAYS` | P3 | connaître la date d'expiration naturelle du dernier ancien jeton (non bloquant pour TD-4) |
| V-P3 | nombre d'abonnements Business actifs | P7 | mesurer l'effet de la première réconciliation |
| V-P4 | nombre de boutiques | P2 | estimer la durée du backfill des propriétaires |
| V-P5 | cron disponible sur le serveur et droits du compte `deploy` | P7 | dépend de A3 |
| ~~V-P6~~ | état des sauvegardes (dernière sauvegarde locale, envoi vers B2) | toute migration | **fait** le 2026-12-02, voir ci-dessous |

**Résultats du 2026-12-02 (lecture seule).** Connexion SSH en `deploy`. Les requêtes SQL sont celles de lecture de `check-db-roles.sh`, exécutées dans une transaction en lecture seule (`default_transaction_read_only = on`). Le script lui-même n'a pas été lancé, car il insère des lignes temporaires (annulées ensuite).

- **V-P1 : rôles et fonctions.**

  | Point | En production |
  |---|---|
  | `pos_app` | ni superutilisateur, ni `BYPASSRLS` ✔ |
  | Tables appartenant à `pos_app` | 0 ✔ |
  | Tables RLS où `pos_app` n'a pas tous les droits | aucune ✔ |
  | Migration appliquée | `c8e1f4a2b7d9`, comme sur `main` ✔ |
  | Fonctions `SECURITY DEFINER` | une seule : `store_id_for_owner(uuid)` |
  | `store_id_for_owner` : propriétaire | `pos`, superutilisateur |
  | `store_id_for_owner` : `search_path` | fixé à `public, pg_temp` ✔ |
  | `store_id_for_owner` : droit d'exécution | aucune ACL : **exécutable par tous les rôles** (droit par défaut accordé à `PUBLIC`) |

  C3c est confirmé en production. La migration de la phase 1 doit retirer ce droit (`REVOKE EXECUTE … FROM PUBLIC`) puis le redonner à `pos_app` seul (`GRANT EXECUTE … TO pos_app`). La mesure V-R7 montre que la suite de tests accepte ce changement et détecte l'oubli du `GRANT` (§20.6).

- **V-P6 : sauvegardes.**

  | Point | État |
  |---|---|
  | Cron | `/etc/cron.d/pos-backup`, tous les jours à 02:00 UTC, utilisateur `deploy` ✔ |
  | Dernière sauvegarde automatique | 2026-12-02 à 02:00 UTC ✔ |
  | Journal | « sauvegarde OK » les 1er et 2 décembre, aucune erreur ✔ |
  | Copies locales | `daily/` (1er et 2 décembre), `manual/` (30 novembre) |
  | Copies sur B2 | les mêmes fichiers, de même taille ✔ |

  Les sauvegardes automatiques fonctionnent. Le point « Vérifier la première sauvegarde du cron dans `backup.log` » de `docs/serveur-production.md` peut être coché (non modifié ici). La règle ne change pas : `backup-now.sh` juste avant chaque migration.

- **Écart de version constaté, puis corrigé.** Lors des lectures, la production tournait sur `0a706e6`, sans la PR #28 (Business retiré de la vente) ; le code d'authentification était identique, donc l'analyse de ce document reste valable. La PR #28 a été validée sur le staging (`docs/runbook.md`, « Staging »), puis déployée le 2026-12-02 (sauvegarde `manual/pos-2026-12-02T234025Z.dump.gpg`, `d32f40f`, aucune migration). En production, seules `discovery` et `starter` sont en vente. V-P3 reste utile : des abonnements Business ont pu être souscrits avant ce déploiement.

**Actions.** Déjà faites le 2026-12-02 : fusion de la branche de l'app (A1, PR #37 de l'app) et de la PR #26 (A2) ; branche `docs/business-architecture` (PR #29). Restent à faire, chacune sur votre feu vert :
- chaque branche de phase, PR et fusion ;
- chaque déploiement et chaque migration en production, après `backup-now.sh` ;
- ajout de `PIN_PEPPER` (P4) et de `LEGACY_REFRESH_UNTIL` (P3) au `.env` de production ;
- installation de la tâche horaire (P7) ;
- chaque publication sur les stores, puis le relèvement de `MIN_APP_BUILD` ;
- passage de Business à `on_sale=True` (P10).

### 20.8 Arbitrages en attente

| # | Question | Phase bloquée | Proposition (non décidée) |
|---|---|---|---|
| ~~A1~~ | ~~Que faire de la branche `fix/sync-caisse-ouverture-refusee` ?~~ | — | **validé** : fusion par PR avant P3 (§20.1) |
| ~~A2~~ | ~~Quand fusionner la PR #26 ?~~ | — | **validé** : avec la branche de l'app, avant P3 (§20.1) |
| A3 | Comment exécuter la tâche horaire ? | P7 | option (a) : le cron du serveur lance une commande dans le conteneur API, mécanisme déjà utilisé pour les sauvegardes (§20.6, V-R1) |
| ~~A4~~ | ~~Premier PIN serveur du propriétaire (E2)~~ | — | **validé** : route dédiée du §20.9 (§20.1) |
| ~~A5~~ | ~~Moment de création de `store_activity_log`~~ | — | **validé** : dès P3 (§20.1) |
| A6 | Corriger l'ordre de rejeu de la caisse en P6 comme prévu, ou plus tôt, puisque le défaut existe déjà sans employés (§20.5) ? | P6 | à décider après lecture de V-R2 |
| A7 | Publier l'app à chaque phase (P3, P4, P6, P8), ou regrouper plusieurs phases dans une même publication, chacune gardant sa propre branche ? | P3 | — |
| A8 | Comment le **propriétaire** réinitialise-t-il son PIN s'il l'oublie après la migration ? Aucune décision ne couvre ce cas : le §6.1 ne traite que les employés | P4 | voir §20.9, point 6 |

### 20.9 E2 : premier PIN serveur du propriétaire (validé, A4 ; non implémenté)

**Problème**
- `PUT /members/me/pin` exige le PIN actuel, que le serveur ne connaît pas encore pour un propriétaire qui n'a jamais migré.
- TD-10 impose la migration à la première connexion en ligne, sans bloquer l'accès hors ligne avant.
- RC-1 interdit de créer un employé avant cette migration.

**Solution validée : une route dédiée, utilisable une seule fois**, par exemple `POST /members/me/pin/initialize` (nom indicatif).
1. **Authentification** : un jeton d'accès émis pour un **appareil enrôlé** (P3), **plus** un jeton d'authentification renforcée récent (`POST /auth/step-up` : mot de passe du compte, valable 5 min, lié à l'appareil et au membre, §6.7). Le mot de passe prouve que la personne possède le compte ; aucun PIN préalable n'est nécessaire.
2. **Conditions vérifiées par le serveur** :
   - le membre est le propriétaire (`role = owner`) et il est actif ;
   - la boutique n'est pas suspendue ;
   - `pin_hash IS NULL`. Sinon, la route répond `409 PIN_ALREADY_SET`, et un changement passe par `PUT /members/me/pin`.
3. **Contrôle du PIN** : 6 chiffres, règles R1 à R6 du §6.4 (`422 PIN_TOO_WEAK` en cas d'échec).
4. **Écriture atomique** : `UPDATE store_members SET pin_hash = …, credential_version = credential_version + 1, activated_at = now() WHERE id = :me AND role = 'owner' AND pin_hash IS NULL RETURNING id`. Si deux appareils migrent en même temps, l'un ne peut pas écraser le PIN de l'autre.
5. **Stockage** : `Argon2id(HMAC-SHA256(PIN_PEPPER, member_id ‖ PIN))` (TD-2), et un événement `owner_pin_initialized` au journal (table disponible depuis P3, A5).
6. **Limites** : la route n'accepte que le cas `pin_hash IS NULL`. Elle ne sert pas à réinitialiser un PIN oublié, cas qu'aucune décision ne couvre (A8).
7. **Côté app (TD-10)** :
   - à la première connexion en ligne après la mise à jour, l'app demande le mot de passe (authentification renforcée), puis le nouveau PIN à 6 chiffres, saisi deux fois ;
   - en cas de succès, elle crée le vérificateur local et efface l'ancien PIN à 4 chiffres ;
   - en cas d'échec ou d'interruption, l'ancien PIN reste valable hors ligne, et la migration est proposée de nouveau.
8. **RC-1** : `POST /stores/me/members` refuse toute création (`409 OWNER_PIN_MIGRATION_REQUIRED`) tant que le membre `owner` de la boutique a `pin_hash IS NULL`.
9. **Tests** :
   - sans authentification renforcée, ou avec une authentification expirée : 403 ;
   - appel par un caissier ou un responsable : 403 ;
   - PIN déjà défini : 409 ; PIN faible : 422 ;
   - deux appels simultanés : un seul réussit ;
   - création d'un employé refusée avant la migration, acceptée après ;
   - ancien PIN accepté hors ligne avant la migration, refusé après ;
   - aucun PIN dans les logs.

**Alternative écartée** : le propriétaire s'émettrait à lui-même un code d'activation (TD-1). C'est une étape de plus sans gain de sécurité, puisque le mot de passe prouve déjà son identité.

Cette solution est **validée** (A4, 2026-12-02). Le nom de la route reste indicatif jusqu'à l'implémentation de la phase 4. Le cas du PIN oublié par le propriétaire reste ouvert (A8).

### 20.10 Plan d'implémentation : organisation

Le contenu de chaque phase est décrit au §15. Cette sous-section propose son organisation, à valider avec les arbitrages ci-dessus.

**Prérequis**
- **Avant P1** :
  - ~~versionner ce document~~ : fait (branche `docs/business-architecture`, PR #29) ;
  - ~~V-R7 (mesure des tests sous `pos_app`)~~ : fait le 2026-12-02 (§20.6) ;
  - ~~V-P1 et V-P6~~ : faits le 2026-12-02 (§20.7). Avant chaque migration, `backup-now.sh` reste obligatoire.
- **Avant P3** : arbitrage A7 ; V-R2 (comportement sur un 401 au refresh). A1 et A2 sont exécutés (fusions du 2026-12-02). A5 est validé : la table du journal fait partie de P3.
- **Chaque phase** passe par le staging (https://macaisse-staging.duckdns.org, `docs/runbook.md`, « Staging ») avant la production.

**Branches proposées**
- Une branche par phase et par dépôt, avec le même nom dans les deux dépôts : `feat/business-p1-auth-hardening`, `feat/business-p2-store-members`, `feat/business-p3-devices`, `feat/business-p4-pin`, `feat/business-p5-permissions`, `feat/business-p6-attribution`, `feat/business-p7-members-api`, `feat/business-p8-shared-device-ui`, `feat/business-p9-activity-log`, `feat/business-p10-validation`.
- Chaque branche part de `main` après la fusion de la phase précédente. Seule exception : P5 peut avancer en parallèle de P4.
- Une seule tête Alembic : la branche qui fusionne en second fait pointer son `down_revision` sur la nouvelle tête, puis reteste `upgrade` et `downgrade`.
- Des commits atomiques, au format conventionnel en français, sans trailer `Co-Authored-By`.
- Avant chaque fusion : CI verte, revue, et votre validation. Aucune modification directe de `main`, aucun `--force`.

**Ordre et contraintes** : `P0 → P1 → P2 → P3 → (P4 ∥ P5) → P6 → P7 → P8 → P9 → P10`, avec ces contraintes :
- l'app de P6 doit être **approuvée sur les stores** avant P7, pour qu'aucun employé n'existe tant que les opérations ne portent pas leur auteur ;
- l'app de P4 doit être publiée avant P7 (RC-1) ;
- le backend est toujours déployé avant l'app ;
- `MIN_APP_BUILD` n'est relevé qu'après l'approbation sur les deux stores ;
- `LEGACY_REFRESH_UNTIL` vaut la date de publication de l'app de P3, plus 60 jours (DM-14).

**Première phase proposée** : P1. Elle ne touche que le backend, ne demande aucune publication de l'app et ne dépend d'aucun arbitrage ouvert, puisque V-D1 est validée.

---

## Annexe A : endpoints prévus

| Méthode | Route | Statut | Contrôle |
|---|---|---|---|
| POST | `/auth/login` | modifié (enrôlement) | limiteur ; `devices.enroll` |
| POST | `/auth/device/refresh` | nouveau (remplace `/auth/refresh` après la transition) | secret d'appareil |
| POST | `/auth/operator` | nouveau | jeton d'appareil ; barème PIN |
| POST | `/auth/step-up` | nouveau | jeton membre ; mot de passe du compte |
| POST | `/auth/activate` | nouveau | jeton d'appareil ; code d'activation à usage unique (barème anti-force brute) ; robustesse du PIN (§6.4) |
| POST | `/devices/enroll` | nouveau (transition) | ancien jeton du propriétaire |
| GET | `/devices` | nouveau | `devices.revoke` |
| POST | `/devices/{id}/revoke` | nouveau | `devices.revoke` + step-up |
| POST | `/devices/me/unenroll` | nouveau | file vide, caisse fermée |
| GET / POST / PATCH | `/stores/me/members[/{id}]` | nouveau | `members.manage` (+ `members.assign_role`) + step-up + `Feature.employees` |
| POST | `/stores/me/members/{id}/activation` | nouveau | `members.manage` + step-up ; génère un code d'activation (TD-1) |
| PUT | `/members/me/pin` | nouveau | soi-même, PIN actuel ; robustesse (§6.4) |
| POST | `/members/me/pin/initialize` (nom indicatif) | nouveau (validé, A4) | propriétaire seul ; appareil enrôlé + step-up ; seulement si `pin_hash IS NULL` (§20.9) |
| POST | `/members/{id}/pin/reset` | nouveau | `members.manage` + step-up ; efface le PIN et génère un code d'activation |
| GET | `/sync/changes` | modifié (phase `members`, `min_next_seq`) | jeton d'appareil |
| POST | `/sync/sales`, `/sync/returns`, `/sync/activity` | modifié / nouveau | classement §9.4 + permission par opération |
| PUT | `/sync/products`, `/sync/categories` | modifié | `catalog.edit` par opération |
| POST | `/cash-sessions…` | modifié | `cash.*` par opération |
| POST | `/cash-sessions/{id}/remote-close` | nouveau | `cash.remote_close` |
| GET | `/activity` | nouveau | `activity.view` + `Feature.employee_activity` |
| DELETE | `/users/me` | modifié | `store.delete` |

## Annexe B : ADR à créer ou à modifier

| ADR | Action | Phase |
|---|---|---|
| 0002 Multi-tenancy RLS | amender : motif `SECURITY DEFINER` pour les recherches hors contexte (droits d'exécution), FK composites | 1, 2 |
| 0003 Sync hybride | amender : enveloppe d'opération, `device_seq`, points de contrôle, ordre de synchro | 6 |
| 0006 Auth téléphone d'abord | remplacer partiellement (le compte reste ; appareil et opérateur séparés ; révocation des sessions après reset, TD-4) | 1-4 |
| 0007 Stock | amender : incrément atomique | 6 |
| 0008 Reçus | amender : nom du membre | 6 |
| 0010 Retours | amender : auteur, permission | 6 |
| 0011 Suppression | amender : purge réservée au propriétaire, nouvelles tables dans `purge_store` | 2, 5 |
| 0012 Admin plateforme | amender : clore le point ouvert, lecture admin des nouvelles tables | 1, 2 |
| 0015 Caisse | amender : auteurs, lien avec l'enrôlement, clôture à distance | 3, 6 |
| 0016 Billetterie de caisse (inclut la clôture à l'aveugle) | amender : passation (clôture puis ouverture) proposée à chaque changement de caissier, jamais imposée ; transfert du fond facultatif (DM-18, TD-5) | 8 |
| 0017 Abonnements | amender : droits Business effectifs ; désactivation automatique au déclassement et réactivation des seuls membres `plan_downgrade` ; réconciliation horaire et sur les requêtes importantes (§9.8, TD-3) | 7, 10 |
| 0018 VPS | amender si la tâche horaire de TD-3 ajoute un mécanisme planifié au serveur | 7 |
| **nouvelle** | « Membres, appareils et opérateurs » | 2 |
| **nouvelle** | « PIN des membres : vérification serveur et locale » ; remplace la règle « le PIN n'est jamais envoyé au backend » de `.claude/rules/mobile-conventions.md` et corrige la mention « PIN login » de `CLAUDE.md` | 4 |
| **nouvelle** | « Rôles et permissions » | 5 |
| **nouvelle** | « Attribution des opérations hors ligne » | 6 |
