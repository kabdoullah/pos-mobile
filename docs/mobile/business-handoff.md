# Ma Caisse Business — passation backend → app mobile

Ce document décrit, phase par phase, ce que le backend de la formule Business change pour l'app (`pos-mobile-app`). Il est mis à jour à chaque phase livrée.

**Architecture de l'app pour la phase 8** (où placer chaque contrat ci-dessous, découpage en PR, tests) : `docs/mobile/business-phase8-flutter.md`.

Références : ADR-0019 (`docs/adr/0019-membres-appareils-operateurs.md`), ADR-0020 (`docs/adr/0020-pin-des-membres.md`), ADR-0021 (`docs/adr/0021-roles-et-permissions.md`), codes d'erreur (`docs/error-mapping.md`), Swagger (`/docs`).

**Ordre de déploiement :** le backend d'une phase est en production avant la version de l'app qui s'en sert. Toutes les phases restent compatibles avec l'app actuelle (1.4.x) : rien n'est obligatoire tant que `LEGACY_REFRESH_UNTIL` n'est pas fixé (voir la phase 3).

| Phase | Backend | À faire dans l'app |
|---|---|---|
| 1 — Révocation à la réinitialisation du mot de passe | livré | Gérer le 401 après une réinitialisation |
| 2 — Membres de la boutique | livré | Rien |
| 3 — Appareils enregistrés | livré | Enregistrement, secret rotatif, `DEVICE_REVOKED`, écran « Appareils », step-up |
| 4 — PIN par membre, sessions d'opérateur | livré | PIN à 6 chiffres vérifié par le serveur, vérificateur local par membre, migration du PIN du propriétaire, session de 12 h au plus |
| 5 — Rôles et permissions | livré | Afficher l'interface selon `member.permissions` ; `403 PERMISSION_DENIED` → recharger le profil |
| 6a — Auteur des opérations | livré (staging) | Enveloppe `author` et `device_seq` sur chaque opération, en-têtes de contact, `min_next_seq`, écran « Opérations refusées », ventes du caissier |
| 6b — Opérations hors ligne d'un membre désactivé ou d'un appareil révoqué | livré (staging) | Nouveaux codes de refus, écran « Opérations à vérifier » |
| 7a — Gestion des employés | livré (staging) | Écran « Employés », delta `roster` appliqué sur chaque appareil, `DEVICES_OUTDATED` |
| 7b — Déclassement de formule, jeton d'appareil seul | livré (staging) | Motif `plan_downgrade`, `OPERATOR_SESSION_REQUIRED`, catalogue poussé avec une session d'opérateur |
| 8 — Interface Flutter, appareil partagé | — | Tout ce qui précède, plus le choix du profil, l'activation, la passation de caisse et la limite de 7 jours : voir `business-phase8-flutter.md` |
| 9 — Journal d'activité | livré (staging) | Envoyer la file d'événements (`POST /sync/activity`) ; écran « Activité » (`GET /activity`) |
| 10 — Validation globale | livré (staging) | Heure du téléphone en avance : plus de 422 (voir « Phase 10 ») |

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
- **Sans redemander le mot de passe** (ADR-0022) : si la réponse de `POST /auth/login` contient `first_pin_token`, le garder dans le stockage sécurisé et l'envoyer dans `X-First-Pin-Token` à la place de `X-Step-Up-Token` (24 h, cette route seulement). L'effacer une fois le PIN créé, à la déconnexion, et sur `403 STEP_UP_REQUIRED` (redemander alors le mot de passe).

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
| `sales.view_own` | ses ventes du jour (historique, détail, reçu, résumé) — phase 6a |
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

Depuis la phase 6a, le caissier (`sales.view_own` sans `sales.view_all`) voit ses ventes du jour ; l'historique des sessions de caisse reste réservé à `cash.view` (sa session en cours : `GET /cash-sessions/active`).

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

---

## Phase 6a — Auteur des opérations

### Principe

