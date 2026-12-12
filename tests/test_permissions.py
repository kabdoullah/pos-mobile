"""Rôles et permissions (phase 5 de Business, ADR-0021).

- Couverture : chaque route métier déclare une permission, ou figure dans la
  liste explicite des routes exemptées. Une route oubliée fait échouer ce test.
- Matrice : pour chaque route protégée, un gérant et un caissier (jetons
  d'opérateur réels) sont refusés en 403 PERMISSION_DENIED exactement quand
  leur rôle n'a pas la permission.
- Le rôle est relu en base à chaque requête.
"""

import re
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import RequirePermission
from app.core.permissions import ROLE_PERMISSIONS, Permission, Role, permissions_for
from app.main import app
from tests.test_devices import _bearer, _code
from tests.test_member_pin import _activate, _owner_device, _reset

# Routes sans permission, et pourquoi.
_EXEMPT = {
    # Authentification : avant toute session, ou session elle-même.
    ("POST", "/api/v1/auth/register"),
    ("POST", "/api/v1/auth/login"),
    ("POST", "/api/v1/auth/refresh"),
    ("POST", "/api/v1/auth/device/refresh"),
    ("POST", "/api/v1/auth/operator"),
    ("POST", "/api/v1/auth/activate"),
    ("POST", "/api/v1/auth/step-up"),
    ("POST", "/api/v1/auth/forgot-password"),
    ("POST", "/api/v1/auth/reset-password"),
    ("POST", "/api/v1/auth/verify-email"),
    ("POST", "/api/v1/auth/resend-verification"),
    # Transition : authentifiée par l'ancien refresh du propriétaire (corps).
    ("POST", "/api/v1/devices/enroll"),
    # Création de la boutique : pas encore de membre.
    ("POST", "/api/v1/stores"),
    # Le membre sur lui-même : profil et son propre PIN.
    ("GET", "/api/v1/members/me"),
    ("POST", "/api/v1/members/me/pin/initialize"),
    ("PUT", "/api/v1/members/me/pin"),
    # Public.
    ("GET", "/health"),
    ("GET", "/"),
    ("GET", "/api/v1/support"),
    ("GET", "/.well-known/assetlinks.json"),
    ("GET", "/auth/reset-password"),
    ("GET", "/auth/verify-email"),
}
_ADMIN_PREFIX = "/api/v1/admin"


def _permission(dependant: Dependant) -> Permission | None:
    for dep in dependant.dependencies:
        if isinstance(dep.call, RequirePermission):
            return dep.call.permission
        found = _permission(dep)
        if found is not None:
            return found
    return None


def _routes() -> list[tuple[str, str, Permission | None]]:
    return [
        (method, route.path, _permission(route.dependant))
        for route in app.routes
        if isinstance(route, APIRoute) and not route.path.startswith(_ADMIN_PREFIX)
        for method in route.methods
    ]


def test_toute_route_metier_declare_une_permission() -> None:
    missing = [f"{m} {p}" for m, p, perm in _routes() if perm is None and (m, p) not in _EXEMPT]
    assert missing == []


def test_la_liste_des_exemptions_ne_contient_que_des_routes_existantes() -> None:
    existing = {(m, p) for m, p, _ in _routes()}
    assert existing >= _EXEMPT
    assert all(perm is None for m, p, perm in _routes() if (m, p) in _EXEMPT)


def test_matrice() -> None:
    assert ROLE_PERMISSIONS[Role.OWNER] == frozenset(Permission)
    assert {p.value for p in ROLE_PERMISSIONS[Role.CASHIER]} == {
        "catalog.view",
        "sales.create",
        "sales.view_own",
        "cash.open",
        "cash.close",
        "store.view",
    }
    manager = ROLE_PERMISSIONS[Role.MANAGER]
    assert ROLE_PERMISSIONS[Role.CASHIER] < manager
    # DM-7 et §8.1 : réservé au propriétaire.
    for owner_only in (
        Permission.MEMBERS_MANAGE,
        Permission.DEVICES_ENROLL,
        Permission.DEVICES_REVOKE,
        Permission.STORE_SETTINGS,
        Permission.SUBSCRIPTION_MANAGE,
        Permission.ACCOUNT_MANAGE,
        Permission.STORE_DELETE,
    ):
        assert owner_only not in manager
    assert permissions_for(None) == frozenset()
    assert permissions_for("inconnu") == frozenset()


