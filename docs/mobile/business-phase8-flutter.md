# Ma Caisse Business — phase 8 : architecture de l'app Flutter

Passation pour le développement mobile (`pos-mobile-app`). Ce document dit **où** et **comment** construire la phase 8 dans l'app. Le **contrat** de l'API (routes, champs, codes d'erreur) est dans `docs/mobile/business-handoff.md`, phase par phase. Ce document y renvoie au lieu de le recopier.

Références : document de conception `docs/architecture/business-employee-security-design.md` (§15 phase 8, §17.4, TD-5, TD-6, TD-9, TD-10) ; ADR-0019, 0020, 0021 ; `docs/error-mapping.md`.

## 1. Point de départ

**Le backend des phases 1 à 7b est livré sur le staging.** L'app (`main`, 1.7.x) n'en utilise encore **aucun** contrat : pas d'enregistrement d'appareil, de PIN par membre, d'enveloppe `author` ni de `device_seq`. Le PIN est encore local, à 4 chiffres, avec 5 essais puis 5 minutes d'attente (`core/storage/pin_storage.dart`).

La phase 8 côté app comprend donc :

1. le rattrapage des contrats des phases 3 à 7b (handoff, sections correspondantes) ;
2. les écrans propres à la phase 8 : choix du profil, activation, « Employés », « Appareils », interface selon les permissions, vue du caissier, « Opérations à vérifier », « Opérations refusées », passation de caisse et limite de 7 jours hors ligne.

Exigence permanente : **une boutique sans employé doit fonctionner comme aujourd'hui** à chaque étape livrée. Le propriétaire seul ne doit voir aucun écran de plus, sauf la migration de son PIN à 6 chiffres.

## 2. Architecture : les conventions de l'app priment

Les règles de l'app (`pos-mobile-app/CLAUDE.md`, `.claude/rules/mobile-conventions.md`) priment : architecture par fonctionnalité, Riverpod 3 avec `riverpod_generator`, freezed et drift. Le modèle générique MVVM (ViewModel `ChangeNotifier`, `get_it`) n'est **pas** introduit. Ses notions se transposent ainsi :

| Notion générique | Dans l'app |
|---|---|
| Service (API, stockage) | `data/datasources/` : client Retrofit, `flutter_secure_storage`, DAO drift |
| Repository | interface dans `domain/repositories/`, implémentation dans `data/repositories/` ; renvoie des entités du domaine (freezed) |
| Use case | `domain/usecases/` : **seulement** pour la logique répartie sur plusieurs repositories ou réutilisée (liste au §4) |
| ViewModel | `Notifier` / `AsyncNotifier` dans `presentation/providers/` ; `keepAlive` pour toute écriture (invariant de l'app) |
| View | `presentation/pages/`, `presentation/widgets/` : aucun appel réseau, aucune règle métier |
| Injection | `providers/<feature>_di_providers.dart` |

Règles de dépendance, inchangées :
- `domain` est en Dart pur et n'importe rien ;
- `data` n'importe que `domain` ;
- `presentation` passe par `domain` et `providers/` ;
- entre fonctionnalités, seuls `domain` et `providers/` peuvent être importés.

Aucune nouvelle dépendance de `core/` vers une fonctionnalité : l'inversion `sync_orchestrator → auth` existe déjà, il ne faut pas en ajouter.

**Règle de sécurité de l'interface** : masquer un bouton est un confort, pas une protection. Le serveur refuse quoi qu'il arrive (403). L'app ne compare **jamais** des rôles : elle lit les clés `member.permissions`.

## 3. Découpage en fonctionnalités

### 3.1 `features/devices/` (nouvelle) — phase 3

| Couche | Contenu |
|---|---|
| domain | `Device` (id, name, platform, appBuild, `isCurrent`, `revokedAt`, `revokeReason`, `lastSeenAt`), `DeviceRepository` (liste, révocation, retrait de cet appareil) |
| data | `DevicesRemoteDatasource` (`GET /devices`, `POST /devices/{id}/revoke`, `POST /devices/me/unenroll`, `POST /devices/enroll` pour la transition) ; `DeviceCredentialStorage` (secure storage : `device_id`, `device_refresh`), effacé à la révocation et au retrait |
| presentation | `DevicesPage` (propriétaire, permission `devices.revoke`), feuille de step-up (mot de passe → `X-Step-Up-Token`, gardé en mémoire et oublié au changement de membre) |

L'`installation_id` est le `cash_device_id` existant (`core/storage/device_id_storage.dart`), qui survit déjà à `wipeBusinessData`. Ne pas créer de second identifiant.

### 3.2 `features/members/` (nouvelle) — phases 4, 5, 7

| Couche | Contenu |
|---|---|
| domain | `Member` (id, displayName, role, `permissions: Set<String>`, isActive, `disabledReason` : `manual` / `plan_downgrade`, `credentialVersion`, pinSet) ; `OperatorSession` (member, `authLevel` : `server` / `device`, `startedAtMonotonic`, `expiresAt`) ; `MemberRepository` ; `PinPolicy` (règles R1 à R6, copie exacte du serveur, handoff phase 4 §7) ; `PinLockoutSchedule` (barème : 30 s, 1 min, 5 min, 15 min, 1 h, blocage au 10e échec) |
| data | `MembersRemoteDatasource` (`/members/me`, `/members`, `/members/{id}`, `/members/{id}/pin/reset`, `/members/me/pin`, `/members/me/pin/initialize`, `/auth/operator`, `/auth/activate`) ; `MemberPinVerifierStorage` (PBKDF2-HMAC-SHA256 sous `pin:<member_id>` avec sa `credential_version`, remplace `PinStorage`) ; table drift `Members` (cache des membres) |
| presentation | `ProfilePickerPage`, `MemberPinPage`, `ActivationPage` (code puis PIN deux fois), `EmployeesPage` et `EmployeeFormSheet` (propriétaire), `OwnerPinMigrationPage` (4 → 6 chiffres) |

### 3.3 `features/auth/` (modifiée)

`AuthStatus` (sealed) gagne deux états. `authRedirect()` reste une fonction pure, testée dans `test/router_auth_redirect_test.dart` :

```
AuthUnauthenticated
  → (login mot de passe + objet device) → AuthProfileSelection   // appareil enregistré, aucun opérateur
AuthProfileSelection
  → (PIN d'un membre, en ligne ou hors ligne) → AuthOperator(session)
AuthOperator
  → (verrouillage 5 min, fin des 12 h, OPERATOR_SESSION_EXPIRED, membre désactivé) → AuthProfileSelection
  → (DEVICE_REVOKED) → AuthUnauthenticated (file de synchronisation conservée)
```

- `AuthPinRequired` et `AuthPinSetupRequired` deviennent des cas de `AuthProfileSelection`.
- Une boutique avec **un seul membre actif** (le propriétaire) saute le sélecteur : la saisie du PIN du propriétaire s'affiche directement. Le comportement actuel est conservé.
- `AuthAuthenticated` devient `AuthOperator` : les écrans lisent `currentOperatorProvider` (membre et permissions) au lieu d'un utilisateur.
- `Auth.lock()` mène désormais au sélecteur. Le panier (`Cart`, `keepAlive`) survit au verrouillage, comme aujourd'hui.

### 3.4 `core/network/` (modifié)

- **`RefreshInterceptor` → `DeviceRefreshInterceptor`** : `POST /auth/device/refresh` avec `device_refresh`, `operator_token` (même expiré), `app_build` et les en-têtes de contact. Il garde le principe d'**un seul refresh à la fois** (le `Completer` actuel). Il enregistre **toujours** le nouveau `device_refresh` avant toute autre action, y compris si `operator` vaut `null`. Grâce de 2 minutes : rejouer un refresh dont la réponse s'est perdue est autorisé (O9).
- **`ContactHeadersInterceptor`** : `X-Device-Seq-Head` et `X-Roster-Version` sur les routes listées dans le handoff (phase 6a, §3). Il lit `X-Min-Next-Seq` dans la réponse et applique `next_seq = max(next_seq, min_next_seq)`.
- **`error_mapper.dart`** : nouvelles exceptions typées. Aucun de ces codes ne déclenche de refresh, et un PIN n'est jamais renvoyé automatiquement :

| Code | Exception | Réaction |
|---|---|---|
| `401 DEVICE_REVOKED` | `DeviceRevoked` | effacer le secret, les vérificateurs et la session ; **garder la file** ; écran de connexion |
| `401 OPERATOR_SESSION_EXPIRED` | `OperatorSessionExpired` | sélecteur de profil |
| `403 OPERATOR_SESSION_REQUIRED` | `OperatorSessionRequired(permission)` | proposer le PIN, sans déconnecter |
| `403 PERMISSION_DENIED` | `PermissionDenied(permission)` | recharger `/members/me`, puis message |
| `403 STEP_UP_REQUIRED` | `StepUpRequired` | feuille du mot de passe |
| `403 PIN_INVALID` / `429 PIN_LOCKED` / `403 PIN_BLOCKED` / `403 PIN_NOT_SET` | `PinFailure` (étendre `pin_failure.dart`) | handoff phase 4, §3 |
| `409 DEVICES_OUTDATED` | `DevicesOutdated(devices)` | liste des appareils à mettre à jour |
| `426 UPGRADE_REQUIRED` | `UpgradeRequired` | `UpdateRequiredGate` |

### 3.5 `core/sync/` et `database/` (modifiés) — phases 6 et 7

Migration drift `schemaVersion` 11 → 12, testée avec les données d'une 1.7.x :

| Table / colonnes | Rôle | Effacée par `wipeBusinessData` ? |
|---|---|---|
| `DeviceState` (`device_id`, `next_seq`, `roster_version`, `last_contact_wall`, `offline_monotonic_ms`) | compteur de séquence, version des membres appliquée, durée hors ligne (TD-9) | **non** |
| `Members` | cache des membres de la boutique | oui |
| `RejectedOperations` (type, id, `error_code`, payload résumé, date) | écran « Opérations refusées » | oui |
| `performed_by_member_id`, `device_seq`, `auth_level` sur `Sales`, `SaleReturns`, `CashSessions` (ouverture et clôture), `CashMovements` | enveloppe `author` figée à la création | (tables existantes) |

- **Allocation de `device_seq`** : dans **la même transaction drift** que l'écriture de l'opération et de son entrée dans `SyncQueue`. Elle passe par une fonction unique, `DeviceSequence.allocate(tx)`, et jamais par un appel séparé.
- **Ordre de poussée** : il passe de « par type » à **l'ordre de `device_seq`** pour la caisse et les opérations qui en dépendent (handoff 6a, §4). Les ventes restent avant leurs retours. Cela corrige aussi le défaut connu où les ouvertures partent avant les clôtures, à l'origine du refus définitif de `dabb74a` (§20.5, arbitrage A6).
- **File envoyée avec le jeton d'appareil**, jamais avec celui de l'opérateur.
- **Catalogue** (`/sync/products`, `/sync/categories`) : il exige une session d'opérateur qui a `catalog.edit` (phase 7b). Sinon, garder les éléments `dirty` et réessayer à la prochaine session adaptée, sans erreur visible.
- **Statut `rejected`** : retirer l'opération de la file et l'inscrire dans `RejectedOperations`, sans jamais la renvoyer. `failed` reste réessayable.
- **Delta des membres** (`roster` dans le refresh et dans `/sync/changes`) : appliqué par `ApplyRosterDelta` (§4), **avant** d'envoyer la nouvelle `X-Roster-Version`.

## 4. Use cases (logique répartie)

| Use case | Pourquoi un use case | Règles clés |
|---|---|---|
| `EnrollDevice` | auth, devices, stockage sécurisé | login avec l'objet `device`, enregistrement de `device_id` et `device_refresh` ; changement de compte → les vérificateurs des membres de l'ancien compte sont effacés |
| `OpenOperatorSession` | en ligne ou hors ligne, barème, TD-9 | en ligne : `POST /auth/operator`, puis vérificateur recalculé. Hors ligne : vérificateur présent **et** `credential_version` à jour **et** (propriétaire **ou** moins de 7 jours hors ligne), sinon « Connexion internet requise pour ce profil ». Le PIN n'est jamais gardé en mémoire |
| `ActivateMember` | code, PIN, vérificateur | `POST /auth/activate` ; 5 échecs → code effacé (demander un nouveau code au propriétaire) |
| `ApplyRosterDelta` | membres, vérificateurs, session, permissions | **atomique** : mettre les membres à jour, effacer les vérificateurs des membres désactivés ou dont la `credential_version` a changé, fermer leur session, mettre les permissions à jour, puis seulement enregistrer `roster_version` |
| `SwitchOperator` | auth, caisse, file | si la caisse est ouverte et que le caissier change : proposer « Clôturer et rouvrir », « Continuer sans passation » ou « Annuler » (TD-5, jamais imposé). Clôture puis ouverture mises en file dans l'ordre de `device_seq` ; fond d'ouverture libre. « Sans passation » → événement `cash_handover_skipped` (phase 9) |
| `OfflineDurationGuard` | horloge murale et monotone, stockage | durée = max(écart d'horloge murale, temps monotone cumulé, sauvegardé régulièrement) ; remise à zéro au premier contact réussi (TD-9) |

Les horloges sont injectées (`package:clock`, plus une interface `MonotonicClock`) pour que le barème, les 12 h, la limite de 7 jours et l'heure reculée soient testables avec `fake_async`.

## 5. Écrans et permissions

| Écran | Accès | Notes |
|---|---|---|
| Choix du profil | tous | membres actifs du cache ; « Connexion internet requise » pour un membre sans vérificateur local |
| PIN d'un membre | tous | compte à rebours du barème, blocage au 10e échec (propriétaire : mot de passe ; employé : « Demandez au propriétaire ») |
| Activation | employé | code du propriétaire, puis PIN deux fois ; erreurs `PIN_TOO_WEAK` (`details.reason`) |
| Employés | `members.manage` | création (le code d'activation s'affiche une seule fois), renommage, rôle, désactivation et réactivation, nouveau code ; step-up ; `OWNER_PIN_MIGRATION_REQUIRED`, `DEVICES_OUTDATED`, `MEMBER_NAME_TAKEN` ; motif `plan_downgrade` affiché « Suspendu : formule Business expirée » |
| Appareils | `devices.revoke` | révocation avec step-up ; « Retirer cet appareil » |
| Opérations à vérifier | `activity.view` | `GET /operations/to-review` |
| Opérations refusées | propriétaire | table `RejectedOperations` |
| Ventes du caissier | `sales.view_own` sans `sales.view_all` | « Mes ventes du jour » : **tous** les écrans de ventes (accueil, historique, détail, recherche, reçus) filtrent sur l'auteur et le jour (TD-6). Le serveur filtre aussi, mais `/sync/changes` envoie toutes les ventes, d'où le filtrage local |

Composants transverses :
- `permissionsProvider` (`Set<String>` de l'opérateur courant) ;
- widget `RequirePermission(permission:, child:, fallback:)` ;
- garde de route GoRouter pour les pages protégées.

`requireFeature()` (abonnement) et `RequirePermission` (rôle) se combinent : l'un ne remplace pas l'autre.

Le reçu Bluetooth et le texte WhatsApp affichent le nom du **membre auteur**, ou le nom du compte pour le propriétaire. Changer les deux ensemble (invariant de l'app).

## 6. Invariants de l'app à étendre

- **Changement de compte** : le cache `Members`, les vérificateurs `pin:*`, `RejectedOperations` et le step-up suivent le chemin d'effacement existant (`Auth._resetStoreCache`, `SyncOrchestrator`). `DeviceState.next_seq` n'est **jamais** remis à zéro. Un nouvel enregistrement d'appareil ouvre un nouvel espace de séquences, avec le `device_id` comme clé.
- **Révocation** : la file n'est jamais perdue. Après une nouvelle connexion, elle repart avec le nouvel enregistrement, et le serveur accepte les opérations de l'ancien enregistrement de la même installation (phase 6b).
- **Déconnexion** : bloquée tant que la caisse est ouverte ou que la file contient des opérations de caisse (règle actuelle, inchangée).
- **Écritures** : passer par des notifiers `keepAlive` (création d'employé, révocation, activation), sinon un renvoi après réussite crée un doublon.
- **Logs** : jamais de PIN, de mot de passe, de `device_refresh`, de jeton ni de code d'activation (package `logger`).

## 7. Découpage en PR (dépôt `pos-mobile-app`)

Chaque PR est livrable seule, avec une boutique sans employé intacte. Les branches suivent la convention `feat/business-p8-…`.

| PR | Contenu | Dépend de |
|---|---|---|
| 8.1 | Appareils : `EnrollDevice`, `DeviceRefreshInterceptor`, `DEVICE_REVOKED`, transition `POST /devices/enroll`, écran « Appareils », step-up | — |
| 8.2 | PIN par membre : `Members`, `MemberPinVerifierStorage`, barème, `OpenOperatorSession`, migration 4 → 6 du propriétaire (l'ancien PIN reste accepté hors ligne tant que `pin_set` vaut `false`, TD-10), sessions de 12 h, nouveaux états d'`AuthStatus` | 8.1 |
| 8.3 | Permissions : `permissionsProvider`, `RequirePermission`, gardes de route, `PERMISSION_DENIED`, `OPERATOR_SESSION_REQUIRED` | 8.2 |
| 8.4 | Attribution : migration drift v12, `DeviceSequence`, enveloppe `author`, en-têtes de contact, ordre par `device_seq`, `rejected` et « Opérations refusées », `ApplyRosterDelta` | 8.2 |
| 8.5 | Employés : écran « Employés », activation, sélecteur de profil complet, ventes du caissier (TD-6), reçus au nom de l'auteur | 8.3, 8.4 |
| 8.6 | Appareil partagé : `SwitchOperator` et passation (TD-5), « Opérations à vérifier », `OfflineDurationGuard` (TD-9), accessibilité | 8.5 |

Version : relever le `versionCode`. Côté serveur, `MEMBERS_MIN_APP_BUILD` (création d'employés refusée tant qu'un appareil a une version plus ancienne) puis `MIN_APP_BUILD` ne se règlent qu'**après** l'approbation des deux stores.

## 8. Tests attendus

Tests à plat sous `test/`, nommés `<feature>_<chose>_test.dart`, avec `mocktail`.

- **Unitaires** :
  - `PinPolicy` (mêmes cas que `test_pin_refuse` dans `tests/test_member_pin.py` du backend) ;
  - `PinLockoutSchedule` sur horloge monotone (redémarrage, heure reculée) ;
  - `ApplyRosterDelta` (atomicité, vérificateur effacé, session fermée) ;
  - `DeviceSequence` (allocation dans la transaction, `min_next_seq`, rien de perdu à l'effacement) ;
  - `OfflineDurationGuard` (TD-9 : 7 jours, heure reculée, redémarrage, remise à zéro) ;
  - `authRedirect` avec les nouveaux états.
- **Widgets** :
  - choix du profil ;
  - masquage par permission ;
  - « Connexion internet requise pour ce profil » ;
  - passation proposée, acceptée ou ignorée ;
  - libellés `plan_downgrade` et `manual`.
- **Intégration** :
  - changement d'opérateur avec une file non vide : chaque opération garde son auteur ;
  - révocation : la file est conservée ;
  - iOS après réinstallation : secrets purgés ;
  - caissier : aucune vente d'un autre membre ni d'un autre jour, dans aucun écran (TD-6).
- **Sécurité** : un appel direct à une route interdite renvoie 403 même si l'écran est masqué (le vérifier contre le staging).
- **Appareils réels** (phase 10) :
  - Android d'entrée de gamme : durée de PBKDF2 à 150 000 itérations, ajuster si plus de 1 s ;
  - iOS : comportement du Keychain après réinstallation.

## 9. Recette sur le staging

La variante `dev` pointe déjà sur https://macaisse-staging.duckdns.org. Pour donner la formule Business à un compte de test, demander au mainteneur du backend : il crée la période par SQL sur le staging, comme dans les recettes des phases 7a et 7b. Les scénarios « Recette suggérée » de chaque phase du handoff s'enchaînent sur un appareil partagé avec un propriétaire, un gérant et un caissier.

## 10. Points ouverts pour le développement mobile

- **Source monotone** : `elapsedRealtime` sur Android, `systemUptime` / `mach_continuous_time` sur iOS (plugin ou canal de plateforme). Fréquence de sauvegarde du temps cumulé (TD-9) : proposition, toutes les 5 minutes et à chaque mise en arrière-plan.
- **Tablette partagée** : faut-il afficher le sélecteur de profil en grille (photos ou initiales) plutôt qu'en liste ? C'est un choix d'interface, sans effet sur le contrat.
- **Phase 9 (à venir)** : `POST /sync/activity` pour `operator_switched`, `pin_locked` et `cash_handover_skipped`. En 8.6, mettre ces événements dans la file locale ; ils seront envoyés quand la route existera.
