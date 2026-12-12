"""Déclassement de formule et jeton d'appareil seul (phase 7b de Business).

- reconcile_plan : Business perdu → employés `plan_downgrade` (disabled_at =
  fin des droits), propriétaire actif, une seule écriture ; retour en
  Business → seuls les `plan_downgrade` reviennent.
- Déclencheurs : connexion, refresh, /sync/* (avant le classement), gestion
  des membres, validation d'un paiement ; tâche horaire sous pos_app.
- Jeton d'appareil seul dans une boutique avec employés : file et
  changements seulement (403 OPERATOR_SESSION_REQUIRED sinon).
"""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.jobs.reconcile_plans import run
from app.modules.admin.service import AdminService
from app.modules.members.service import MemberService
from tests.conftest import _TEST_DB_URL
from tests.factories import create_admin, create_user_with_store
from tests.test_attribution import _author, _push, _sale
from tests.test_devices import _bearer, _code, _refresh, _step_up
from tests.test_member_pin import _initialize, _operator, _owner_device
from tests.test_permissions import _member, _operator_token


async def _sql(db: AsyncSession, query: str, **params: Any) -> list[Any]:
    await db.execute(text("RESET ROLE"))
    return list((await db.execute(text(query), params)).all())


async def _business(
    db: AsyncSession, store_id: Any, starts: datetime, expires: datetime, status: str = "approved"
) -> UUID:
    """Période Business (et sa demande de paiement) ; renvoie l'id de la demande."""
    request_id = uuid4()
    reviewed = "now()" if status != "pending" else "NULL"
    await _sql(
        db,
        "INSERT INTO payment_requests (id, store_id, plan, amount_fcfa, sender_phone, paid_on, "
        f"status, reviewed_at, created_at, updated_at) VALUES (:id, :s, 'business', 1, "
        f"'+2250700000000', current_date, :st, {reviewed}, now(), now()) RETURNING id",
        id=request_id,
        s=store_id,
        st=status,
    )
    if status == "approved":
        await _sql(
            db,
            "INSERT INTO subscriptions (id, store_id, plan, starts_at, expires_at, "
            "payment_request_id, created_at) VALUES (gen_random_uuid(), :s, 'business', :a, "
            ":b, :p, now()) RETURNING id",
            s=store_id,
            a=starts,
            b=expires,
            p=request_id,
        )
    return request_id


async def _employee(db: AsyncSession, store_id: Any, role: str, name: str) -> UUID:
    rows = await _sql(
        db,
        "INSERT INTO store_members (store_id, display_name, role, roster_version) "
        "VALUES (:s, :n, :r, 1) RETURNING id",
        s=store_id,
        n=name,
        r=role,
    )
    member_id: UUID = rows[0][0]
    return member_id


async def _seen_on_device(db: AsyncSession, ctx: dict[str, Any], member_id: UUID) -> None:
    await _sql(
        db,
        "INSERT INTO device_member_sessions (store_id, installation_id, member_id) "
        "SELECT store_id, installation_id, :m FROM store_devices WHERE id = :d RETURNING id",
        m=member_id,
        d=ctx["device_id"],
    )


async def _members(db: AsyncSession, store_id: Any) -> dict[UUID, tuple[bool, str | None]]:
    rows = await _sql(
        db,
        "SELECT id, is_active, disabled_reason::text FROM store_members WHERE store_id = :s",
        s=store_id,
    )
    return {r[0]: (r[1], r[2]) for r in rows}


async def _state(db: AsyncSession, store_id: Any) -> tuple[int, bool, list[str]]:
    roster, marker = (
        await _sql(
            db,
            "SELECT roster_version, members_plan_suspended_at IS NOT NULL FROM stores "
            "WHERE id = :s",
            s=store_id,
        )
    )[0]
    events = await _sql(
        db,
        "SELECT event_type FROM store_activity_log WHERE store_id = :s "
        "AND event_type LIKE 'members\\_plan\\_%' ORDER BY recorded_at, event_type",
        s=store_id,
    )
    return roster, marker, [e[0] for e in events]


