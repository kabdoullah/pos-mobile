# ADR-0019 : Membres, appareils et opérateurs (Ma Caisse Business)

## Statut

Accepté — 4 décembre 2026. Remplace en partie ADR-0006 (PIN des employés), amende ADR-0002 et ADR-0011.

Conception complète : `docs/architecture/business-employee-security-design.md` (décisions métier DM-1 à DM-24 et techniques TD-1 à TD-11, validées le 2 décembre 2026). Cette ADR en retient les décisions structurantes ; elle est mise en œuvre phase par phase (§15 du document).

## Contexte

La formule Business permet à plusieurs personnes de travailler dans une même boutique, sur des appareils partagés, y compris hors ligne. Le modèle actuel suppose un seul utilisateur par boutique : `stores.owner_id` identifie à la fois le propriétaire et l'auteur de toute opération, le PIN est local et unique, le refresh JWT est irrévocable.

Un employé n'a pas toujours de téléphone ni d'email, alors que `users.phone_number` est obligatoire et unique et que l'email est exigé (ADR-0013).

## Décision

1. **Table d'appartenance `store_members`**, distincte de `users` : boutique, compte facultatif (`user_id` NULL pour un employé sans compte), nom affiché, rôle fixe (`owner`, `manager`, `cashier`), statut actif ou désactivé avec son motif (`manual` ou `plan_downgrade`). Un membre n'est jamais supprimé : il reste l'auteur de l'historique (trigger anti-DELETE, sauf `purge_store`).
2. **Un membre `owner` par boutique**, créé par migration depuis `stores.owner_id`, puis à chaque création de boutique. La boutique d'un compte se résout par son **appartenance active**, plus par `owner_id`. `owner_id` et `store_id_for_owner` sont conservés jusqu'à la contraction (fin de la phase 10), et ne servent plus qu'à la suppression de compte.
3. **Recherche de l'appartenance au login** par la fonction `active_membership_for_user` (`SECURITY DEFINER`, `EXECUTE` réservé à `pos_app`, motif d'ADR-0002). Elle ne renvoie que les identifiants et le rôle ; le reste se lit sous RLS.
4. **Unicités en base** : un propriétaire actif par boutique, un compte au plus une fois par boutique, un compte actif dans une seule boutique (V1, login sans choix de boutique), noms distincts parmi les membres actifs.
5. **`stores.roster_version`** : version de la liste des membres, incrémentée à chaque désactivation ou réactivation, pour que les appareils détectent une liste périmée.
6. **RLS = isolation entre boutiques**, plus une lecture admin plateforme. Les rôles sont contrôlés par le backend (matrice fixe dans le code), pas par la RLS.
7. Phases suivantes (même document) : appareils enrôlés avec secret de rafraîchissement rotatif (phase 3), PIN à 6 chiffres par membre vérifié par le serveur en ligne et localement hors ligne (phase 4), permissions par rôle (phase 5), attribution des opérations hors ligne par séquence d'appareil et points de contrôle serveur (phase 6).

### Appareils enregistrés (phase 3)

