# Ma Caisse Business — passation backend → app mobile

Ce document décrit, phase par phase, ce que le backend de la formule Business change pour l'app (`pos-mobile-app`). Il est mis à jour à chaque phase livrée.

Références : ADR-0019 (`docs/adr/0019-membres-appareils-operateurs.md`), ADR-0020 (`docs/adr/0020-pin-des-membres.md`), ADR-0021 (`docs/adr/0021-roles-et-permissions.md`), codes d'erreur (`docs/error-mapping.md`), Swagger (`/docs`).

**Ordre de déploiement :** le backend d'une phase est en production avant la version de l'app qui s'en sert. Toutes les phases restent compatibles avec l'app actuelle (1.4.x) : rien n'est obligatoire tant que `LEGACY_REFRESH_UNTIL` n'est pas fixé (voir la phase 3).

| Phase | Backend | À faire dans l'app |
|---|---|---|
| 1 — Révocation à la réinitialisation du mot de passe | livré | Gérer le 401 après une réinitialisation |
| 2 — Membres de la boutique | livré | Rien |
| 3 — Appareils enregistrés | livré | Enregistrement, secret rotatif, `DEVICE_REVOKED`, écran « Appareils », step-up |
| 4 — PIN par membre, sessions d'opérateur | livré | PIN à 6 chiffres vérifié par le serveur, vérificateur local par membre, migration du PIN du propriétaire, session de 12 h au plus |
| 5 — Rôles et permissions | livré | Afficher l'interface selon `member.permissions` ; `403 PERMISSION_DENIED` → recharger le profil |

---

## Phase 1 — Révocation des sessions à la réinitialisation du mot de passe

Après une réinitialisation du mot de passe (« mot de passe oublié », ou lien envoyé par le support), tous les jetons émis avant (accès et refresh historiques) sont refusés : `401`, `detail: "Session expired"`.

À faire : un 401 sur une route protégée déclenche déjà le refresh ; si le refresh répond lui aussi 401, renvoyer vers l'écran de connexion **sans vider la file de synchronisation** (elle repart après la reconnexion).

## Phase 2 — Membres de la boutique

Aucun changement visible : chaque boutique a désormais un membre « propriétaire » côté serveur ; login, refresh et routes répondent comme avant.

---

## Phase 3 — Appareils enregistrés

### Principe

L'app s'enregistre comme **appareil de la boutique**. Au lieu du refresh JWT, elle reçoit un **secret d'appareil** qui change à chaque renouvellement. Le propriétaire voit les appareils et peut en révoquer un (téléphone perdu, employé parti) : l'appareil est bloqué dès sa requête suivante.

En phase 3, seul le **propriétaire** enregistre un appareil (les employés arrivent en phase 4).

### Identifiant d'installation

`installation_id` = l'UUID d'installation que l'app utilise déjà pour la caisse (`cash_device_id`, envoyé comme `device_id` à `POST /cash-sessions`). Il n'est pas secret. Réenregistrer la même installation (nouveau login) révoque l'enregistrement précédent (`replaced`).

### 1. Login avec l'objet `device`

`POST /api/v1/auth/login`

```json
{
  "phone_number": "+2250700000000",
  "password": "…",
  "device": {
    "installation_id": "5b0c1e9e-…",
    "device_name": "Tablette comptoir",
    "platform": "android",
    "app_build": 21
  }
}
```

- `device_name` : 1 à 60 caractères (espaces retirés aux extrémités) ; proposer le modèle du téléphone, modifiable.
- `platform` : `android` ou `ios`. `app_build` : numéro de build (entier ≥ 0).

Réponse `200` :

```json
{
  "access_token": "eyJ…",
  "refresh_token": null,
  "token_type": "bearer",
  "expires_in": 900,
  "device_id": "0e7d…",
  "device_refresh": "<store_id>.<device_id>.<aléa>"
}
```