@pytest.mark.asyncio
@pytest.mark.real_plans
async def test_declassement_puis_retour(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    now = datetime.now(UTC)
    ended = now - timedelta(hours=2)
    await _business(db_session, ctx["store_id"], now - timedelta(days=30), ended)
    cashier = await _member(db_session, ctx["store_id"], "cashier")
    manager = await _member(db_session, ctx["store_id"], "manager")
    manual = await _employee(db_session, ctx["store_id"], "cashier", "Ancien")
    await _sql(
        db_session,
        "UPDATE store_members SET is_active = false, "
        "disabled_at = now(), disabled_roster_version = 1, disabled_reason = 'manual' "
        "WHERE id = :m RETURNING id",
        m=manual,
    )
    roster0, _, _ = await _state(db_session, ctx["store_id"])

    await MemberService(db_session).reconcile_plan(ctx["store_id"])
    await MemberService(db_session).reconcile_plan(ctx["store_id"])  # idempotent

    members = await _members(db_session, ctx["store_id"])
    assert members[UUID(ctx["member_id"])] == (True, None)
    assert members[cashier] == members[manager] == (False, "plan_downgrade")
    assert members[manual] == (False, "manual")
    disabled_at = (
        await _sql(db_session, "SELECT disabled_at FROM store_members WHERE id = :m", m=cashier)
    )[0][0]
    assert disabled_at == ended
    assert await _state(db_session, ctx["store_id"]) == (
        roster0 + 1,
        True,
        ["members_plan_suspended"],
    )

    # Pendant le déclassement, le propriétaire passe le gérant en `manual`.
    patched = await client.patch(
        f"/api/v1/members/{manager}",
        json={"is_active": False},
        headers=await _step_up(client, ctx["access_token"]),
    )
    assert patched.json()["disabled_reason"] == "manual"

    await _business(
        db_session, ctx["store_id"], now - timedelta(minutes=1), now + timedelta(days=30)
    )
    await MemberService(db_session).reconcile_plan(ctx["store_id"])
    await MemberService(db_session).reconcile_plan(ctx["store_id"])

    members = await _members(db_session, ctx["store_id"])
    assert members[cashier] == (True, None)
    assert members[manager] == (False, "manual")
    assert members[manual] == (False, "manual")
    roster, marker, events = await _state(db_session, ctx["store_id"])
    assert marker is False
    assert sorted(events) == ["members_plan_restored", "members_plan_suspended"]
    assert roster == roster0 + 3  # suspension, PATCH, retour


@pytest.mark.asyncio
@pytest.mark.real_plans
async def test_sans_employe_rien_a_faire(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    roster0, _, _ = await _state(db_session, ctx["store_id"])

    await MemberService(db_session).reconcile_plan(ctx["store_id"])

    assert await _state(db_session, ctx["store_id"]) == (roster0, False, [])


@pytest.mark.asyncio
@pytest.mark.real_plans
async def test_synchro_reconcilie_avant_le_classement(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Fin des droits Business sans tâche horaire : le push suspend d'abord, puis classe."""
    ctx = await _owner_device(client, db_session)
    now = datetime.now(UTC)
    await _business(db_session, ctx["store_id"], now - timedelta(days=30), now - timedelta(hours=1))
    cashier = await _member(db_session, ctx["store_id"], "cashier")
    await _seen_on_device(db_session, ctx, cashier)
    await _sql(
        db_session,
        "INSERT INTO device_checkpoints (store_id, device_id, seq_head, roster_version, "
        "recorded_at) VALUES (:s, :d, 5, 1, :at) RETURNING id",
        s=ctx["store_id"],
        d=ctx["device_id"],
        at=now - timedelta(hours=2),
    )
    sales = [_sale(_author(ctx, 5, member_id=cashier)), _sale(_author(ctx, 6, member_id=cashier))]

    r = await _push(client, ctx["access_token"], *sales)

    assert [x["status"] for x in r.json()["results"]] == ["created", "created"]
    statuses = await _sql(
        db_session,
        "SELECT device_seq, attribution_status FROM sales WHERE store_id = :s ORDER BY device_seq",
        s=ctx["store_id"],
    )
    assert [tuple(x) for x in statuses] == [(5, "verified"), (6, "offline_window")]
    assert (await _members(db_session, ctx["store_id"]))[cashier] == (False, "plan_downgrade")


@pytest.mark.asyncio
@pytest.mark.real_plans
async def test_session_pin_reconcilie(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    now = datetime.now(UTC)
    await _business(
        db_session, ctx["store_id"], now - timedelta(days=30), now - timedelta(minutes=5)
    )
    cashier = await _member(db_session, ctx["store_id"], "cashier")

    r = await _operator(client, ctx, cashier, "715293")

    assert (r.status_code, _code(r)) == (403, "PIN_INVALID")  # suspendu avant le PIN
    assert (await _members(db_session, ctx["store_id"]))[cashier] == (False, "plan_downgrade")


@pytest.mark.asyncio
@pytest.mark.real_plans
async def test_validation_du_paiement_reactive(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    now = datetime.now(UTC)
    await _business(db_session, ctx["store_id"], now - timedelta(days=40), now - timedelta(days=1))
    cashier = await _member(db_session, ctx["store_id"], "cashier")
    await MemberService(db_session).reconcile_plan(ctx["store_id"])
    assert (await _members(db_session, ctx["store_id"]))[cashier] == (False, "plan_downgrade")
    request_id = await _business(db_session, ctx["store_id"], now, now, status="pending")
    admin = await create_admin(db_session)
    # Session admin : lecture de toutes les boutiques. Un homonyme actif dans
    # une AUTRE boutique ne doit pas bloquer la réactivation.
    other = await _owner_device(client, db_session, "other@example.com")
    await _member(db_session, other["store_id"], "cashier")
    await db_session.execute(text("SET LOCAL ROLE pos_app"))
    await db_session.execute(text("SET LOCAL app.is_platform_admin = 'on'"))

    await AdminService(db_session).review_payment_request(request_id, admin.id, approve=True)

    assert (await _members(db_session, ctx["store_id"]))[cashier] == (True, None)


@pytest.mark.asyncio
@pytest.mark.real_plans
async def test_tache_horaire_sous_pos_app(db_engine: Any) -> None:
    """Boutiques committées ; la tâche tourne en pos_app (RLS active), en concurrence."""
    maker = async_sessionmaker(db_engine, expire_on_commit=False)
    now = datetime.now(UTC)
    async with maker() as setup:
        _, expired = await create_user_with_store(setup, "expired@example.com")
        _, alone = await create_user_with_store(setup, "alone@example.com")
        await _business(setup, expired.id, now - timedelta(days=40), now - timedelta(hours=3))
        employee = await _member(setup, expired.id, "cashier")
        await setup.commit()

    app_engine = create_async_engine(
        _TEST_DB_URL, connect_args={"server_settings": {"role": "pos_app"}}
    )
    try:
        app_maker = async_sessionmaker(app_engine, expire_on_commit=False)
        checked = await asyncio.gather(run(app_maker), run(app_maker))
    finally:
        await app_engine.dispose()

    assert checked[0] == (1, 0)  # seule la boutique avec un employé actif est examinée
    async with maker() as check:
        assert (await _members(check, expired.id))[employee] == (False, "plan_downgrade")
        _, marker, events = await _state(check, expired.id)
        assert (marker, events) == (True, ["members_plan_suspended"])  # une seule écriture
        assert (await _state(check, alone.id))[1:] == (False, [])


@pytest.mark.asyncio
async def test_jeton_d_appareil_seul_restreint(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    assert (await _initialize(client, ctx)).status_code == 200

    # Sans employé : le jeton renouvelé garde les droits du propriétaire.
    refreshed = (await _refresh(client, ctx["device_refresh"])).json()
    assert (
        await client.get("/api/v1/members", headers=_bearer(refreshed["access_token"]))
    ).status_code == 200

    cashier, _ = await _operator_token(client, db_session, ctx, "cashier")
    refreshed = (await _refresh(client, refreshed["device_refresh"])).json()
    device_only = _bearer(refreshed["access_token"])

    members = await client.get("/api/v1/members", headers=device_only)
    product = await client.post(
        "/api/v1/products", json={"name": "Pain", "selling_price": "500"}, headers=device_only
    )
    changes = await client.get("/api/v1/sync/changes", headers=device_only)
    pushed = await _push(
        client, refreshed["access_token"], _sale(_author(ctx, 1, member_id=cashier))
    )
    legacy = await _push(client, refreshed["access_token"], _sale())

    assert (members.status_code, _code(members)) == (403, "OPERATOR_SESSION_REQUIRED")
    assert members.json()["details"] == {"permission": "members.manage"}
    assert (product.status_code, _code(product)) == (403, "OPERATOR_SESSION_REQUIRED")
    assert changes.status_code == 200
    assert pushed.json()["results"][0]["status"] == "created"
    assert (legacy.status_code, _code(legacy)) == (426, "UPGRADE_REQUIRED")

    # Mot de passe tout juste saisi, ou session PIN du propriétaire : droits complets.
    assert (
        await client.get("/api/v1/members", headers=_bearer(ctx["access_token"]))
    ).status_code == 200
    owner_pin = await client.post(
        "/api/v1/auth/operator",
        json={"member_id": ctx["member_id"], "pin": "482915"},
        headers=device_only,
    )
    assert owner_pin.status_code == 200, owner_pin.text
    assert (
        await client.get("/api/v1/members", headers=_bearer(owner_pin.json()["access_token"]))
    ).status_code == 200
