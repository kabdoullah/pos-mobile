"""Dépendances FastAPI réutilisables (auth, current user, etc.)."""

from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.exceptions import UnauthorizedError
from app.core.security import session_revoked


async def get_current_user_id(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> UUID:
    """Récupère l'user_id de l'utilisateur authentifié, si sa session est toujours valable.

    Le middleware StoreContextMiddleware a extrait l'user_id et l'`iat` du JWT.
    On refuse ici toute session antérieure au dernier changement de mot de passe
    (TD-4), pour toutes les routes protégées, y compris celles qui n'utilisent
    pas TenantDbSession (ex. POST /stores).

    `db` est la session de la requête : FastAPI met `get_db` en cache par
    requête, donc la route, `get_tenant_db` et cette dépendance partagent la
    même connexion (V-D1). `users` n'est pas soumise à la RLS.
    """
    user_id: UUID | None = getattr(request.state, "user_id", None)
    if user_id is None:
        raise UnauthorizedError("Authentication required")

    row = (
        await db.execute(
            text("SELECT password_changed_at FROM users WHERE id = :uid"), {"uid": user_id}
        )
    ).one_or_none()
    if row is None or session_revoked(getattr(request.state, "token_iat", None), row[0]):
        raise UnauthorizedError("Session expired")
    return user_id


async def get_current_store_id(
    request: Request,
    _user_id: Annotated[UUID, Depends(get_current_user_id)],
) -> UUID:
    """Récupère le store_id de l'utilisateur authentifié.

    Passe par get_current_user_id : une route qui ne demande que la boutique
    est soumise au même contrôle de session. Lève UnauthorizedError si pas de
    store associé au JWT (ex: utilisateur juste inscrit qui n'a pas encore
    configuré sa boutique).
    """
    store_id: UUID | None = getattr(request.state, "store_id", None)
    if store_id is None:
        raise UnauthorizedError("Store context required")
    return store_id


# Type aliases pour les routes
CurrentUserId = Annotated[UUID, Depends(get_current_user_id)]
CurrentStoreId = Annotated[UUID, Depends(get_current_store_id)]