- `expires_in` : **900 s (15 min)** pour un appareil ; renouveler un peu avant (ou sur 401).
- `refresh_token` est `null` : ne plus le stocker.
- `device_id` : identifiant serveur de l'enregistrement (différent de `installation_id`), utile pour l'écran « Appareils ».
- `403 DEVICE_ENROLLMENT_FORBIDDEN` : le compte n'est pas propriétaire. Message : « Seul le propriétaire peut enregistrer cet appareil. »

Sans `device`, le login se comporte comme avant (`refresh_token` rempli, `device_id` et `device_refresh` à `null`) : c'est ce qui garde l'app 1.4.x fonctionnelle.

### 2. Stockage du secret

- `flutter_secure_storage`, **iOS** : `accessibility: KeychainAccessibility.first_unlock_this_device` (le renouvellement doit marcher en arrière-plan, et le secret ne doit pas partir dans une sauvegarde iCloud) ; **Android** : `encryptedSharedPreferences: true`.
- Le Keychain iOS survit à la désinstallation : au premier lancement d'une installation neuve (marqueur absent dans `SharedPreferences`), **effacer** `device_refresh`, `device_id` et les jetons du stockage sécurisé.
- Ne jamais journaliser le secret ni les jetons.

### 3. Renouvellement (rotation)

`POST /api/v1/auth/device/refresh`

```json
{ "device_refresh": "<secret actuel>" }
```

Réponse `200` : même forme que le login (`access_token`, `expires_in: 900`, `device_id`, **nouveau** `device_refresh`).

Règles impératives :

1. **Écrire le nouveau secret dans le stockage sécurisé avant tout autre usage** de la réponse. L'ancien secret n'est plus valable que **2 minutes**.
2. **Un seul renouvellement à la fois** (verrou / `Completer` partagé) : deux requêtes en parallèle qui reçoivent un 401 doivent attendre le même renouvellement.
3. Réponse perdue (timeout, coupure) : réessayer **tout de suite** avec le secret encore stocké ; dans les 2 min, le serveur l'accepte et refait une rotation.
4. Au-delà de 2 min, présenter l'ancien secret est traité comme un vol : l'appareil est **révoqué** (`DEVICE_REVOKED`). D'où la règle 1.
5. `401 UNAUTHORIZED` (« Invalid device refresh ») : secret inconnu ou abîmé, l'appareil n'est pas révoqué ; renvoyer vers le login.
6. 60 jours sans renouvellement : l'appareil est révoqué (`inactive`).

### 4. Appareil révoqué : `401 DEVICE_REVOKED`

Renvoyé par **toutes les routes protégées** et par `/auth/device/refresh` (`{"code": "DEVICE_REVOKED"}`).

- Ne pas tenter de refresh : afficher l'écran **« Appareil révoqué »** (« Cet appareil a été retiré de la boutique. Le propriétaire doit se reconnecter pour l'utiliser à nouveau. ») avec un bouton « Se reconnecter ».
- Effacer jetons et secret ; **conserver** la base locale et la file de synchronisation : après un nouveau login du propriétaire (nouvel enregistrement), la file repart.
- Bloquer les nouvelles ventes tant que l'appareil n'est pas réenregistré.

### 5. Transition depuis une app déjà connectée

Au premier lancement de la nouvelle version, si l'app a un ancien `refresh_token` et pas encore de `device_refresh` :

`POST /api/v1/devices/enroll` (sans en-tête Authorization)

```json
{ "refresh_token": "<ancien refresh JWT>", "device": { "…": "comme au login" } }
```

Réponse `200` : comme le login avec `device`. Supprimer alors l'ancien `refresh_token`.

- `403 DEVICE_ENROLLMENT_FORBIDDEN` : compte non propriétaire ; continuer avec l'ancien refresh.
- `401` / `401 LEGACY_REFRESH_EXPIRED` : demander le login (avec `device`).

Un ancien refresh ne sert qu'une fois : **dès qu'un appareil du compte est enregistré** (login avec `device` ou `/devices/enroll`), tous les anciens refresh déjà émis pour ce compte sont refusés (`401`). Une autre app 1.4.x encore connectée sur le même compte devra se reconnecter à son prochain renouvellement.

