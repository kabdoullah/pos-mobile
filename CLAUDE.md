# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
make install         # uv sync
make dev             # uvicorn --reload sur :8000
make format          # ruff format + ruff check --fix
make lint            # ruff check (sans modifier)
make type-check      # mypy strict
make test            # pytest — nécessite Postgres accessible sur localhost:5432 (docker compose up -d postgres)
docker compose -f docker-compose.yml -f docker-compose.dev.yml up  # stack complète en dev (sans Caddy)
make test-cov        # pytest + rapport HTML dans htmlcov/
make migrate         # alembic upgrade head
make makemigration MSG="desc"  # génère une migration
make seed            # insère user/boutique/produits de test
make shell           # Python shell avec contexte de l'app
```

**Single test:** `uv run pytest tests/modules/auth/test_auth_service.py -k "test_login"`

**Test prerequisites:** `docker compose up -d postgres` — `conftest.py` recreates `pos_test` DB and creates `pos_app` role (non-superuser) so RLS policies are actually enforced. Compose refuses to start without `POSTGRES_PASSWORD`, `POS_APP_PASSWORD` and `API_DOMAIN` in `.env` (local values in `README.md`); local `DATABASE_URL` uses the superuser `pos` because tests derive `pos_test` from it.

**Before every commit:** `make format && make lint`

## Architecture

### Module structure

Each module in `app/modules/` follows strict layering:

```
modules/<feature>/
├── router.py        FastAPI routes only (HTTP layer)
├── service.py       Business logic
├── repository.py    SQLAlchemy data access
├── schemas.py       Pydantic models (request/response DTOs)
├── models.py        SQLAlchemy entities (DB models)
└── exceptions.py    Feature-specific exceptions (optional)
```

**Critical decoupling rule:** A module can import another module's `service.py` and `schemas.py`, but NEVER its `repository.py` or `models.py`.

### Multi-tenancy + RLS flow (non-obvious, spans 3 files)

Every authenticated request flows through:

1. `StoreContextMiddleware` (`core/middleware.py`) — decodes JWT, stores `user_id` and `store_id` in `request.state`
2. `get_tenant_db()` (`core/db.py`) — executes `SET LOCAL app.current_store_id = :sid` on PostgreSQL session
3. RLS PostgreSQL — automatically filters rows; all queries only see the store's data

**Consequence:** Use `TenantDbSession` (not `DbSession`) for all authenticated routes.

### Type aliases for routes

Defined in `core/db.py` and `core/dependencies.py` to reduce boilerplate:

```python
# core/db.py
DbSession = Annotated[AsyncSession, Depends(get_db)]          # public routes
TenantDbSession = Annotated[AsyncSession, Depends(get_tenant_db)]  # auth routes (injects RLS)

