"""Configuration pytest globale."""

import asyncio
import os
import subprocess
from collections.abc import AsyncGenerator, Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import Request
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.db import assert_store_active, get_db, get_tenant_db
from app.core.email import EmailService, get_email_service
from app.core.rate_limit import rate_limiter
from app.core.security import create_admin_token
from app.main import app
from app.modules.admin.dependencies import CurrentAdminId, get_admin_db
from app.modules.admin.models import PlatformAdmin
from app.modules.subscriptions.service import SubscriptionService
from tests.factories import FakeEmailSender

_TEST_DB_URL = settings.database_url.rsplit("/", 1)[0] + "/pos_test"
_ADMIN_DB_URL = settings.database_url.rsplit("/", 1)[0] + "/postgres"
_BACKEND_DIR = Path(__file__).parent.parent

# Tables dans l'ordre pour TRUNCATE (enfants avant parents)
_ALL_TABLES = (
    "subscriptions",
    "payment_requests",
    "product_images",
    "store_logos",
    "stock_movements",
    "sale_return_items",
    "sale_returns",
    "sale_items",
    "sales",
    "cash_movements",
    "cash_sessions",
    "products",
    "categories",
    "email_verification_tokens",
    "password_reset_tokens",
    "store_activity_log",
    "store_devices",
    "store_members",
    "stores",
    "users",
    "admin_audit_log",
    "platform_admins",
)


@pytest.fixture(scope="session", autouse=True)
async def _migrate_test_db() -> None:
    """Recrée pos_test de zéro et applique les migrations Alembic.

    Utilise DROP + CREATE DATABASE pour garantir un état propre incluant les
    politiques RLS, triggers et types définis dans les migrations (absents de
    create_all). Requis pour les tests d'isolation RLS.

    Se connecte à PostgreSQL en TCP (pas via `docker exec` dans un conteneur
    nommé) pour fonctionner aussi bien en local (docker compose) qu'en CI
    (service container GitHub Actions, sans nom de conteneur prévisible) —
    les deux exposent Postgres sur localhost:5432.
    """
    admin_engine = create_async_engine(_ADMIN_DB_URL, isolation_level="AUTOCOMMIT")
    try:
        async with admin_engine.connect() as conn:
            await conn.execute(text("DROP DATABASE IF EXISTS pos_test WITH (FORCE)"))
            await conn.execute(text("CREATE DATABASE pos_test WITH OWNER pos"))
            # pos est superutilisateur et ignore la RLS : les tests jouent sous
            # pos_app (rôle de l'API). Créé AVANT les migrations, qui lui
            # accordent des droits (ex. EXECUTE sur store_id_for_owner) : sur
            # un cluster neuf (CI), il n'existerait pas encore.
            await conn.execute(
                text(
                    "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'pos_app') "
                    "THEN CREATE ROLE pos_app NOLOGIN; END IF; END $$"
                )
            )
    finally:
        await admin_engine.dispose()

    env = {**os.environ, "DATABASE_URL": _TEST_DB_URL}
    await asyncio.to_thread(
        subprocess.run,
        ["uv", "run", "alembic", "upgrade", "head"],
        env=env,
        cwd=str(_BACKEND_DIR),
        check=True,
    )

    # Droits de pos_app sur la base de test (comme scripts/postgres-init sur le VPS).
    test_engine = create_async_engine(_TEST_DB_URL, isolation_level="AUTOCOMMIT")
    try:
        async with test_engine.connect() as conn:
            await conn.execute(text("GRANT CONNECT ON DATABASE pos_test TO pos_app"))
            await conn.execute(text("GRANT USAGE ON SCHEMA public TO pos_app"))
            await conn.execute(
                text(
                    "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO pos_app"
                )
            )
    finally:
        await test_engine.dispose()


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    """Force le backend asyncio pour les tests."""
    return "asyncio"


