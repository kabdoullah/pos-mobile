"""Configuration SQLAlchemy async + injection du store_id pour le RLS."""

from collections.abc import AsyncGenerator
from typing import Annotated
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse
from uuid import UUID

from fastapi import Depends, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.core.config import settings
from app.core.exceptions import StoreSuspendedError


def _asyncpg_url_and_ssl(url: str) -> tuple[str, dict[str, str | bool]]:
    """Retire sslmode/channel_binding (params psycopg2) et convertit en connect_args asyncpg."""
    parsed = urlparse(url)
    params = parse_qs(parsed.query, keep_blank_values=True)
    ssl_mode = (params.pop("sslmode", [None])[0] or "").lower()
    params.pop("channel_binding", None)  # asyncpg 0.30+ ne supporte plus ce paramètre
    new_query = urlencode({k: v[0] for k, v in params.items()})
    clean_url = urlunparse(parsed._replace(query=new_query))
    connect_args: dict[str, str | bool] = {}
    if ssl_mode in ("require", "verify-ca", "verify-full"):
        connect_args["ssl"] = "require"
    else:
        connect_args["ssl"] = False
    return clean_url, connect_args


_db_url, _connect_args = _asyncpg_url_and_ssl(settings.database_url)

engine = create_async_engine(
    _db_url,
    connect_args=_connect_args,
    pool_size=settings.database_pool_size,
    max_overflow=settings.database_max_overflow,
    pool_pre_ping=True,
    echo=settings.environment == "local",
)

AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


class Base(DeclarativeBase):
    """Classe de base pour tous les modèles SQLAlchemy."""


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Dépendance FastAPI : fournit une session async, gère commit/rollback."""
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


class UnsafeDbRoleError(RuntimeError):
    """Le rôle de connexion de l'API contourne la RLS : démarrage refusé."""


async def assert_rls_enforced_role(db: AsyncSession) -> None:
    """Vérifie que le rôle courant est soumis à la RLS (ADR-0002, ADR-0018).

    Un superutilisateur, un rôle BYPASSRLS ou le propriétaire d'une table
    verrait les données de toutes les boutiques sans aucune erreur. L'API doit
    se connecter en `pos_app` ; les migrations utilisent MIGRATION_DATABASE_URL.
    """
    row = (
        await db.execute(
            text(
                "SELECT current_user, r.rolsuper OR r.rolbypassrls, "
                "EXISTS (SELECT FROM pg_tables WHERE schemaname = 'public' "
                "AND tableowner = current_user) "
                "FROM pg_roles r WHERE r.rolname = current_user"
            )
        )
    ).one()
    role, bypasses_rls, owns_tables = row
    if bypasses_rls:
        raise UnsafeDbRoleError(
            f"Le rôle {role} est superutilisateur ou BYPASSRLS : la RLS serait ignorée. "
            "DATABASE_URL doit utiliser pos_app (voir docs/runbook.md)."
        )
    if owns_tables:
        raise UnsafeDbRoleError(
            f"Le rôle {role} est propriétaire de tables : DATABASE_URL doit utiliser "
            "pos_app (voir docs/runbook.md)."
        )


async def check_db_role_on_startup() -> None:
    """En staging/production, refuse de démarrer avec un rôle qui contourne la RLS."""
    if settings.environment not in ("staging", "production"):
        return
    async with AsyncSessionLocal() as session:
        await assert_rls_enforced_role(session)


async def assert_store_active(db: AsyncSession, store_id: UUID) -> None:
    """Lève StoreSuspendedError si la boutique est suspendue.

    À appeler après `SET LOCAL app.current_store_id` (la RLS laisse la boutique
    lire sa propre ligne).
    """
    result = await db.execute(
        text("SELECT suspended_at FROM stores WHERE id = :sid"), {"sid": store_id}
    )
    if result.scalar_one_or_none() is not None:
        raise StoreSuspendedError


async def set_store_context(db: AsyncSession, store_id: UUID) -> None:
    """Pose app.current_store_id pour la transaction en cours (RLS).

    SET LOCAL n'accepte pas de paramètre bindé ; un UUID typé est sûr à inliner.
    """
    await db.execute(text(f"SET LOCAL app.current_store_id = '{UUID(str(store_id))}'"))


async def get_tenant_db(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> AsyncSession:
    """Dépendance pour les routes authentifiées : injecte le store_id RLS.

    Le middleware StoreContextMiddleware a stocké le store_id dans request.state
    après validation du JWT. On l'injecte ici dans la session PostgreSQL pour
    activer le filtrage Row-Level Security.
    """
    store_id: UUID | None = getattr(request.state, "store_id", None)
    if store_id is not None:
        await set_store_context(db, store_id)
        await assert_store_active(db, store_id)
    return db


# Type aliases pour réduire le boilerplate dans les routes
DbSession = Annotated[AsyncSession, Depends(get_db)]
TenantDbSession = Annotated[AsyncSession, Depends(get_tenant_db)]