Le serveur accepte l'ancien refresh (`/auth/refresh` et `/devices/enroll`) jusqu'à `LEGACY_REFRESH_UNTIL`, réglage fixé seulement quand la nouvelle app sera adoptée. Ensuite, `/auth/refresh` répond `401 LEGACY_REFRESH_EXPIRED` → écran de login.

### 6. Écran « Appareils » (propriétaire)

`GET /api/v1/devices` → liste, actifs d'abord :

```json
[
  {
    "id": "0e7d…",
    "name": "Tablette comptoir",
    "platform": "android",
    "app_build": 21,
    "enrolled_at": "2026-12-04T09:00:00Z",
    "last_seen_at": "2026-12-04T10:15:00Z",
    "revoked_at": null,
    "revoke_reason": null,
    "is_current": true
  }
]
```

- `is_current` : l'appareil qui fait la requête (« Cet appareil »).
- `revoke_reason` : `owner_revoked` (révoqué par vous), `refresh_reuse` (révoqué par sécurité), `password_reset` (mot de passe réinitialisé), `unenrolled` (retiré depuis l'appareil), `replaced` (reconnecté), `inactive` (inutilisé depuis 60 jours).
- `last_seen_at` : dernier renouvellement (précision ~15 min).
- `403 PERMISSION_DENIED` hors propriétaire (phase 5).

### 7. Révoquer un appareil : authentification renforcée (step-up)

Les actions sensibles demandent le mot de passe, valable 5 minutes.

1. `POST /api/v1/auth/step-up` (Bearer) avec `{"password": "…"}` → `200 {"step_up_token": "…", "expires_in": 300}`.
   - `403 FORBIDDEN` : mot de passe faux (**pas** de refresh sur ce 403). `429` après 5 échecs en 15 minutes (un succès remet le compteur à zéro).
2. `POST /api/v1/devices/{id}/revoke` avec l'en-tête `X-Step-Up-Token: <step_up_token>` → `200` + l'appareil (`revoke_reason: "owner_revoked"`). Idempotent.
   - `403 STEP_UP_REQUIRED` : jeton absent, expiré, ou obtenu sur un autre appareil → redemander le mot de passe.

Garder le `step_up_token` en mémoire seulement (pas de stockage), pour enchaîner plusieurs révocations en 5 min.

Révoquer « Cet appareil » est permis : la requête suivante répondra `DEVICE_REVOKED`. Préférer le retrait ci-dessous.

### 8. Retirer cet appareil (déconnexion définitive)

`POST /api/v1/devices/me/unenroll` (Bearer, appareil enregistré) → `204`.

- Appeler seulement quand la file de synchronisation est **vide** (sinon proposer d'abord de synchroniser).
- `409 CASH_SESSION_OPEN` : clôturer la caisse d'abord.
- `422` : jeton historique (pas d'appareil).
- Puis effacer jetons, secret et données locales comme une déconnexion.

### 9. Réinitialisation du mot de passe

Une réinitialisation terminée révoque **tous** les appareils de la boutique (`password_reset`) : chacun reçoit `DEVICE_REVOKED` et le propriétaire se reconnecte sur chaque appareil (la file locale est conservée, voir § 4).

### 10. Caisse

Rien à changer : `POST /cash-sessions` continue d'envoyer `device_id` = `installation_id`. Le serveur rattache aussi la session à l'appareil enregistré (lu dans le jeton).

### Contenu du jeton d'accès (pour information)

Claims ajoutés pour un appareil : `dev` (id de l'enregistrement), `mid` (membre), `ver: 2`. `sub` reste le compte du propriétaire. Ne pas en dépendre côté app : se fier aux réponses de l'API.

### Recette suggérée

1. Login avec `device` → `refresh_token: null`, `expires_in: 900`.
2. Attendre 15 min (ou forcer) → renouvellement, nouveau secret stocké.
3. Couper le réseau pendant un renouvellement, relancer → accepté (délai de grâce).
4. Depuis un 2ᵉ appareil, révoquer le 1ᵉʳ (step-up) → écran « Appareil révoqué » sur le 1ᵉʳ, file conservée ; nouveau login → la file se synchronise.
5. Installer la nouvelle version par-dessus la 1.4.x connectée → enregistrement automatique par `/devices/enroll`, sans ressaisie.
6. iOS : désinstaller / réinstaller → aucun ancien secret réutilisé.

---

## Phase 4 — PIN par membre et sessions d'opérateur

### Principe

Chaque membre a son PIN à **6 chiffres**. Connecté, l'app le fait vérifier par le serveur (`POST /auth/operator`) et reçoit un **jeton d'opérateur**. Hors ligne, elle le vérifie elle-même contre un **vérificateur local par membre**, créé après une vérification en ligne réussie (jamais avant).

Les règles « le PIN n'est jamais envoyé au backend » et « 5 tentatives puis 5 min » sont remplacées (`.claude/rules/mobile-conventions.md`, ADR-0020).

En phase 4, il n'existe que le propriétaire : l'écran de choix du profil et l'activation des employés arrivent avec les phases 7 et 8. Le contrat des employés est déjà décrit ci-dessous (§ 6).

### 1. Profil du membre de l'appareil

Le login avec `device` (et `/auth/device/refresh`) renvoie maintenant `member_id` : le propriétaire.

`GET /api/v1/members/me` (jeton d'appareil) :

```json
{ "id": "…", "display_name": "Awa", "role": "owner", "credential_version": 1, "pin_set": false }
```

### 2. Migration du PIN du propriétaire (4 → 6 chiffres)

- Tant que `pin_set` est `false`, l'**ancien PIN local à 4 chiffres reste accepté hors ligne**. Ne jamais bloquer l'accès faute de réseau.
- À la première occasion en ligne : écran « Choisissez un nouveau code à 6 chiffres ». Demander le mot de passe (`POST /auth/step-up`), puis le nouveau PIN deux fois :

`POST /api/v1/members/me/pin/initialize` + `X-Step-Up-Token`

```json
{ "pin": "482915" }
```

→ `200` : **jeton d'opérateur** (format au § 4). Alors créer le vérificateur local et **effacer l'ancien PIN à 4 chiffres** (refusé ensuite).

- `422 PIN_TOO_WEAK` (`details.reason`) : faire choisir un autre PIN. `409 PIN_ALREADY_SET` : déjà fait (depuis un autre appareil) → passer à la saisie du PIN (§ 3).
- Interruption ou échec : l'ancien PIN reste valable, reproposer plus tard.

### 3. Ouvrir une session par PIN

En ligne :

`POST /api/v1/auth/operator` (jeton d'appareil)

```json
{ "member_id": "…", "pin": "482915" }
```

→ `200` : jeton d'opérateur. Recalculer le vérificateur local de ce membre avec le PIN tapé.

Erreurs (**403, pas 401** : ne pas rafraîchir le jeton ni renvoyer le PIN automatiquement) :

| Code | Que faire |
|---|---|
| `403 PIN_INVALID` | « Code incorrect ». Si `details.retry_after_seconds` : afficher le compte à rebours |
| `429 PIN_LOCKED` | attente en cours : compte à rebours (`Retry-After`) |
| `403 PIN_BLOCKED` | 10 échecs. Propriétaire : « Code bloqué » → mot de passe → nouveau PIN (§ 5). Employé : « Demandez au propriétaire » |
| `403 PIN_NOT_SET` | propriétaire : migration (§ 2) ; employé : activation (§ 6) |
| `422 PIN_TOO_WEAK` | (choix d'un PIN) autre PIN |

Barème du serveur, à reproduire localement hors ligne : aucune attente jusqu'à 4 échecs, puis 30 s, 1 min, 5 min, 15 min, 1 h, et blocage au 10e. Localement, décompter l'attente avec une **horloge monotone** ; après un redémarrage, réarmer le temps restant complet ; si l'heure recule, garder le maximum.

Hors ligne : vérificateur `pin:<member_id>` présent **et** `credential_version` égale à celle connue → session locale. Sinon : « Connexion internet requise pour ce profil ».

### 4. Jeton d'opérateur et limite de 12 h

```json
{
  "access_token": "eyJ…",
  "token_type": "bearer",
  "expires_in": 900,
  "operator_session_expires_at": "2026-12-04T21:15:00Z",
  "member": { "id": "…", "display_name": "Awa", "role": "owner", "credential_version": 2, "pin_set": true },
  "roster_version": 1
}
```

- Utiliser ce jeton pour les requêtes tant que la session dure (il remplace le jeton d'appareil).
- **Renouvellement** : `POST /auth/device/refresh` avec `{"device_refresh": "…", "operator_token": "<jeton d'opérateur en cours, même expiré>"}`. La réponse contient, en plus des champs habituels :
  - `operator` : nouveau jeton d'opérateur (même session) ;
  - ou `operator: null` et `operator_session_end_reason` : `expired` (12 h), `credential_changed` (PIN changé ou réinitialisé), `member_disabled`, `invalid` → retour à la saisie du PIN. Le jeton d'appareil et le nouveau `device_refresh` restent valables : **les enregistrer comme d'habitude**.
- `401 OPERATOR_SESSION_EXPIRED` sur une route : 12 h dépassées, PIN changé ou réinitialisé, ou membre désactivé → saisie du PIN (pas de refresh).
- Le `step_up_token` est lié au membre qui l'a obtenu : l'oublier au changement d'utilisateur (`403 STEP_UP_REQUIRED` sinon).
- Localement : verrouillage après 5 min d'inactivité (le déverrouillage redemande le PIN **du même membre**) et fin de session à 12 h, mesurée avec l'horloge monotone (`elapsedRealtime`).
- Ne jamais garder le PIN en mémoire après la vérification.

### 5. Changer son PIN

`PUT /api/v1/members/me/pin` (jeton d'opérateur ou d'appareil) :

- avec le PIN actuel : `{"current_pin": "482915", "new_pin": "731604"}` (barème appliqué au PIN actuel) ;
- **propriétaire qui a oublié son PIN ou l'a bloqué** : `{"new_pin": "731604"}` + `X-Step-Up-Token` (mot de passe).

→ `200` : nouveau jeton d'opérateur, `credential_version` augmentée. Recalculer le vérificateur local. Sur les **autres** appareils, l'ancien vérificateur ne vaut plus dès qu'ils connaissent la nouvelle version (en ligne : la session est refusée au renouvellement, `credential_changed`).

### 6. Employés (préparation des phases 7 et 8)

- Le propriétaire obtient un **code d'activation** pour un employé : `POST /members/{id}/pin/reset` + `X-Step-Up-Token` → `{"member_id", "activation_code": "12345678", "expires_at"}`. **Afficher le code une seule fois** (valable 24 h) ; il efface l'éventuel ancien PIN de l'employé.
- Sur un appareil enregistré et en ligne, l'employé choisit son profil, saisit le code puis son PIN (deux fois) : `POST /auth/activate` `{"member_id", "activation_code", "pin"}` → jeton d'opérateur. Créer son vérificateur local.
- `403 ACTIVATION_INVALID` : code faux, expiré ou déjà utilisé ; après 5 codes faux il est effacé → demander un nouveau code au propriétaire.

### 7. Règles de robustesse (copie dans l'app)

Refuser avant l'envoi, avec les mêmes motifs que le serveur (`details.reason`) :

- `repeated` : un seul chiffre (`000000`) ;
- `sequence` : suite croissante ou décroissante de pas 1 (`012345`, `987654`) ;
- `pattern` : `ABABAB`, `ABCABC`, `AABBCC`, `ABCCBA` ;
- `common` : liste figée (copier `_COMMON` de `app/modules/members/pin_policy.py`) ;
- `predictable_date` : date de l'année en cours ou précédente aux formats `JJMMAA`, `AAMMJJ`, `MMJJAA` ; `0101AA`, `3112AA`, `AA0101`, `AA1231`.

Le serveur fait autorité (son horloge décide de « l'année en cours »). Conseiller, sans l'interdire, de ne pas utiliser sa date de naissance.

### Recette suggérée (phase 4)

1. Mettre à jour l'app hors ligne → l'ancien PIN à 4 chiffres ouvre toujours l'app.
2. En ligne → mot de passe puis nouveau PIN à 6 chiffres ; l'ancien est refusé ensuite.
3. Hors ligne → le nouveau PIN ouvre l'app (vérificateur local).
4. 5 PIN faux en ligne → compte à rebours de 30 s ; 10 → bloqué ; mot de passe → nouveau PIN.
5. Laisser une session ouverte plus de 12 h → retour à la saisie du PIN, même en avançant ou reculant l'heure du téléphone.
6. Changer le PIN sur l'appareil A → sur B, l'ancien PIN n'ouvre plus de session en ligne.

---

## Phase 5 — Rôles et permissions

### Principe

Chaque route métier exige une **permission**, accordée par le **rôle** du membre (`owner`, `manager`, `cashier`). Le serveur relit le rôle en base à chaque requête. Le propriétaire a toutes les permissions : **rien ne change pour lui**.

L'app ne contient **aucune matrice** rôle → permissions, seulement les clés : elle affiche ou masque selon la liste reçue.

### 1. Liste des permissions du membre

`member.permissions` (liste de clés triée) est renvoyé par :

- `GET /api/v1/members/me` ;
- les réponses qui ouvrent ou renouvellent une session d'opérateur (`POST /auth/operator`, `POST /auth/activate`, `POST /members/me/pin/initialize`, `PUT /members/me/pin`, et `operator.member` de `/auth/device/refresh`).

```json
{ "id": "…", "display_name": "Koffi", "role": "cashier", "credential_version": 2, "pin_set": true,
  "permissions": ["cash.close", "cash.open", "catalog.view", "sales.create", "store.view"] }
```

La garder en cache avec le profil (hors ligne, l'app applique la dernière liste connue ; le serveur fait autorité à la synchronisation).

### 2. Clés et écrans concernés

| Clé | Écran ou action |
|---|---|
| `catalog.view` | catalogue, recherche, code-barres |
| `catalog.edit` | créer, modifier, supprimer un produit ou une catégorie, import |
| `sales.create` | encaisser |
| `sales.view_all` | historique des ventes, détail, réimpression du reçu, résumé du jour |
| `returns.create` | retours |
| `cash.open`, `cash.close` | ouvrir, fermer la caisse |
| `cash.movement` | entrées et sorties d'espèces |
| `cash.view` | historique des sessions de caisse |
| `stock.adjust` | inventaire |
| `store.view` | infos de la boutique, logo, formule en cours |
| `store.settings` | modifier la boutique, le logo, les reçus |
| `subscription.manage` | changer de formule, demandes, historique |
| `members.manage` | employés (réinitialiser un PIN, codes d'activation) |
| `devices.enroll`, `devices.revoke` | écran « Appareils », retirer cet appareil |
| `account.manage` | profil du compte, e-mail |
| `store.delete` | supprimer le compte |

Le caissier n'a pas encore accès à ses propres ventes ni à sa session de caisse passée : ce sera la phase 6. En attendant, masquer l'historique pour lui.

### 3. `403 PERMISSION_DENIED`

```json
{ "detail": "You do not have permission to do this.", "code": "PERMISSION_DENIED", "field": null,
  "details": { "permission": "sales.view_all" } }
```

- Message : « Vous n'avez pas accès à cette action. »
- Recharger `GET /members/me` (le rôle a pu changer) et rafraîchir l'interface. **Ne pas déconnecter**, ne pas rafraîchir le jeton.
- Remplace `OWNER_REQUIRED` (appareils, réinitialisation de PIN).

### 4. Ancien jeton (app 1.x)

Inchangé : un ancien jeton est celui du propriétaire, il a toutes les permissions.

### Recette suggérée (phase 5)

1. Propriétaire : tous les écrans restent accessibles.
2. Gérant et caissier (après la phase 7, ou créés en base sur le staging) : les écrans sans permission sont masqués ; un appel forcé reçoit `403 PERMISSION_DENIED` sans déconnexion.
3. Changer le rôle d'un membre côté serveur : au `403` suivant, l'app recharge le profil et met l'interface à jour.