@pytest.fixture(autouse=True)
def _all_plan_features(request: pytest.FixtureRequest) -> Iterator[None]:
    """Lève les restrictions de formule (ADR-0017) pour les tests antérieurs aux abonnements.

    Les tests marqués `real_plans` exercent les vraies règles de formule.
    """
    if request.node.get_closest_marker("real_plans") is not None:
        yield
        return

    async def _allow(*_args: object, **_kwargs: object) -> None:
        return None

    async def _unlimited(*_args: object, **_kwargs: object) -> None:
        return None

    with (
        patch.object(SubscriptionService, "require", _allow),
        patch.object(SubscriptionService, "history_start", _unlimited),
    ):
        yield


@pytest.fixture(autouse=True)
def _reset_rate_limiter() -> None:
    """Compteurs de rate limiting vierges : aucun test n'hérite d'un autre."""
    rate_limiter.reset()


@pytest.fixture
async def db_engine(_migrate_test_db: None):
    """Engine sur pos_test. TRUNCATE toutes les tables entre les tests.

    TRUNCATE bypass les politiques RLS et les triggers d'immuabilité,
    ce qui est voulu pour le nettoyage inter-tests.
    """
    engine = create_async_engine(_TEST_DB_URL, echo=False)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE TABLE {', '.join(_ALL_TABLES)} CASCADE"))
    yield engine
    await engine.dispose()


@pytest.fixture
async def db_session(db_engine) -> AsyncGenerator[AsyncSession, None]:
    """Session de test avec rollback automatique."""
    session_maker = async_sessionmaker(db_engine, expire_on_commit=False)
    async with session_maker() as session:
        yield session
        await session.rollback()


@pytest.fixture
def email_sender() -> FakeEmailSender:
    return FakeEmailSender()


@pytest.fixture
def email_service(email_sender: FakeEmailSender) -> EmailService:
    return EmailService(email_sender)


@pytest.fixture
async def client(
    db_session: AsyncSession, email_service: EmailService
) -> AsyncGenerator[AsyncClient, None]:
    """Client HTTP async pour tester les endpoints FastAPI.

    Toutes les requêtes jouent sous pos_app (SET LOCAL ROLE), comme l'API en
    production : le user pos est superuser et bypass RLS, pos_app ne l'est pas.
    Le rôle reste actif jusqu'à la fin de la transaction du test.
    """

    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        await db_session.execute(text("SET LOCAL ROLE pos_app"))
        yield db_session

    async def override_get_tenant_db(request: Request) -> AsyncSession:
        store_id = getattr(request.state, "store_id", None)
        if store_id is not None:
            await db_session.execute(text("SET LOCAL ROLE pos_app"))
            await db_session.execute(text(f"SET LOCAL app.current_store_id = '{store_id}'"))
            await assert_store_active(db_session, store_id)
        return db_session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_tenant_db] = override_get_tenant_db
    # Aucun appel réel au provider email pendant les tests
    app.dependency_overrides[get_email_service] = lambda: email_service
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


@pytest.fixture
async def admin_client(
    client: AsyncClient, db_session: AsyncSession
) -> AsyncGenerator[tuple[AsyncClient, dict[str, str]], None]:
    """Client + header Bearer d'un admin plateforme valide.

    Override get_admin_db pour appliquer SET LOCAL ROLE pos_app + le flag admin :
    les politiques RLS admin sont ainsi réellement exercées. L'override dépend de
    CurrentAdminId : la garde d'authentification réelle s'exécute toujours.
    """

    async def override_get_admin_db(_admin: CurrentAdminId) -> AsyncSession:
        await db_session.execute(text("SET LOCAL ROLE pos_app"))
        await db_session.execute(text("SET LOCAL app.is_platform_admin = 'on'"))
        return db_session

    admin = PlatformAdmin(email="metrics-admin@test.ci", password_hash="x")
    db_session.add(admin)
    await db_session.commit()
    app.dependency_overrides[get_admin_db] = override_get_admin_db
    with patch.object(settings, "admin_jwt_secret_key", SecretStr("a" * 48)):
        yield client, {"Authorization": f"Bearer {create_admin_token(admin.id)}"}