8. **`store_devices`** : un enregistrement par installation d'app et par boutique (id attribué par le serveur, `installation_id` fourni par l'app, unique parmi les actifs). Seul le propriétaire enregistre un appareil : au login (objet `device`), ou une fois avec l'ancien refresh JWT (`POST /devices/enroll`, transition).
9. **Secret de rafraîchissement opaque et rotatif** (TD-11) `<store_id>.<device_id>.<aléa>`, stocké haché (SHA-256, courant et précédent). Chaque `POST /auth/device/refresh` le remplace. L'ancien secret reste accepté 2 min (réponse perdue) ; présenté plus tard, il révoque l'appareil (`refresh_reuse`). Un secret inconnu est refusé sans révoquer. 60 jours sans renouvellement : révocation `inactive`.
10. **Jeton d'accès d'appareil de 15 min** (`dev`, `mid`, `ver=2`) ; en phase 3, `sub` reste le compte du propriétaire (les jetons d'opérateur arrivent en phase 4). La dépendance commune `get_current_user_id` refuse tout jeton dont l'appareil est révoqué (`401 DEVICE_REVOKED`) : une lecture par clé primaire par requête.
11. **Révocation** : par le propriétaire (authentification renforcée `X-Step-Up-Token`, mot de passe, 5 min, lié au compte et à l'appareil ; 5 échecs par 15 min), par l'app elle-même (`/devices/me/unenroll`, refusé si une caisse y est ouverte), par la réinitialisation du mot de passe (tous les appareils), par le remplacement de l'installation.
12. **`store_activity_log`** : journal immuable (trigger, sauf `purge_store`), alimenté dès cette phase par les événements d'appareils.
13. **Transition** : tout enregistrement d'appareil rend inutilisables les refresh JWT historiques déjà émis pour le compte (`users.legacy_refresh_cutoff_at`) : un refresh volé ne réenregistre pas un appareil révoqué. Le refresh JWT historique reste accepté jusqu'à `LEGACY_REFRESH_UNTIL` (non défini = sans fin). Une fois la nouvelle app adoptée, le fixer à une date : `/auth/refresh` et `/devices/enroll` répondent alors `401 LEGACY_REFRESH_EXPIRED`.

## Alternatives considérées

### Chaque employé est un `users`

Rejetée : téléphone et email obligatoires et uniques, table d'identité sans RLS ; changement destructif pour un employé qui n'a ni l'un ni l'autre.

### Supprimer `stores.owner_id` tout de suite

Rejetée : utilisé partout (admin, abonnements, suppression de compte). La bascule expand/contract évite une coupure et permet de redéployer l'image précédente.

### Variable `app.current_user_id` et politique RLS de recherche

Rejetée : un second mécanisme pour le même besoin, alors que le modèle `SECURITY DEFINER` est déjà en production et testé sous `pos_app`.

### Permissions en base ou RLS par rôle

Rejetée : aucun rôle personnalisable n'est demandé, et des politiques par rôle compliqueraient chaque table sans protéger d'une autre boutique.

## Conséquences

### Positives

- Un employé sans compte peut exister ; l'historique garde son auteur même après désactivation ou suppression du compte (`user_id` passe à NULL).
- La base garantit les règles d'unicité et qu'un membre ne peut être supprimé.
- Phase 2 sans changement visible : login, refresh et routes boutique se comportent comme avant.

### Négatives

- Deux sources de vérité pour le propriétaire (`owner_id` et le membre `owner`) jusqu'à la contraction.
- Une boutique créée directement en base (tests, scripts) doit aussi recevoir son membre `owner`, sinon le compte n'a plus de boutique.

### Neutres

- Le nom du membre propriétaire suit le nom affiché du compte (`PATCH /users/me`) ; « Propriétaire » si le compte n'en a pas.
- Les colonnes du PIN et de l'activation arrivent avec la phase 4.
- Les colonnes de séquence d'appareil et `device_checkpoints` arrivent avec la phase 6.
- Un appareil révoqué garde sa file de ventes locale : il faut le réenregistrer (login du propriétaire) pour la synchroniser.

## Critères qui justifieraient de revisiter cette décision

- Un compte doit pouvoir travailler dans plusieurs boutiques (lever `uq_store_members_user_single_store`, choix de boutique au login).
- Transfert de propriété ou rôles personnalisables demandés.

## Amendement — 5 décembre 2026 (phase 6b : classement des opérations hors ligne)

- **Classement (§9.4)** : une opération dont l'auteur est désactivé, ou dont l'appareil est révoqué, est classée par sa séquence `s` (`device_seq`), jamais par l'horloge du téléphone. `h0` = plus grande séquence annoncée par l'appareil avant l'événement (heure serveur de `disabled_at` / `revoked_at`) ; `h1` = séquence du premier point de contrôle où l'appareil le savait (`roster_version ≥ disabled_roster_version`, ou point `revocation_seen`). `s ≤ h0` → `verified` ; `h0 < s` et (`h1` inconnu ou `s ≤ h1`) → `offline_window`, accepté avec l'ancien rôle et listé au propriétaire ; `s > h1` → refusé (`MEMBER_DISABLED`, `AUTHOR_DEVICE_REVOKED`) et journalisé (`attribution_anomaly`). Les deux classements se cumulent : le pire l'emporte.
- **`revocation_seen`** : écrit une seule fois, quand un appareil révoqué présente un secret de rafraîchissement **valide** (courant ou précédent) ; un secret inconnu n'écrit rien (pas de `h1` forgé par un tiers). La file d'un appareil révoqué est récupérée après réenrôlement de la même installation, classée avec les points de l'ancien enregistrement.
- **Anomalies** : en synchro, écrites hors du savepoint de l'opération refusée ; sur une route directe, `resolve` précède toute écriture de l'opération, la transaction est validée avec la seule anomalie.
- **Auteur vu sur l'installation** (durcissement de la limite §9.6) : table `device_member_sessions` (installation, membre), remplie à chaque nouvelle session en ligne (`/auth/operator`, `/auth/activate`) et à la migration depuis le journal. Un auteur jamais connecté en ligne sur l'installation est refusé (`AUTHOR_NOT_SEEN_ON_DEVICE`) ; le propriétaire qui a enregistré l'appareil est toujours accepté. Un appareil compromis ne peut donc plus attribuer qu'aux membres déjà passés sur lui.
- **Opérations à vérifier** : `GET /operations/to-review`, permission `activity.view` (propriétaire, gérant), qui servira aussi au journal (phase 9).

## Amendement — 5 décembre 2026 (phase 7a : gestion des employés)

- **Routes** sous `/members` (et non `/stores/me/members` comme dans la conception) : le module members les possède, à côté de `/members/{id}/pin/reset` qui sert aussi à régénérer un code d'activation (pas de route `/activation` distincte). `GET /members` (`members.manage`) ; `POST /members` et `PATCH /members/{id}` exigent en plus le step-up. Le step-up n'est pas exigé sur la lecture : la liste est déjà envoyée à chaque appareil dans le delta.
- **Création** : formule Business (`Feature.employees`), PIN du propriétaire défini (RC-1, `OWNER_PIN_MIGRATION_REQUIRED`), aucun appareil actif sous `MEMBERS_MIN_APP_BUILD` (§9.7, `DEVICES_OUTDATED` ; 0 tant que l'app de la phase 8 n'est pas publiée ; l'app déclare son `app_build` à chaque refresh), pas d'homonyme actif. Le code d'activation n'est renvoyé qu'une fois.
- **Modification** : le propriétaire n'est pas modifiable. La désactivation reste possible sans la formule (passer un membre `plan_downgrade` en `manual` garde `disabled_at` et `disabled_roster_version`, références du classement §9.4) ; renommer, changer le rôle et réactiver l'exigent. Un seul incrément de `roster_version` par requête ; journal `member_created`, `member_renamed`, `member_role_changed`, `member_disabled`, `member_reactivated`. Pas de permission `members.assign_role` distincte : `members.manage` est déjà réservée au propriétaire.
- **Delta des membres** (§7.3) : `roster` dans la réponse du refresh d'appareil et sur la première page de `/sync/changes`, membres dont `roster_version` dépasse `X-Roster-Version`. Aucun haché ni code. L'activation incrémente aussi `roster_version` (2 janvier 2027) : sans cela, les appareils gardaient l'employé « à activer » et redemandaient un code déjà utilisé.

## Amendement — 7 décembre 2026 (phase 9 : journal d'activité)

- **Catalogue par trigger** (migration `c0c200c8fae6`) plutôt que dans les services : un seul point couvre les routes directes, la synchro et l'import. `AFTER INSERT OR UPDATE OF <colonnes suivies>` sur `products` et `categories` ; l'acteur est `actor_member_of` (membre de la requête). Aucun événement quand seul le stock change (chaque vente décrémente `current_stock`). `details` en liste blanche ; le prix d'achat n'y figure que par son nom.
- **Événements de l'appareil** (`POST /sync/activity`) : `operator_switched` (auteur entrant), `pin_locked` (auteur : membre bloqué), `cash_handover_skipped` (auteur sortant). Idempotence par UUID client avant le contrôle d'auteur, puis `AttributionService.resolve` avec `store.view` (tout membre) ; `details` validé par un schéma strict par type. Pas de contrôle de formule : une file ne reste jamais bloquée après un déclassement.
- **Consultation** (`GET /activity`, `activity.view` + `Feature.employee_activity`) : `UNION ALL` en SQL fixe des tables d'opérations et du journal, triée par heure serveur ; aucune recopie (§11.2). Pas d'index ajouté : les tables sont lues sous RLS par boutique ; à revoir si une boutique dépasse quelques centaines de milliers d'opérations.
