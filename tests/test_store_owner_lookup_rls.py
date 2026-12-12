"""Recherche de la boutique d'un utilisateur sous RLS (store_id_for_owner).

Reproduit le VPS (ADR-0018) : l'API tourne avec pos_app, soumis à la RLS, et la
connexion / la création de boutique n'ont pas encore de app.current_store_id.
Avant le correctif, la boutique restait invisible : token sans store_id.
"""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.email import EmailService
from app.core.exceptions import ConflictError
from app.core.security import decode_token, hash_password
from app.modules.auth import schemas as auth_schemas
from app.modules.auth.models import User
from app.modules.auth.service import AuthService
from app.modules.stores import schemas as store_schemas
from app.modules.stores.models import Store
from app.modules.stores.repository import StoreRepository
from app.modules.stores.service import StoreService
from tests.factories import add_owner_member

_PASSWORD = "motdepasse-test-1"


async def _user(db: AsyncSession, phone: str, *, with_store: bool) -> User:
    """Crée un utilisateur (et sa boutique) en superutilisateur, hors RLS."""
    user = User(phone_number=phone, password_hash=hash_password(_PASSWORD))
    db.add(user)
    await db.flush()
    if with_store:
        store = Store(owner_id=user.id, name=f"Boutique {phone}")
        db.add(store)
        await db.flush()
        await add_owner_member(db, store)
    return user


async def _as_app_role(db: AsyncSession) -> None:
    """Passe sur pos_app (soumis à la RLS), sans contexte de boutique."""
    await db.execute(text("SET LOCAL ROLE pos_app"))


@pytest.mark.asyncio
async def test_login_sous_rls_le_token_porte_la_boutique(
    db_session: AsyncSession, email_service: EmailService
) -> None:
    user = await _user(db_session, "+2250700000101", with_store=True)
    store_id = await db_session.scalar(
        text("SELECT id FROM stores WHERE owner_id = :o"), {"o": user.id}
    )
    await _as_app_role(db_session)

    tokens = await AuthService(db_session, email_service).login(
        auth_schemas.LoginRequest(phone_number=user.phone_number, password=_PASSWORD)
    )

    payload = decode_token(tokens.access_token)
    assert payload is not None
    assert payload["store_id"] == str(store_id)


@pytest.mark.asyncio
async def test_sans_boutique_le_token_n_a_pas_de_store_id(
    db_session: AsyncSession, email_service: EmailService
) -> None:
    user = await _user(db_session, "+2250700000102", with_store=False)
    await _as_app_role(db_session)

    tokens = await AuthService(db_session, email_service).login(
        auth_schemas.LoginRequest(phone_number=user.phone_number, password=_PASSWORD)
    )

    payload = decode_token(tokens.access_token)
    assert payload is not None
    assert "store_id" not in payload


@pytest.mark.asyncio
async def test_creation_de_boutique_sous_rls(db_session: AsyncSession) -> None:
    user = await _user(db_session, "+2250700000103", with_store=False)
    await _as_app_role(db_session)
    service = StoreService(db_session)

    store = await service.create_for_user(user.id, store_schemas.StoreCreate(name="Chez Awa"), None)

    assert store.owner_id == user.id
    with pytest.raises(ConflictError):
        await service.create_for_user(user.id, store_schemas.StoreCreate(name="Doublon"), None)


@pytest.mark.asyncio
async def test_la_recherche_ne_rend_visible_que_sa_boutique(db_session: AsyncSession) -> None:
    user_a = await _user(db_session, "+2250700000104", with_store=True)
    await _user(db_session, "+2250700000105", with_store=True)
    await _as_app_role(db_session)

    store_a = await StoreRepository(db_session).get_by_owner_id(user_a.id)

    assert store_a is not None
    visible = list((await db_session.scalars(text("SELECT id FROM stores"))).all())
    assert visible == [store_a.id]


# --- TD-7 : la fonction SECURITY DEFINER n'est exécutable que par pos_app ---------


@pytest.mark.asyncio
async def test_seul_pos_app_peut_executer_store_id_for_owner(db_session: AsyncSession) -> None:
    public_can, app_can, config = (
        await db_session.execute(
            text(
                "SELECT has_function_privilege('public', 'store_id_for_owner(uuid)', 'EXECUTE'), "
                "has_function_privilege('pos_app', 'store_id_for_owner(uuid)', 'EXECUTE'), "
                "(SELECT proconfig FROM pg_proc WHERE oid = 'store_id_for_owner(uuid)'"
                "::regprocedure)"
            )
        )
    ).one()

    assert public_can is False
    assert app_can is True
    assert "search_path=public, pg_temp" in config


@pytest.mark.asyncio
async def test_un_role_sans_droit_recoit_permission_denied(db_session: AsyncSession) -> None:
    # Rôle créé dans la transaction du test : annulé avec elle.
    await db_session.execute(text("CREATE ROLE pos_test_intrus NOLOGIN"))
    await db_session.execute(text("SET LOCAL ROLE pos_test_intrus"))

    with pytest.raises(DBAPIError, match="permission denied"):
        await db_session.execute(text("SELECT store_id_for_owner(gen_random_uuid())"))