# core/dependencies.py
CurrentUserId = Annotated[UUID, Depends(get_current_user_id)]
CurrentStoreId = Annotated[UUID, Depends(get_current_store_id)]
```

Typical protected endpoint signature:

```python
async def my_endpoint(db: TenantDbSession, user_id: CurrentUserId) -> ...:
```

### Exception handling

Only raise exceptions from `core/exceptions.py`: `NotFoundError`, `ConflictError`, `UnauthorizedError`, `ForbiddenError`, `ValidationError`. Never raise `HTTPException` directly — the centralized handler formats JSON responses.

### Key files by responsibility

- `core/db.py` — SQLAlchemy setup, DB session factories, type aliases
- `core/middleware.py` — JWT decoding, store context injection, RLS setup
- `core/security.py` — password hashing (Argon2), JWT generation/verification
- `core/config.py` — environment variables and app config (via Pydantic)
- `core/exceptions.py` — all exception types + centralized error handler
- `modules/auth/` — registration, login, token refresh, PIN login, store setup
- `modules/stores/` — store profile, settings
- `modules/members/` — membres d'une boutique (`store_members` : propriétaire, puis employés) ; la boutique d'un compte se résout par son appartenance active (`active_membership_for_user`), voir ADR-0019
- `modules/catalog/` — products (with soft delete via `deleted_at`)
- `modules/sales/` — append-only sales, immutable after creation
- `modules/sync/` — sync queue, dirty-flag catalog syncs
- `modules/devices/` — appareils enregistrés (secret de rafraîchissement rotatif, révocation, authentification renforcée `X-Step-Up-Token`) ; `get_current_user_id` refuse un appareil révoqué (`DEVICE_REVOKED`), voir ADR-0019. Contrat côté app : `docs/mobile/business-handoff.md`
- `modules/members/` (phase 7) — gestion des employés par le propriétaire (`GET/POST /members`, `PATCH /members/{id}`, step-up, `Feature.employees`, RC-1, `DEVICES_OUTDATED` selon `MEMBERS_MIN_APP_BUILD`), chaque changement incrémente `stores.roster_version` ; delta `roster` au refresh d'appareil et dans `/sync/changes`. Phase 7b : `reconcile_plan` (déclassement `plan_downgrade` / retour en Business, marqueur `stores.members_plan_suspended_at`) appelée à la connexion, au refresh, aux sessions PIN, sur `/sync/*` (dépendance `reconcile_store_plan`), en gestion des membres, à la validation d'un paiement, et toutes les heures (`app/jobs/reconcile_plans.py`, `scripts/reconcile-plans.sh`, crontab de `deploy`) ; jeton d'appareil seul restreint à `DEVICE_ONLY_PERMISSIONS` dès qu'un employé est actif (403 `OPERATOR_SESSION_REQUIRED`)
- `modules/members/` (phase 4) — PIN des membres (`PinService`, `pin_policy.py`) : Argon2id d'un HMAC poivré (`PIN_PEPPER`, obligatoire en staging/prod, sauvegardé hors de B2), barème en base, sessions d'opérateur de 12 h au plus (`osid`/`osat`), voir ADR-0020
- `core/permissions.py` (phase 5) — rôles et permissions : chaque route métier déclare `dependencies=[permission(Permission.X)]` (403 `PERMISSION_DENIED`), rôle relu en base par `get_current_user_id` ; une nouvelle route sans permission fait échouer `tests/test_permissions.py` (sinon l'ajouter à `_EXEMPT` avec sa raison), voir ADR-0021
- `modules/attribution/` (phase 6) — auteur des opérations : enveloppe `author` (`core/attribution.py`) contrôlée après l'idempotence par `AttributionService.resolve` (permission de l'auteur EN PLUS de celle de la route : l'enveloppe, déclarée par l'app, n'élargit jamais les droits ; `legacy` ou 426 sans enveloppe), points de contrôle `device_checkpoints` et `X-Min-Next-Seq` via la dépendance `record_device_contact` ; `app.actor_member_id` (posé par `get_current_user_id`) alimente les triggers d'auteur du catalogue et du stock. Phase 6b : classement §9.4 (`classify` sur `device_seq`, h0/h1 lus dans `device_checkpoints`, jamais l'horloge du téléphone) des opérations d'un membre désactivé ou d'un appareil révoqué → `offline_window` ou refus + `attribution_anomaly` ; auteur accepté seulement s'il a ouvert une session en ligne sur l'installation (`device_member_sessions`) ; `GET /operations/to-review`
- `modules/activity/` — journal immuable `store_activity_log` (événements serveur des appareils et des membres ; catalogue par trigger `log_catalog_activity`, migration `c0c200c8fae6` ; événements de l'appareil par `POST /sync/activity`, auteur contrôlé comme une opération). Phase 9 : `GET /activity` (`activity.view` + `Feature.employee_activity`), `UNION ALL` des tables d'opérations et du journal, sans recopie
- `modules/cash_register/` — sessions de caisse par appareil (ouverture, mouvements d'espèces, clôture atomique avec solde recalculé par le serveur), voir ADR-0015
- `docker-compose.yml` — config de **prod** (VPS Contabo, ADR-0018) ; `docker-compose.dev.yml` en surcouche pour le dev. L'API se connecte en `pos_app` (non superutilisateur, sinon la RLS est ignorée) ; migrations via `MIGRATION_DATABASE_URL` (rôle `pos`, `scripts/entrypoint.sh`). Scripts d'exploitation : `scripts/check-db-roles.sh`, `scripts/backup-now.sh`, `scripts/backup-daily.sh` — voir `docs/runbook.md`
- `modules/admin/` — backoffice plateforme (JWT admin distinct, `AdminDbSession` + RLS additionnel, suspension de boutiques), voir ADR-0012

## Key conventions

**Python 3.12+** with type hints. `mypy --strict` enabled. Use Python 3.12+ syntax (`type | None` not `Optional`, `dict[str, X]` not `Dict`).

**Async everywhere:** All endpoints, services, repositories are `async def`.

**Database models:**
- UUID v4 as PK: `mapped_column(SQLUUID(as_uuid=True), primary_key=True, default=uuid4)`
- Every business table has `store_id`, `created_at`, `updated_at`
- Sales are **immutable** — no UPDATE after creation (enforce via trigger)
- Soft delete: `deleted_at TIMESTAMPTZ NULL` for products

**Migrations (Alembic):**
- One migration per feature, never a giant "init"
- **Always test `upgrade` AND `downgrade`** locally before commit
- RLS policies are NOT auto-detected by Alembic — add them manually in migrations
- Import every new module's models in `alembic/env.py`

**Monetary amounts (FCFA):**
- API/DTO: `String`
- Database: `String` (via Decimal → `.toString()`)
- Domain: `decimal.Decimal` (exact arithmetic)
- Conversion: `Decimal.parse(stringValue)` on API→domain, `.toString()` on domain→storage

**Testing:**
- Pytest + pytest-asyncio (auto mode enabled)
- Fixtures in `tests/conftest.py`
- RLS isolation tests required for all new tenant tables (user A cannot read user B's data)
- Coverage target: 70% on business modules

## Security

- No hardcoded secrets — everything via `.env` (not committed). `APP_FRONTEND_URL` required in staging/prod (for verification/reset email links) — omitted from `.env.example`.
- No `SELECT *` via string construction — always SQLAlchemy or parameterized queries
- Password: Argon2 via `app.core.security.hash_password` (`pwdlib.PasswordHash.recommended()`)
- No sensitive data in logs (password, JWT, PIN)
- JWT stored in `httpx.Client` cookies for Swagger auth; also returned in responses for mobile

## Production

- API: `https://macaisse-api.duckdns.org`, VPS Contabo (ADR-0018). Actual server state, accounts, paths and setup log: `docs/serveur-production.md`. Procedures: `docs/runbook.md`.
- **Branch flow:** work branches start from `develop` and merge into it by PR; a push to `develop` (CI green) deploys the staging automatically (https://macaisse-staging.duckdns.org, job `deploy-staging`, `scripts/deploy-staging.sh`). A PR `develop` → `main`, once validated on the staging, prepares the production deployment. Urgent production fixes start from `main` and are brought back to `develop`.
- **A push to `main` does not deploy.** Deployment is manual over SSH as user `deploy` (repo in `~/pos-mobile` on the server): `scripts/backup-now.sh` → `git pull origin main` → `docker compose build api && docker compose up -d api`. Migrations run at API container start.
- Back up before any production migration (`scripts/backup-now.sh`, `.claude/rules/migrations-safety.md`).
- The API must connect as `pos_app`. In staging/production it refuses to start with a role that bypasses RLS (`UnsafeDbRoleError`, `app/core/db.py`). `scripts/check-db-roles.sh` checks roles and tenant isolation on the server.
- The mobile app (`pos-mobile-app`) hardcodes the API URL and App Link host: a domain change needs a new app release on both stores. Deploy the backend before the app; set `MIN_APP_BUILD` in the server `.env` only after both stores have approved the new build.
- Never print secrets or ask the user to paste output that contains them (`.env`, `rclone config`, `docker compose config`). A secret that was displayed must be rotated (runbook: « Remplacer la clé B2 »).
- The server will host other projects: Caddy here holds ports 80/443 and Postgres `127.0.0.1:5432`. Adding a project means a shared reverse proxy first (ADR-0018).
- When the server configuration changes, update `docs/serveur-production.md` (state + journal) and the runbook.

## Global rules

- Never `git push --force` on main.
- Always plan mode before non-trivial tasks (Shift+Tab × 2).
- Before any architectural change, read ADRs in `docs/adr/` (0001–0006 in order). If your decision differs, propose a new ADR that supersedes the old one.

## See also

- Architecture details: `docs/architecture.md`
- Production server: `docs/serveur-production.md` · operations: `docs/runbook.md`
- Data model: `docs/data-model.md`
- ADRs: `docs/adr/`
- Conventions (path-scoped): `.claude/rules/backend-conventions.md`
- Migration safety: `.claude/rules/migrations-safety.md`