Chaque opération dit **qui** l'a faite et **sur quel appareil**, figé au moment de sa création, même hors ligne. La file de synchronisation **ne dépend plus de l'opérateur connecté** : changer d'opérateur ne la vide pas, ne la filtre pas et ne la réécrit pas. Le serveur vérifie la permission de l'**expéditeur** (le jeton de la requête) **et** celle de l'**auteur** de chaque opération.

**Envoyer la file avec le jeton d'appareil** (celui de `/auth/device/refresh`, sans session d'opérateur), pas avec le jeton d'opérateur : un caissier connecté ne peut pas envoyer un retour ou un mouvement de caisse, même fait plus tôt par le gérant (403 `PERMISSION_DENIED` pour toute la requête). Les actions faites en ligne par l'opérateur utilisent son jeton d'opérateur.

### 1. Compteur `device_seq`

- Table Drift `device_state(device_id, next_seq)`, **jamais effacée** par `wipeBusinessData`.
- À chaque création d'opération (vente, retour, ouverture, mouvement, clôture de caisse), dans la même transaction Drift : `seq = next_seq`, puis `next_seq = seq + 1`. Premier `seq` : 1. Strictement croissant, indépendant de l'heure du téléphone.
- Nouvel enregistrement d'appareil (nouveau `device_id`) : nouvel espace de séquences.
- Le serveur renvoie `min_next_seq` à chaque contact (§3) : garder `next_seq = max(next_seq, min_next_seq)`. Cela protège d'un effacement local accidentel.

### 2. Enveloppe `author`

Ajoutée aux tables locales et à la charge utile JSON de `POST /sync/sales`, `POST /sync/returns`, `POST /sales`, `POST /cash-sessions`, `POST /cash-sessions/{id}/movements` et `POST /cash-sessions/{id}/close` :

```json
"author": {
  "member_id": "…",          // opérateur de la session au moment de la création
  "device_id": "…",          // store_devices.id de l'enregistrement courant
  "device_seq": 42,          // 1 ≤ seq < 2^53
  "auth_level": "server"     // "server" : session ouverte par POST /auth/operator (ou activate) ; "device" : PIN vérifié localement, hors ligne
}
```

- `created_at` reste l'horloge du téléphone, **informatif** (affichage, reçus).
- Une opération déjà en file avant la mise à jour de l'app n'a pas d'enveloppe : l'envoyer telle quelle. Le serveur l'accepte si la boutique n'a qu'un membre actif ; sinon il répond **426 `UPGRADE_REQUIRED`** pour tout le lot. Dans une boutique avec employés, une app à jour envoie donc toujours `author`.

### 3. En-têtes de contact et `min_next_seq`

Sur `/sync/*` (y compris `GET /sync/changes`), `/cash-sessions*`, `POST /sales` et `POST /auth/device/refresh`, envoyer :

- `X-Device-Seq-Head` : dernière séquence **allouée** (`next_seq - 1`, 0 si aucune) ;
- `X-Roster-Version` : `roster_version` des membres **appliquée** localement (après avoir effacé les vérificateurs des membres désactivés, terminé la session concernée et mis à jour les permissions en cache — jamais avant).

Réponse : en-tête `X-Min-Next-Seq` (et champ `min_next_seq` de `/auth/device/refresh`). Valeurs négatives ou ≥ 2^53 : 422.

### 4. Ordre au retour du réseau

1. `POST /auth/device/refresh` (avec les en-têtes) ;
2. appliquer immédiatement le delta des membres reçu (phase 7) ;
3. pousser la file **dans l'ordre de `device_seq`** : la caisse doit arriver dans l'ordre ouverture → mouvements → clôture, le serveur ne réordonne pas ; les ventes avant leurs retours ;
4. `GET /sync/changes`.

### 5. Refus définitifs : écran « Opérations refusées »

Dans les réponses de lot, un statut **`rejected`** (désormais aussi pour les ventes) avec `error_code` :

