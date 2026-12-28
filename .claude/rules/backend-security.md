---
paths:
  - "app/core/{security,config,permissions,dependencies,middleware,attribution,rate_limit}.py"
  - "app/modules/**/router.py"
  - "app/modules/{auth,users,devices,members,admin,subscriptions,attribution}/**/*.py"
  - "app/jobs/reconcile_plans.py"
  - "tests/modules/{auth,users,devices,members,admin,subscriptions,attribution}/**/*.py"
  - "tests/**/test_*{permission,auth,device,member,plan,session,subscription,rate_limit}*.py"
  - "tests/test_{admin_*,account_deletion,business_scenarios,config_admin}.py"
  - "tests/**/test_{pin_*,*_pin,*_pin_*}.py"
---

# Identité et autorisations · ADR 0019 à 0021

- Déclarer `dependencies=[permission(Permission.X)]` sur chaque route métier. Justifier
  les rares exemptions dans `_EXEMPT` de `tests/test_permissions.py`. Conserver le 403
  `PERMISSION_DENIED` et le contrôle séparé des fonctionnalités de la formule.
- `get_current_user_id` relit le rôle, vérifie l’appareil et l’opérateur, puis pose
  `app.actor_member_id` pour les triggers. Résoudre la boutique par appartenance active.
  Ne pas se fier au rôle déclaré par un client.
- Préserver la rotation du secret d’appareil, la révocation (`DEVICE_REVOKED`) et les preuves
  `X-Step-Up-Token`. Dès qu’un employé est actif, le jeton d’appareil seul est limité à
  `DEVICE_ONLY_PERMISSIONS`. Préserver `OPERATOR_SESSION_REQUIRED`.
- Utiliser `app.core.security.hash_password` pour les mots de passe. Pour les PIN à six
  chiffres, réutiliser `PinService` et `pin_policy.py`. Conserver le HMAC avec `PIN_PEPPER`,
  Argon2id, le barème en base, `credential_version` et le plafond de 12 h (`osid`, `osat`).
  Vérifier que le renouvellement ne prolonge pas ce plafond.
- Gestion des employés par le propriétaire selon `MEMBERS_MANAGE`, `Feature.employees`,
  le contrôle renforcé et `MEMBERS_MIN_APP_BUILD`. Préserver `DEVICES_OUTDATED`, la mise
  à jour de `roster_version` et l’invalidation des sessions après désactivation.
- Maintenir `reconcile_plan` au changement de formule et sur les parcours de connexion,
  renouvellement, PIN, sync, gestion des membres, validation de paiement et traitement
  horaire. Distinguer `plan_downgrade` d’une désactivation manuelle lors du retour en Business.
- Tester les rôles autorisés et refusés. Utiliser `@pytest.mark.real_plans` pour les
  tests de formule, car la fixture par défaut neutralise les restrictions.
- Lors d’un refus, préserver la persistance des compteurs d’échecs et des révocations.
  Un retour en arrière de la transaction ne doit pas effacer une mesure de sécurité.
