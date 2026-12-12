"""Membres d'une boutique (phase 2 de Business, ADR-0019).

Chaque boutique a son membre propriétaire ; la boutique d'un compte se résout
par son appartenance. Les requêtes HTTP jouent sous pos_app (RLS appliquée).
"""

from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import create_access_token, decode_token
from tests.factories import auth_headers, create_user, create_user_with_store

_PASSWORD = "motdepasse-test-1"
_DISABLED = "false, now(), 1, 'manual'"


async def _members(db: AsyncSession, store_id: UUID) -> list[tuple[str, str, bool]]:
    """(display_name, role, is_active) des membres, lus en superutilisateur."""
    await db.execute(text("RESET ROLE"))
    rows = await db.execute(
        text(
            "SELECT display_name, role::text, is_active FROM store_members "
            "WHERE store_id = :s ORDER BY created_at"
        ),
        {"s": store_id},
    )
    return [(r[0], r[1], r[2]) for r in rows]


async def _as_app(db: AsyncSession, store_id: UUID | None = None) -> None:
    await db.execute(text("SET LOCAL ROLE pos_app"))
    if store_id is not None:
        await db.execute(text(f"SET LOCAL app.current_store_id = '{store_id}'"))


# --- Création et résolution ------------------------------------------------------


@pytest.mark.asyncio
async def test_inscription_cree_le_proprietaire_et_login_le_resout(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    phone = "+2250700000201"
    reg = await client.post(
        "/api/v1/auth/register",
        json={"phone_number": phone, "password": _PASSWORD, "email": "membre@example.com"},
    )
    assert reg.status_code == 201

    login = await client.post(
        "/api/v1/auth/login", json={"phone_number": phone, "password": _PASSWORD}
    )
    assert login.status_code == 200
    payload = decode_token(login.json()["access_token"])
    assert payload is not None

    assert await _members(db_session, UUID(payload["store_id"])) == [
        ("Propriétaire", "owner", True)
    ]


@pytest.mark.asyncio
async def test_post_stores_cree_le_proprietaire_avec_le_nom_du_compte(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    user = await create_user(db_session, "sansboutique@example.com")
    user.display_name = "Awa"
    await db_session.flush()
    headers = {"Authorization": f"Bearer {create_access_token(user.id)}"}

    created = await client.post("/api/v1/stores", json={"name": "Chez Awa"}, headers=headers)
    assert created.status_code == 201
    assert await _members(db_session, UUID(created.json()["id"])) == [("Awa", "owner", True)]

    again = await client.post("/api/v1/stores", json={"name": "Doublon"}, headers=headers)
    assert again.status_code == 409


@pytest.mark.asyncio
async def test_le_nom_du_compte_est_reporte_sur_le_proprietaire(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    user, store = await create_user_with_store(db_session, "renomme@example.com")
    headers = auth_headers(user.id, store.id)

    named = await client.patch("/api/v1/users/me", json={"display_name": "Awa K."}, headers=headers)
    assert named.status_code == 200
    assert await _members(db_session, store.id) == [("Awa K.", "owner", True)]

    cleared = await client.patch("/api/v1/users/me", json={"display_name": None}, headers=headers)
    assert cleared.status_code == 200
    assert await _members(db_session, store.id) == [("Propriétaire", "owner", True)]


@pytest.mark.asyncio
async def test_sans_appartenance_active_pas_de_boutique(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """La boutique se résout par l'appartenance, plus par stores.owner_id."""
    user, store = await create_user_with_store(db_session, "inactif@example.com")
    await db_session.execute(
        text(
            "UPDATE store_members SET is_active = false, disabled_at = now(), "
            "disabled_roster_version = 1, disabled_reason = 'manual' WHERE store_id = :s"
        ),
        {"s": store.id},
    )

    response = await client.get("/api/v1/stores/me", headers=auth_headers(user.id, store.id))

    # Sans appartenance active, aucun rôle donc aucune permission (ADR-0021).
    assert response.status_code == 403
    assert response.json()["code"] == "PERMISSION_DENIED"


# --- Fonction active_membership_for_user ------------------------------------------


@pytest.mark.asyncio
async def test_active_membership_for_user_droits(db_session: AsyncSession) -> None:
    public_can, app_can, config = (
        await db_session.execute(
            text(
                "SELECT has_function_privilege('public', 'active_membership_for_user(uuid)', "
                "'EXECUTE'), has_function_privilege('pos_app', "
                "'active_membership_for_user(uuid)', 'EXECUTE'), (SELECT proconfig FROM pg_proc "
                "WHERE oid = 'active_membership_for_user(uuid)'::regprocedure)"
            )
        )
    ).one()

    assert public_can is False
    assert app_can is True
    assert "search_path=public, pg_temp" in config


@pytest.mark.asyncio
async def test_active_membership_for_user_limitee_au_compte_et_aux_actifs(
    db_session: AsyncSession,
) -> None:
    user_a, store_a = await create_user_with_store(db_session, "a@example.com")
    user_b, store_b = await create_user_with_store(db_session, "b@example.com")
    await db_session.execute(
        text(
            "UPDATE store_members SET is_active = false, disabled_at = now(), "
            "disabled_roster_version = 1, disabled_reason = 'manual' WHERE store_id = :s"
        ),
        {"s": store_b.id},
    )
    await _as_app(db_session)
    query = text("SELECT store_id, role::text FROM active_membership_for_user(:u)")

    rows_a = (await db_session.execute(query, {"u": user_a.id})).all()
    rows_b = (await db_session.execute(query, {"u": user_b.id})).all()

    assert [(r[0], r[1]) for r in rows_a] == [(store_a.id, "owner")]
    assert rows_b == []


# --- Isolation, suppression, unicités ----------------------------------------------


@pytest.mark.asyncio
async def test_isolation_rls(db_session: AsyncSession) -> None:
    _, store_a = await create_user_with_store(db_session, "iso-a@example.com")
    await create_user_with_store(db_session, "iso-b@example.com")
    await _as_app(db_session, store_a.id)

    visible = (await db_session.execute(text("SELECT store_id FROM store_members"))).scalars()

    assert list(visible) == [store_a.id]


@pytest.mark.asyncio
async def test_suppression_d_un_membre_refusee(db_session: AsyncSession) -> None:
    _, store = await create_user_with_store(db_session, "del@example.com")
    await _as_app(db_session, store.id)

    with pytest.raises(DBAPIError, match="DELETE not allowed"):
        await db_session.execute(text("DELETE FROM store_members"))


@pytest.mark.asyncio
async def test_purge_de_la_boutique_supprime_les_membres(db_session: AsyncSession) -> None:
    _, store = await create_user_with_store(db_session, "purge@example.com")
    await _as_app(db_session, store.id)

    await db_session.execute(text("SELECT purge_store(:s)"), {"s": store.id})

    assert await _members(db_session, store.id) == []


_INSERT = "INSERT INTO store_members (store_id, user_id, display_name, role, roster_version"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("statement", "constraint"),
    [
        # Un seul propriétaire actif par boutique.
        (f"{_INSERT}) VALUES (:s, :free, 'Second', 'owner', 1)", "uq_store_members_one_owner"),
        # Noms distincts (sans casse) parmi les actifs.
        (
            f"{_INSERT}) VALUES (:s, NULL, 'propriétaire', 'cashier', 1)",
            "uq_store_members_active_name",
        ),
        # Un compte au plus une fois par boutique, même désactivé.
        (
            f"{_INSERT}, is_active, disabled_at, disabled_roster_version, disabled_reason) "
            f"VALUES (:s, :owner, 'Encore', 'cashier', 1, {_DISABLED})",
            "uq_store_members_store_user",
        ),
        # Un compte actif dans une seule boutique.
        (
            f"{_INSERT}) VALUES (:s2, :owner, 'Ailleurs', 'cashier', 1)",
            "uq_store_members_user_single_store",
        ),
        # Le propriétaire a toujours un compte.
        (f"{_INSERT}) VALUES (:s, NULL, 'Sans compte', 'owner', 1)", "ck_store_members_owner"),
        # Désactivation cohérente.
        (
            f"{_INSERT}, is_active) VALUES (:s, NULL, 'Moitié', 'cashier', 1, false)",
            "ck_store_members_disabled",
        ),
    ],
)
async def test_contraintes(db_session: AsyncSession, statement: str, constraint: str) -> None:
    owner, store = await create_user_with_store(db_session, "u1@example.com")
    _, store2 = await create_user_with_store(db_session, "u2@example.com")
    free = await create_user(db_session, "u3@example.com")
    params = {"s": store.id, "s2": store2.id, "owner": owner.id, "free": free.id}

    with pytest.raises(IntegrityError, match=constraint):
        await db_session.execute(text(statement), params)
