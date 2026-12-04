# Ma Caisse Business — passation backend → app mobile

Ce document décrit, phase par phase, ce que le backend de la formule Business change pour l'app (`pos-mobile-app`). Il est mis à jour à chaque phase livrée.

Références : ADR-0019 (`docs/adr/0019-membres-appareils-operateurs.md`), codes d'erreur (`docs/error-mapping.md`), Swagger (`/docs`).

**Ordre de déploiement :** le backend d'une phase est en production avant la version de l'app qui s'en sert. Toutes les phases restent compatibles avec l'app actuelle (1.4.x) : rien n'est obligatoire tant que `LEGACY_REFRESH_UNTIL` n'est pas fixé (voir la phase 3).

| Phase | Backend | À faire dans l'app |
|---|---|---|
| 1 — Révocation à la réinitialisation du mot de passe | livré | Gérer le 401 après une réinitialisation |
| 2 — Membres de la boutique | livré | Rien |
| 3 — Appareils enregistrés | livré | Enregistrement, secret rotatif, `DEVICE_REVOKED`, écran « Appareils », step-up |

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
- `403 OWNER_REQUIRED` hors propriétaire.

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
