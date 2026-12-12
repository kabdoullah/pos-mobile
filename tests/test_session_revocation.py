"""Révocation des sessions après un changement de mot de passe (TD-4, phase 1 de Business).

Les jetons émis depuis la phase 1 portent `iat`. users.password_changed_at est
renseigné par la réinitialisation. Une session antérieure, ou un ancien jeton
sans `iat` après un changement, est refusée au refresh et sur TOUTES les routes
protégées, pas seulement celles qui passent par get_tenant_db.
"""

import re
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import jwt
import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.dependencies import get_current_user_id
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    session_revoked,
)
from app.main import app
from app.modules.auth.models import User
from app.modules.auth.repository import UserRepository
from tests.factories import create_numbered_store, create_user_with_store

_NEW_PASSWORD = "Nouveau-mdp-123"
_Admin = tuple[AsyncClient, dict[str, str]]


def _legacy_token(user_id: UUID, kind: str, store_id: UUID | None = None) -> str:
    """Jeton au format antérieur à la phase 1 : sans `iat`."""
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "exp": datetime.now(UTC) + timedelta(hours=1),
        "type": kind,
    }
    if store_id is not None:
        payload["store_id"] = str(store_id)
    return jwt.encode(
        payload, settings.jwt_secret_key.get_secret_value(), algorithm=settings.jwt_algorithm
    )


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _change_password(db: AsyncSession, user: User) -> None:
    """Chemin réel du changement : UserRepository.update_password (seul écrivain)."""
    await UserRepository(db).update_password(user, hash_password(_NEW_PASSWORD))


# --- Jetons et règle de révocation ------------------------------------------------


def test_les_jetons_emis_portent_iat() -> None:
    before = datetime.now(UTC).timestamp()
    access = decode_token(create_access_token(uuid4(), uuid4()))
    refresh = decode_token(create_refresh_token(uuid4()))
    after = datetime.now(UTC).timestamp()

    assert access is not None
    assert refresh is not None
    for payload in (access, refresh):
        assert isinstance(payload["iat"], float)
        assert before <= payload["iat"] <= after


def test_regle_de_revocation() -> None:
    changed = datetime(2026, 12, 3, 12, 0, 0, 500000, tzinfo=UTC)
    ts = changed.timestamp()

    assert session_revoked(None, None) is False  # ancien jeton, jamais changé
    assert session_revoked(ts - 10, None) is False
    assert session_revoked(None, changed) is True  # ancien jeton après changement
    assert session_revoked(ts - 0.1, changed) is True  # émis avant
    assert session_revoked(ts, changed) is True  # égalité : révoqué
    assert session_revoked(ts + 0.1, changed) is False  # émis après
    assert session_revoked("12", changed) is True  # iat illisible : révoqué
    assert session_revoked(True, changed) is True


# --- Transition : aucun changement de mot de passe, aucune déconnexion -----------


@pytest.mark.asyncio
async def test_ancien_jeton_accepte_sans_changement_de_mot_de_passe(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    user, store = await create_user_with_store(db_session, "transition@example.com")

    me = await client.get(
        "/api/v1/users/me", headers=_bearer(_legacy_token(user.id, "access", store.id))
    )
    refreshed = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": _legacy_token(user.id, "refresh")}
    )

    assert me.status_code == 200
    assert refreshed.status_code == 200


# --- Après un changement de mot de passe -----------------------------------------


@pytest.mark.asyncio
async def test_anciens_jetons_refuses_apres_changement(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    user, store = await create_user_with_store(db_session, "ancien@example.com")
    access = _bearer(_legacy_token(user.id, "access", store.id))
    await _change_password(db_session, user)

    assert (await client.get("/api/v1/users/me", headers=access)).status_code == 401
    assert (await client.get("/api/v1/stores/me", headers=access)).status_code == 401
    created = await client.post("/api/v1/stores", json={"name": "Autre"}, headers=access)
    assert created.status_code == 401
    refreshed = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": _legacy_token(user.id, "refresh")}
    )
    assert refreshed.status_code == 401