| `error_code` | Cause |
|---|---|
| `device_mismatch` | `author.device_id` n'est ni cet appareil ni un ancien enregistrement de la même installation |
| `member_not_in_store` | auteur inconnu dans la boutique |
| `member_disabled` | auteur désactivé |
| `permission_denied` | le rôle de l'auteur n'a pas la permission (ex. retour d'un caissier) |
| `plan_required`, `sale_not_found`, `quantity_exceeded`, … | inchangés (retours) |

- Ne **jamais** renvoyer une opération `rejected` : la retirer de la file et la placer dans « Opérations refusées » (visible du propriétaire, avec le motif).
- `failed` reste réessayable.
- Routes directes (`POST /sales`, caisse) : 403 avec les codes `DEVICE_MISMATCH`, `MEMBER_NOT_IN_STORE`, `MEMBER_DISABLED`, `PERMISSION_DENIED` (`details.permission`), voir `docs/error-mapping.md`.
- Un renvoi d'une opération déjà enregistrée n'est jamais refusé (`already_exists`).

### 6. Ce que l'app peut afficher

- Ventes, retours, mouvements : `performed_by_member_id`, `attribution_status` (`verified`, `legacy` ; `offline_window` arrive en phase 6b). Sessions de caisse : `opened_by_member_id`, `closed_by_member_id`.
- Le reçu PDF du serveur imprime le nom de l'**employé** vendeur ; pour le propriétaire, le nom du compte comme avant. Le reçu Bluetooth de l'app doit suivre la même règle (nom du membre de l'enveloppe, sauf propriétaire).
- La même règle vaut pour le **reçu de retour**, produit par l'app seule (le serveur n'en génère pas) : nom du membre auteur du retour (enveloppe `author`, `performed_by_member_id` de `SaleReturnResponse`), et pour le propriétaire le nom des Réglages comme avant. Jamais le nom du vendeur de la vente d'origine.
- Caissier : `GET /sales`, `/sales/today/summary`, `/sales/{id}`, `/sales/{id}/receipt` ne portent que sur **ses ventes du jour** (une autre vente : 404). Afficher « Mes ventes du jour ».

### 7. Phase 6b

Voir la section « Phase 6b » ci-dessous.

### Recette suggérée (phase 6a)

1. Boutique à un seul membre, ancienne app : les ventes passent (`attribution_status: legacy`).
2. App à jour : chaque vente porte `author` ; `GET /sales/{id}` renvoie `performed_by_member_id` et `verified`.
3. Changer d'opérateur avec des ventes en file : la file part intacte, chaque vente garde son auteur.
4. File envoyée avec le jeton d'appareil : un retour fait par le gérant est `created` ; un retour au nom d'un caissier est `rejected`, `permission_denied`, visible dans « Opérations refusées ».
5. Effacer les données locales puis se reconnecter : `next_seq` repart de `min_next_seq`.
6. Caissier : l'historique n'affiche que ses ventes du jour.

## Phase 6b — Opérations hors ligne d'un membre désactivé ou d'un appareil révoqué

### Principe

Le serveur classe chaque opération par son `device_seq`, comparé aux en-têtes de contact (`X-Device-Seq-Head`, `X-Roster-Version`) qu'il a reçus de l'appareil. **L'horloge du téléphone n'intervient jamais.** Ces en-têtes doivent donc être envoyés à **chaque** contact, refresh compris.

| L'opération a été créée… | Résultat |
|---|---|
| avant la désactivation / révocation | `created`, `verified` |
| après, mais avant que l'appareil le sache | `created`, `attribution_status: offline_window` (acceptée, signalée au propriétaire) |
| après que l'appareil l'a su | `rejected` (`member_disabled` ou `author_device_revoked`), journalisée comme anomalie |

Conséquence pour l'app : dès que le delta des membres (phase 7) indique qu'un membre est désactivé, **ne plus créer aucune opération à son nom** (effacer son vérificateur de PIN, terminer sa session). Les opérations déjà en file partent normalement.

### 1. Nouveaux codes de refus

| `error_code` (lot) / code (403) | Cause | Action app |
|---|---|---|
| `author_not_seen_on_device` / `AUTHOR_NOT_SEEN_ON_DEVICE` | l'auteur n'a jamais ouvert de session **en ligne** sur cette installation (`/auth/operator` ou `/auth/activate`) | ne doit pas arriver : le vérificateur local n'existe qu'après une vérification en ligne ; placer dans « Opérations refusées » |
| `member_disabled` / `MEMBER_DISABLED` | membre désactivé et l'appareil le savait | « Opérations refusées » |
| `author_device_revoked` / `AUTHOR_DEVICE_REVOKED` | récupération de la file d'un appareil révoqué : opération créée après qu'il a appris sa révocation | « Opérations refusées » |

Le propriétaire qui a enregistré l'appareil est toujours accepté comme auteur. Un membre activé sur la tablette A doit ouvrir une session en ligne sur B avant d'y travailler hors ligne (c'est déjà le cas : pas de vérificateur local sans vérification en ligne).

### 2. Appareil révoqué

- `POST /auth/device/refresh` renvoie 401 `DEVICE_REVOKED` : **envoyer quand même** `X-Device-Seq-Head` et `X-Roster-Version` sur cette requête, c'est elle qui fixe la limite des opérations acceptées.
- Afficher « Appareil révoqué », bloquer toute nouvelle opération, **conserver la file**.
- Récupération : le propriétaire se reconnecte (mot de passe) sur la **même installation** (même `installation_id`) ; l'app pousse l'ancienne file **telle quelle** (l'`author.device_id` reste l'ancien enregistrement) avec le nouveau jeton. Ne pas renuméroter `device_seq`.

### 3. Écran « Opérations à vérifier » (propriétaire, gérant)

`GET /operations/to-review?limit=50&cursor=…` (permission `activity.view` ; caissier : 403 `PERMISSION_DENIED`) :

```json
{
  "items": [
    {"kind": "sale", "id": "…", "member_id": "…", "device_id": "…", "device_seq": 118,
     "created_at": "2026-12-05T09:12:00Z", "amount": "1500.00", "received_at": "2026-12-05T10:40:03Z"}
  ],
  "next_cursor": "…",
  "has_more": true
}
```

- `kind` : `sale`, `return`, `cash_movement`, `cash_open`, `cash_close` (pour les deux derniers, `id` est la session de caisse).
- Tri : heure **serveur** de réception, du plus récent au plus ancien. `created_at` (horloge du téléphone) est informatif.
- `amount` : chaîne décimale (`Decimal.parse`), montant de la vente, du remboursement, du mouvement, du fond d'ouverture ou du montant compté.
- Le détail s'ouvre avec les routes existantes (`GET /sales/{id}`, caisse…), où `attribution_status` vaut `offline_window`.

### Recette suggérée (phase 6b)

1. Caissier activé sur la tablette, ventes hors ligne ; le propriétaire le désactive (phase 7, ou en base sur le staging) ; la tablette revient en ligne **sans** avoir appliqué le delta : les ventes passent en `offline_window` et apparaissent dans « Opérations à vérifier ».
2. Après application du delta, une vente forcée au nom du caissier est `rejected`, `member_disabled`.
3. Appareil révoqué hors ligne avec des ventes en file : le refresh renvoie 401 ; reconnexion du propriétaire sur la même installation, la file passe (`offline_window` pour les ventes d'après la révocation).
4. Un caissier activé sur A, vente en son nom envoyée depuis B : `author_not_seen_on_device`.
5. Changer l'heure du téléphone (avance ou recul) : même classement.

## Phase 7a — Gestion des employés (API)

### 1. Écran « Employés » (propriétaire)

| Action | Requête | Notes |
|---|---|---|
| Lister | `GET /members` | tous les membres, désactivés compris : `id`, `display_name`, `role`, `is_active`, `disabled_reason` (`manual` / `plan_downgrade`), `disabled_at`, `activated_at`, `pin_set`, `credential_version`, `roster_version`, `created_at` |
| Ajouter | `POST /members` `{display_name, role: manager\|cashier}` + `X-Step-Up-Token` | 201 `{member, activation_code, expires_at}` : **afficher le code une seule fois** (8 chiffres, 24 h), à remettre à l'employé qui l'utilise dans `POST /auth/activate` |
| Nouveau code | `POST /members/{id}/pin/reset` + step-up | code expiré, PIN oublié ou bloqué |
| Modifier | `PATCH /members/{id}` `{display_name?, role?, is_active?}` + step-up | champs absents inchangés |

Erreurs à traiter (détail dans `docs/error-mapping.md`) :

| Code | Message à l'utilisateur |
|---|---|
| `PLAN_REQUIRED` (403) | proposer la formule Business (désactiver reste possible sans) |
| `OWNER_PIN_MIGRATION_REQUIRED` (409) | « Définissez d'abord votre code PIN » → `POST /members/me/pin/initialize` |
| `DEVICES_OUTDATED` (409) | « Mettez l'app à jour sur tous les appareils » (`details.outdated_devices`), ou révoquer l'ancien appareil |
| `MEMBER_NAME_TAKEN` (409) | nom déjà utilisé par un membre actif (insensible à la casse) |
| `OWNER_NOT_EDITABLE` (403) | le propriétaire se modifie depuis son profil |
| `STEP_UP_REQUIRED` (403) | redemander le mot de passe (`POST /auth/step-up`) |

### 2. Liste des membres sur chaque appareil

- Garder localement la liste des membres et sa `roster_version` (miroir lecture seule, Drift 12).
- `POST /auth/device/refresh` : envoyer `X-Roster-Version` (déjà demandé en 6a) **et `app_build`** dans le corps (versionCode installé). La réponse porte `roster: {roster_version, members}` : les membres changés depuis la version envoyée (tous si l'en-tête manque).
- `GET /sync/changes` : même `roster` sur la **première page** (sans `cursor`) ; `null` ensuite.
- Appliquer le delta **avant** de pousser la file : pour chaque membre reçu, remplacer la ligne locale. Si `is_active` est faux ou si `credential_version` a changé : effacer son vérificateur de PIN local (`pin:<member_id>`), terminer sa session s'il est l'opérateur courant. Un membre désactivé disparaît du sélecteur de profil.
- Un membre réactivé doit se reconnecter **en ligne** (PIN vérifié par le serveur) sur chaque appareil.

### 3. Effet d'une désactivation

- Les sessions d'opérateur du membre sont coupées dès sa requête suivante (401 `OPERATOR_SESSION_EXPIRED`).
- Ses opérations hors ligne déjà en file sont classées comme en 6b (`offline_window` tant que l'appareil ne savait pas).

### Recette suggérée (phase 7a)

1. Propriétaire sans PIN : « Ajouter » renvoie `OWNER_PIN_MIGRATION_REQUIRED`.
2. Ajouter un caissier, noter le code, l'activer sur la tablette (PIN choisi), puis ouvrir sa session.
3. Renommer et passer gérant : le sélecteur de profil d'une autre tablette se met à jour au refresh suivant.
4. Désactiver : la session du membre se coupe ; son profil disparaît des tablettes après refresh.
5. Réactiver : il doit se reconnecter en ligne.

## Phase 7b — Déclassement de formule et jeton d'appareil seul

### 1. Fin de la formule Business

- Quand les droits Business se terminent, le serveur désactive tous les employés (`disabled_reason: plan_downgrade`) ; le propriétaire reste actif. Au retour en Business, seuls ces employés sont réactivés ; ceux désactivés à la main restent désactivés.
- L'app l'apprend par le delta `roster` (refresh, `/sync/changes`) : même traitement qu'une désactivation (effacer les vérificateurs, fermer la session, retirer du sélecteur). Les opérations hors ligne faites entre-temps sont classées comme en 6b (`offline_window` tant que l'appareil ne savait pas).
- Réactivé : l'employé se reconnecte **en ligne** sur chaque appareil.
- Écran « Employés » : afficher le motif `plan_downgrade` (« Suspendu : formule Business expirée ») différemment de `manual` (« Désactivé »).

### 2. Jeton d'appareil seul : droits réduits dès qu'un employé est actif

| Jeton | Droits |
|---|---|
| obtenu par `POST /auth/login` (mot de passe saisi) | ceux du propriétaire, pendant sa durée de vie (15 min) |
| renouvelé par `POST /auth/device/refresh`, sans session d'opérateur | pousser la file (`/sync/sales`, `/sync/returns`, caisse : chaque opération garde son `author`), `GET /sync/changes`, ouvrir une session (`/auth/operator`, `/auth/activate`), `GET /members/me` |
| session d'opérateur (PIN) | ceux du rôle du membre |

- Toute autre route avec le jeton d'appareil seul : **403 `OPERATOR_SESSION_REQUIRED`** (`details.permission`). Réaction : afficher le sélecteur de profil / l'écran PIN, ne **jamais** déconnecter. Le propriétaire aussi passe par son PIN.
- Conséquence : pousser le **catalogue** modifié (`PUT /sync/products`, `/sync/categories`, permission `catalog.edit`) exige une session d'opérateur qui a cette permission. Garder les produits « dirty » tant qu'aucune session adaptée n'est ouverte ; les envoyer à la prochaine.
- Boutique sans employé actif : rien ne change.

### Recette suggérée (phase 7b)

1. Boutique Business avec un caissier ; laisser expirer la période (staging : période courte) : au refresh suivant, le caissier disparaît du sélecteur (`plan_downgrade`).
2. Payer de nouveau (validation admin) : le caissier revient, et doit se reconnecter en ligne.
3. Avec un employé actif : app au repos sans session (jeton renouvelé) → ouvrir « Employés » renvoie `OPERATOR_SESSION_REQUIRED` → l'app propose le PIN.
4. Ventes en file envoyées sans session : elles passent ; produit modifié hors ligne : envoyé à la prochaine session d'un gérant ou du propriétaire.

---

## Phase 9 — Journal d'activité

### 1. Événements de l'appareil : `POST /sync/activity`

Les événements mis en file en 8.6 s'envoient ici, **après** les ventes, retours et opérations de caisse du même lot (ils citent parfois une session de caisse). Jeton d'appareil seul accepté (permission `store.view`) : chaque événement porte son `author`, contrôlé comme une opération (appareil, appartenance, session vue sur l'installation, classement §9.4).

```json
{"events": [
  {"id": "<uuid client>", "event_type": "operator_switched",
   "author": {"member_id": "<entrant>", "device_id": "<store_devices.id>", "device_seq": 42, "auth_level": "device"},
   "occurred_at": "2026-12-07T10:00:00Z",
   "details": {"from_member_id": "<sortant, absent au premier choix>"}},
  {"id": "…", "event_type": "pin_locked", "author": {"member_id": "<membre bloqué>", …}, "occurred_at": "…"},
  {"id": "…", "event_type": "cash_handover_skipped", "author": {"member_id": "<sortant>", …}, "occurred_at": "…",
   "details": {"to_member_id": "<entrant>", "cash_session_id": "<session restée ouverte>"}}
]}
```

- Chaque événement consomme un `device_seq`, alloué dans la même transaction que sa mise en file (comme une opération).
- `details` n'accepte **que** ces champs (422 sinon) : ne jamais y mettre de PIN, de nom saisi ni de texte libre.
- Lot de 50 au plus. Résultats par événement, dans l'ordre : `created`, `already_exists` (renvoi : retirer de la file), `rejected` (définitif : retirer de la file, ranger dans « Opérations refusées ») avec `error_code` — mêmes refus d'auteur que les ventes, plus `member_not_in_store` (cible inconnue) et `cash_session_not_found` (session absente du serveur : envoyer d'abord l'ouverture de caisse) — ou `failed` (réessayer plus tard).
- Pas de contrôle de formule : un appareil déclassé vide sa file normalement.

### 2. Écran « Activité » : `GET /activity`

Permission `activity.view` (propriétaire, gérant) **et** formule Business (`Feature.employee_activity`, sinon 403 `PLAN_REQUIRED`).

| Paramètre | Rôle |
|---|---|
| `member_id` | activité d'un membre : ce qu'il a fait **et** ce qui le vise (désactivation, changement d'opérateur…) |
| `from`, `to` | période, en heure **serveur** (`from` inclus, `to` exclu), ISO 8601 |
| `kind` (répétable) | `sale`, `return`, `cash_movement`, `cash_open`, `cash_close`, `stock_adjustment`, `event` |
| `cursor`, `limit` | pagination (50 par défaut, 100 au plus), du plus récent au plus ancien |

Chaque ligne : `kind`, `event_type` (pour `event` : `product_updated`, `member_disabled`, `operator_switched`…), `id`, `member_id` (auteur ; `null` = ancienne opération, système ou support), `target_member_id`, `device_id`, `at` (heure serveur, sert au tri), `client_at` (horloge du téléphone, informative), `attribution_status`, `amount` (chaîne), `details`.

- Les ventes, retours et mouvements ne sont **pas** recopiés dans le journal : une vente apparaît une seule fois (`kind: sale`, `details.receipt_number`). Les mouvements de stock dus aux ventes et retours n'apparaissent pas ; les ajustements manuels oui.
- Catalogue : `product_created` / `product_updated` / `product_deleted` / `product_restored` (idem `category_*`), écrits par le serveur. `details` : `product_id`, `name`, `changed` (champs modifiés), `selling_price` (`{old, new}` en modification). Le prix d'achat n'apparaît que par son nom dans `changed`.
- Afficher les noms des membres à partir de la liste locale des membres (désactivés compris) ; `attribution_status = offline_window` : même badge que l'écran « Opérations à vérifier ».

### Recette suggérée (phase 9)

1. Caissier puis gérant sur le même appareil (changement d'opérateur), une vente chacun, une passation ignorée : après synchro, « Activité » du caissier montre ses ventes et `operator_switched` ; la passation est au nom du sortant.
2. Le gérant change un prix : `product_updated` avec l'ancien et le nouveau prix, à son nom. Une vente ne crée aucun événement catalogue.
3. Caissier : « Activité » absente (403 `PERMISSION_DENIED`) ; boutique Starter : 403 `PLAN_REQUIRED`.
4. Renvoyer la file : tout revient `already_exists`.

## Phase 10 — Heure du téléphone en avance

Avant : une vente, un retour ou une opération de caisse dont l'heure dépassait celle du serveur de plus de 5 min était refusée en 422 `VALIDATION_ERROR`, et **tout le lot** de `/sync/sales` (ou `/sync/returns`) avec elle : la file de l'appareil restait bloquée.

Maintenant : l'opération est acceptée et enregistrée **à l'heure du serveur** (`created_at`, `opened_at`, `closed_at` de la réponse et de `/sync/changes`). Aucune action côté app, sauf :

- ne plus traiter ce 422 comme un cas de l'horloge (s'il reste dans le code, il ne se produit plus) ;
- l'heure renvoyée par le serveur peut différer de l'heure locale de l'opération : la reprendre de `/sync/changes` comme d'habitude, ne pas comparer les deux ;
- un renvoi du même contenu reste `already_exists` / 200 (l'heure remplacée n'est pas comparée).

Le classement hors ligne ne dépend toujours que de `device_seq` (§9.4), jamais de l'heure du téléphone. Une heure sans fuseau reste refusée en 422.
