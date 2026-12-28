---
paths:
  - "app/core/{db,middleware,dependencies}.py"
  - "app/modules/**/{models,repository,router,dependencies}.py"
  - "alembic/**/*.py"
  - "tests/conftest.py"
  - "tests/**/*{rls,tenant,isolation}*.py"
  - "tests/test_{db_role_guard,store_suspension}.py"
  - "scripts/postgres-init/**"
  - "scripts/check-db-roles.sh"
---

# Isolation des boutiques · ADR 0002 et 0012

- `StoreContextMiddleware` décode le JWT. `get_tenant_db` lit la boutique de `request.state`,
  appelle `set_store_context` puis `assert_store_active`. Ne jamais choisir la boutique
  depuis une valeur libre du corps de requête.
- Utiliser `DbSession` pour les routes publiques, `TenantDbSession` pour la boutique et
  `AdminDbSession` avec l’authentification admin distincte pour le backoffice.
  Vérifier séparément l’identité et les permissions, même si le contexte RLS est posé.
- Le contexte PostgreSQL est local à la transaction. En temps normal, `get_db()` gère le commit.
  Après une nouvelle transaction, rétablir le contexte avant tout accès protégé.
- Pour une table directement rattachée à une boutique, prévoir `store_id UUID NOT NULL`,
  son index et une politique RLS avec lecture et écriture dans la même migration.
  Pour une table enfant, vérifier aussi l’appartenance du parent.
- Exercer deux boutiques avec la fixture `client` sous `pos_app`. Vérifier qu’une ligne
  de B reste invisible et non modifiable depuis A, y compris par UUID connu. Vérifier
  qu’une écriture pour B est refusée et qu’une opération légitime pour A passe.
  Une requête de préparation sous le rôle propriétaire ne valide pas l’isolation.