@pytest.mark.asyncio
async def test_jeton_avec_iat_anterieur_refuse_puis_nouveau_login_accepte(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    user, store = await create_user_with_store(db_session, "iat@example.com")
    old_access = _bearer(create_access_token(user.id, store.id))
    old_refresh = create_refresh_token(user.id)
    assert (await client.get("/api/v1/stores/me", headers=old_access)).status_code == 200

    await _change_password(db_session, user)
    assert user.password_changed_at is not None

    assert (await client.get("/api/v1/stores/me", headers=old_access)).status_code == 401
    refreshed = await client.post("/api/v1/auth/refresh", json={"refresh_token": old_refresh})
    assert refreshed.status_code == 401

    login = await client.post(
        "/api/v1/auth/login",
        json={"phone_number": user.phone_number, "password": _NEW_PASSWORD},
    )
    assert login.status_code == 200
    tokens = login.json()
    new_access = _bearer(tokens["access_token"])
    assert (await client.get("/api/v1/stores/me", headers=new_access)).status_code == 200
    again = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )
    assert again.status_code == 200


@pytest.mark.asyncio
async def test_reinitialisation_par_le_lien_revoque_les_sessions(
    admin_client: _Admin, db_session: AsyncSession
) -> None:
    """Chemin complet : lien du support → POST /auth/reset-password → ancien jeton refusé."""
    client, admin_headers = admin_client
    owner, store = await create_numbered_store(db_session, 1)
    await db_session.commit()
    legacy = _bearer(_legacy_token(owner.id, "access", store.id))
    current = _bearer(create_access_token(owner.id, store.id))
    assert (await client.get("/api/v1/stores/me", headers=legacy)).status_code == 200

    link = await client.post(
        f"/api/v1/admin/users/{owner.id}/password-reset-link",
        json={"reason": "Identité vérifiée par appel au numéro du compte"},
        headers=admin_headers,
    )
    token = link.json()["link"].split("#token=", 1)[1]
    reset = await client.post(
        "/api/v1/auth/reset-password", json={"token": token, "new_password": _NEW_PASSWORD}
    )
    assert reset.status_code == 204

    assert (await client.get("/api/v1/stores/me", headers=legacy)).status_code == 401
    assert (await client.get("/api/v1/stores/me", headers=current)).status_code == 401


# --- Couverture exhaustive des routes protégées ----------------------------------


def _requires_user(dependant: Dependant) -> bool:
    return dependant.call is get_current_user_id or any(
        _requires_user(sub) for sub in dependant.dependencies
    )


def _protected_routes() -> list[tuple[str, str]]:
    routes: list[tuple[str, str]] = []
    for route in app.routes:
        if isinstance(route, APIRoute) and _requires_user(route.dependant):
            path = re.sub(r"\{[^}]+\}", lambda _: str(uuid4()), route.path)
            routes.extend((method, path) for method in sorted(route.methods - {"HEAD"}))
    return routes


@pytest.mark.asyncio
async def test_toutes_les_routes_protegees_refusent_l_ancien_jeton(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Une nouvelle route protégée ne peut pas échapper au contrôle sans casser ce test.

    Le contrôle de session est une dépendance : FastAPI la résout avant de
    valider le corps, d'où 401 même avec un corps vide.
    """
    routes = _protected_routes()
    assert ("POST", "/api/v1/stores") in routes
    assert len(routes) > 30

    user, store = await create_user_with_store(db_session, "exhaustif@example.com")
    headers = _bearer(_legacy_token(user.id, "access", store.id))
    await _change_password(db_session, user)

    accepted = []
    for method, path in routes:
        response = await client.request(method, path, headers=headers, json={})
        if response.status_code != 401:
            accepted.append(f"{method} {path} -> {response.status_code}")
    assert accepted == []