# --- Matrice rôle par route, avec de vrais jetons d'opérateur ------------------------


async def _member(db: AsyncSession, store_id: UUID, role: str) -> UUID:
    await db.execute(text("RESET ROLE"))
    member_id: UUID = (
        await db.execute(
            text(
                "INSERT INTO store_members (store_id, display_name, role, roster_version) "
                "VALUES (:s, :n, :r, 1) RETURNING id"
            ),
            {"s": store_id, "n": role.title(), "r": role},
        )
    ).scalar_one()
    return member_id


async def _operator_token(
    client: AsyncClient, db: AsyncSession, ctx: dict[str, Any], role: str
) -> tuple[UUID, str]:
    member = await _member(db, ctx["store_id"], role)
    code = (await _reset(client, ctx, member)).json()["activation_code"]
    activated = await _activate(client, ctx, member, code)
    assert activated.status_code == 200, activated.text
    return member, activated.json()["access_token"]


def _concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", str(uuid4()), path)


@pytest.mark.asyncio
@pytest.mark.parametrize("role", [Role.MANAGER, Role.CASHIER])
async def test_chaque_route_refuse_exactement_les_roles_sans_permission(
    client: AsyncClient, db_session: AsyncSession, role: Role
) -> None:
    ctx = await _owner_device(client, db_session)
    _, token = await _operator_token(client, db_session, ctx, role.value)
    allowed = ROLE_PERMISSIONS[role]

    wrong = []
    for method, path, perm in _routes():
        if perm is None:
            continue
        r = await client.request(method, _concrete(path), headers=_bearer(token), json={})
        denied = r.status_code == 403 and _code(r) == "PERMISSION_DENIED"
        if denied == (perm in allowed):
            wrong.append(f"{method} {path} ({perm}) -> {r.status_code} {_code(r)}")
    assert wrong == []


@pytest.mark.asyncio
async def test_le_role_relu_en_base_prime_sur_le_jeton(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    member, token = await _operator_token(client, db_session, ctx, "manager")
    assert (await client.get("/api/v1/cash-sessions", headers=_bearer(token))).status_code == 200

    await db_session.execute(text("RESET ROLE"))
    await db_session.execute(
        text("UPDATE store_members SET role = 'cashier' WHERE id = :m"), {"m": member}
    )
    r = await client.get("/api/v1/cash-sessions", headers=_bearer(token))

    assert r.status_code == 403
    assert _code(r) == "PERMISSION_DENIED"
    assert r.json()["details"] == {"permission": "cash.view"}


@pytest.mark.asyncio
async def test_permissions_renvoyees_au_membre(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    _, cashier_token = await _operator_token(client, db_session, ctx, "cashier")

    owner = await client.get("/api/v1/members/me", headers=_bearer(ctx["access_token"]))
    cashier = await client.get("/api/v1/members/me", headers=_bearer(cashier_token))

    assert set(owner.json()["permissions"]) == {p.value for p in Permission}
    assert cashier.json()["permissions"] == sorted(p.value for p in ROLE_PERMISSIONS[Role.CASHIER])


@pytest.mark.asyncio
async def test_le_caissier_ne_lit_pas_le_compte_du_proprietaire(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Le jeton d'opérateur porte le compte du propriétaire (`sub`, ADR-0020)."""
    ctx = await _owner_device(client, db_session)
    _, token = await _operator_token(client, db_session, ctx, "cashier")

    me = await client.get("/api/v1/users/me", headers=_bearer(token))
    delete = await client.request(
        "DELETE", "/api/v1/users/me", headers=_bearer(token), json={"password": "x"}
    )

    assert _code(me) == "PERMISSION_DENIED"
    assert _code(delete) == "PERMISSION_DENIED"
    assert await _count_users(db_session) == 1


async def _count_users(db: AsyncSession) -> int:
    await db.execute(text("RESET ROLE"))
    return int((await db.execute(text("SELECT count(*) FROM users"))).scalar_one())
