# ADR-0021 : Rôles et permissions des membres (Ma Caisse Business)

## Statut

Accepté — 5 décembre 2026. Complète ADR-0019 et ADR-0020 (phase 5). Amende ADR-0011 (`DELETE /users/me` réservé à `store.delete`).

Conception : `docs/architecture/business-employee-security-design.md`, §8 (DM-7, DM-16, DM-17).

## Contexte

Avant la phase 5, une route ne vérifiait que la boutique du jeton. Le jeton d'opérateur d'un employé (ADR-0020) porte le compte du propriétaire (`sub`) : sans contrôle de rôle, un caissier aurait eu les droits du propriétaire.

## Décision

1. **Matrice figée dans le code** : `app/core/permissions.py` (`Role`, `Permission`, `ROLE_PERMISSIONS`), sans import de module. Le propriétaire a toutes les permissions ; le gérant, la vente, le catalogue, les retours, la caisse, le stock et les historiques ; le caissier, `catalog.view`, `sales.create`, `cash.open`, `cash.close`, `store.view`. Pas de permission individuelle en v1 : changer les droits d'un membre, c'est changer son rôle.
2. **Chaque route métier déclare sa permission** : `dependencies=[permission(Permission.X)]`. Refus : **403 `PERMISSION_DENIED`**, `details.permission`. Il remplace `OWNER_REQUIRED`.
3. **Rôle relu en base à chaque requête**, jamais lu dans le jeton : pour un jeton d'appareil ou d'opérateur, dans la requête qui vérifie déjà l'appareil et la session (`_assert_device_and_operator`) ; pour un ancien jeton (sans appareil), dans l'appartenance active du compte. Membre désactivé ou sans appartenance : aucune permission.
4. **Routes exemptées, en liste explicite** dans `tests/test_permissions.py` : authentification, `POST /devices/enroll` (authentifiée par l'ancien refresh), `POST /stores` (pas encore de membre), `/members/me*` (le membre sur lui-même), routes publiques, admin (JWT distinct, ADR-0012). Un test échoue si une route n'a ni permission ni exemption.
5. **Permissions ajoutées au §8.1** : `catalog.view` et `store.view` (lectures nécessaires à la vente et aux reçus), `account.manage` (profil, téléphone et e-mail du compte : le jeton d'un employé porte le compte du propriétaire).
6. **Lectures « ses propres données »** (ventes du jour du caissier, sa session de caisse, DM-17) : réservées au propriétaire et au gérant en phase 5. Le serveur ne sait pas encore qui a fait une vente ; la phase 6 (auteur des opérations) les ouvrira au caissier avec ce filtre.
7. **L'app reçoit la liste des clés** accordées (`member.permissions` dans `GET /members/me` et les réponses de session d'opérateur), jamais la matrice : un changement de matrice ne demande pas de nouvelle version de l'app. Un `403 PERMISSION_DENIED` fait recharger le profil.
8. Les limites de formule (ADR-0017) restent appliquées en plus, inchangées : une action doit être permise par le rôle **et** par la formule.

## Alternatives considérées

### Rôle dans le jeton

Rejetée : une rétrogradation ne prendrait effet qu'à l'expiration du jeton. La relecture ne coûte pas de requête de plus (même requête que le contrôle de l'appareil).

### Permissions individuelles par membre

Rejetée en v1 (§8.1) : une table de dérogations pourra s'ajouter sans toucher aux routes.

## Conséquences

### Positives

- Une route oubliée est impossible (test de couverture) ; la matrice est testée route par route avec de vrais jetons de gérant et de caissier.
- Une rétrogradation ou une désactivation s'applique dès la requête suivante.

### Négatives

- Un ancien jeton (sans appareil) coûte une requête de plus (rôle de l'appartenance). Ces jetons disparaissent avec `LEGACY_REFRESH_UNTIL`.
- **Risque connu, à traiter en phase 7** : un jeton d'appareil sans session PIN a les droits du propriétaire (il est émis à la connexion par mot de passe). Sur un appareil partagé compromis (rooté), un employé qui l'extrait agirait comme le propriétaire, sauf pour les actions sous authentification renforcée. Parade prévue : dès qu'une boutique a un employé actif, un jeton d'appareil seul ne sert plus qu'à la synchronisation et à l'ouverture d'une session.

### Neutres

- `/sync/*` vérifie la permission du jeton en phase 5 ; la phase 6 la vérifiera opération par opération, selon l'auteur de chaque opération (§9.4).

## Critères qui justifieraient de revisiter cette décision

- Besoin de droits différents entre deux employés de même rôle.
- Un rôle supplémentaire (ex. comptable en lecture seule).

## Amendement — 5 décembre 2026 (phase 6a)

- Nouvelle permission `sales.view_own`, accordée à tous les rôles : sans `sales.view_all` (caissier), `GET /sales`, `/sales/today/summary`, `/sales/{id}` et `/sales/{id}/receipt` ne portent que sur ses ventes du jour (fuseau Africa/Abidjan) ; une autre vente répond 404.
- Pour les opérations portant une enveloppe `author`, la permission est vérifiée sur l'expéditeur (route) **et** sur l'auteur. L'enveloppe est déclarée par l'app : elle ne doit jamais élargir les droits de l'opérateur connecté (revue de sécurité de la phase 6a).

## Amendement — 5 décembre 2026 (phase 7b : jeton d'appareil seul)

- Dans une boutique qui a au moins un employé actif, un jeton d'appareil **sans** session d'opérateur et **non** émis juste après la saisie du mot de passe (claim `alv=password`, posé par `POST /auth/login` avec `device`) ne porte plus les droits du propriétaire qui a enregistré l'appareil.
- Il garde `DEVICE_ONLY_PERMISSIONS` (`core/permissions.py`) : `sales.create`, `returns.create`, `cash.open`, `cash.close`, `cash.movement` (chaque opération porte un auteur dont la permission est contrôlée, phase 6), `catalog.view` et `store.view` (réception des changements). Toute autre permission : 403 `OPERATOR_SESSION_REQUIRED` (`details.permission`) ; l'app ouvre une session PIN, ou le propriétaire se reconnecte par mot de passe.
- Boutique sans employé actif : comportement inchangé.
