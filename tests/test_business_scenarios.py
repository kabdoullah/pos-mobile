"""Scénarios du §17 sans test dédié ailleurs (phase 10 de Business).

La table de traçabilité (§17 du document de conception) renvoie chaque
scénario à son test ; ce fichier couvre ceux qui n'en avaient pas :

- S2 : un membre d'une autre boutique cité comme auteur est refusé par la
  base elle-même (clé étrangère composite), pas seulement par l'API ;
- S14 : aucun secret (mot de passe, PIN, code d'activation, secret
  d'appareil, jetons) dans les logs d'un parcours complet ;
- K3 : modifications concurrentes de membres → roster_version strictement
  croissante (verrou de la ligne stores) ;
- K4 : ventes simultanées sur plusieurs connexions → numéros de reçu uniques ;
- O4 : heure du téléphone avancée d'un an → même classement, vente acceptée à
  l'heure du serveur sans bloquer le reste du lot.

Les scénarios de concurrence tournent sous pos_app (RLS active), sur des
connexions distinctes et des données validées.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.modules.members.schemas import MemberUpdate
from app.modules.members.service import MemberService
from tests.conftest import _TEST_DB_URL
from tests.factories import create_user_with_store
from tests.test_attribution import _author, _push, _sale
from tests.test_devices import _PASSWORD, _bearer, _refresh, _step_up
from tests.test_member_pin import (
    _OTHER_PIN,
    _PIN,
    _activate,
    _cashier,
    _initialize,
    _operator,
    _owner_device,
    _reset,
)


async def _scalar(db: AsyncSession, query: str, **params: Any) -> Any:
    await db.execute(text("RESET ROLE"))
    return (await db.execute(text(query), params)).scalar_one()


def _pos_app_engine() -> Any:
    return create_async_engine(_TEST_DB_URL, connect_args={"server_settings": {"role": "pos_app"}})


async def _as_store(session: AsyncSession, store_id: UUID) -> None:
    await session.execute(
        text("SELECT set_config('app.current_store_id', :s, true)"), {"s": str(store_id)}
    )


# --- S2 ---------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_s2_auteur_d_une_autre_boutique_refuse_par_la_base(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    a = await _owner_device(client, db_session, "a@example.com")
    b = await _owner_device(client, db_session, "b@example.com")
    with pytest.raises(IntegrityError, match="fk_sales_performed_by_member"):
        await _scalar(
            db_session,
            "INSERT INTO sales (id, store_id, total_amount, payment_method, created_at, "
            "performed_by_member_id) VALUES (:id, :s, 1000, 'cash', now(), :m) RETURNING id",
            id=uuid4(),
            s=a["store_id"],
            m=b["member_id"],
        )


# --- S14 --------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_s14_aucun_secret_dans_les_logs(
    client: AsyncClient,
    db_session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    ctx = await _owner_device(client, db_session)
    step_up = await _step_up(client, ctx["access_token"])
    await _initialize(client, ctx)
    operator = (await _operator(client, ctx, ctx["member_id"], _PIN)).json()
    await _operator(client, ctx, ctx["member_id"], _OTHER_PIN)  # PIN faux journalisé ?
    cashier = await _cashier(db_session, ctx["store_id"])
    code = (await _reset(client, ctx, cashier)).json()["activation_code"]
    activated = (await _activate(client, ctx, cashier, code)).json()
    refreshed = (await _refresh(client, ctx["device_refresh"])).json()
    await client.get("/api/v1/members/me", headers=_bearer(operator["access_token"]))

    captured = capsys.readouterr()
    logs = caplog.text + captured.out + captured.err
    secrets = {
        "mot de passe": _PASSWORD,
        "PIN": _PIN,
        "PIN faux": _OTHER_PIN,
        "code d'activation": code,
        "secret d'appareil": ctx["device_refresh"],
        "secret renouvelé": refreshed["device_refresh"],
        "jeton de connexion": ctx["access_token"],
        "jeton d'opérateur": operator["access_token"],
        "jeton d'employé": activated["access_token"],
        "jeton de step-up": step_up["X-Step-Up-Token"],
    }
    assert [name for name, value in secrets.items() if value in logs] == []


# --- K3 ---------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_k3_modifications_concurrentes_des_membres(db_engine: Any) -> None:
    maker = async_sessionmaker(db_engine, expire_on_commit=False)
    async with maker() as setup:
        _, store = await create_user_with_store(setup, "k3@example.com")
        owner = (
            await setup.execute(
                text("SELECT id FROM store_members WHERE store_id = :s AND role = 'owner'"),
                {"s": store.id},
            )
        ).scalar_one()
        employees = [
            (
                await setup.execute(
                    text(
                        "INSERT INTO store_members (store_id, display_name, role, roster_version) "
                        "VALUES (:s, :n, 'cashier', 1) RETURNING id"
                    ),
                    {"s": store.id, "n": f"Employé {i}"},
                )
            ).scalar_one()
            for i in range(10)
        ]
        before = (
            await setup.execute(
                text("SELECT roster_version FROM stores WHERE id = :s"), {"s": store.id}
            )
        ).scalar_one()
        await setup.commit()

    engine = _pos_app_engine()
    try:
        app_maker = async_sessionmaker(engine, expire_on_commit=False)

        async def rename(member_id: UUID, i: int) -> None:
            async with app_maker() as session:
                await _as_store(session, store.id)
                await MemberService(session).update_employee(
                    store.id, owner, None, member_id, MemberUpdate(display_name=f"Renommé {i}")
                )
                await session.commit()

        await asyncio.gather(*(rename(m, i) for i, m in enumerate(employees)))
    finally:
        await engine.dispose()

    async with maker() as check:
        after = (
            await check.execute(
                text("SELECT roster_version FROM stores WHERE id = :s"), {"s": store.id}
            )
        ).scalar_one()
        versions = (
            (
                await check.execute(
                    text("SELECT roster_version FROM store_members WHERE id = ANY(:ids)"),
                    {"ids": employees},
                )
            )
            .scalars()
            .all()
        )
    assert after == before + len(employees)
    assert sorted(versions) == list(range(before + 1, after + 1))


# --- K4 ---------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_k4_numeros_de_recu_uniques_en_concurrence(db_engine: Any) -> None:
    maker = async_sessionmaker(db_engine, expire_on_commit=False)
    async with maker() as setup:
        _, store = await create_user_with_store(setup, "k4@example.com")
        await setup.commit()

    engine = _pos_app_engine()
    try:
        app_maker = async_sessionmaker(engine, expire_on_commit=False)

        async def sell() -> int:
            async with app_maker() as session:
                await _as_store(session, store.id)
                number: int = (
                    await session.execute(
                        text(
                            "INSERT INTO sales (id, store_id, total_amount, payment_method, "
                            "created_at) VALUES (:id, :s, 500, 'cash', now()) "
                            "RETURNING receipt_number"
                        ),
                        {"id": uuid4(), "s": store.id},
                    )
                ).scalar_one()
                await session.commit()
                return number

        numbers = await asyncio.gather(*(sell() for _ in range(20)))
    finally:
        await engine.dispose()

    assert sorted(numbers) == list(range(1, 21))


# --- O4 ---------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_o4_horloge_avancee_d_un_an(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    ahead = _sale(_author(ctx, 1), created_at=datetime.now(UTC) + timedelta(days=365))
    normal = _sale(_author(ctx, 2))

    r = await _push(client, ctx["access_token"], ahead, normal)

    assert r.status_code == 200, r.text
    assert [(x["status"], x.get("error_code")) for x in r.json()["results"]] == [
        ("created", None),
        ("created", None),
    ]
    stored, status = (
        await db_session.execute(
            text("SELECT created_at, attribution_status FROM sales WHERE id = :id"),
            {"id": ahead["id"]},
        )
    ).one()
    assert abs(stored - datetime.now(UTC)) < timedelta(minutes=1)
    assert status == "verified"
    replay = await _push(client, ctx["access_token"], ahead)
    assert replay.json()["results"][0]["status"] == "already_exists"
