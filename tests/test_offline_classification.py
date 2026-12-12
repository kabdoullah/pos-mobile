"""Classement des opérations hors ligne (phase 6b de Business, §9.4).

- h0 : séquence atteinte par l'appareil avant l'événement ; h1 : séquence au
  premier contact où l'appareil le connaissait. s ≤ h0 → verified ;
  h0 < s ≤ h1 (ou h1 inconnu) → offline_window ; s > h1 → refusée, anomalie.
- L'horloge du téléphone n'intervient pas.
- Auteur accepté seulement s'il a ouvert une session en ligne sur l'installation.
- Opérations à vérifier : GET /operations/to-review (activity.view).
"""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.attribution import AttributionStatus, classify
from app.modules.catalog.models import Product
from app.modules.catalog.repository import ProductRepository
from tests.factories import create_user_with_store
from tests.test_attribution import _author, _push, _sale
from tests.test_devices import _bearer, _code, _device, _login, _refresh
from tests.test_member_pin import _owner_device
from tests.test_permissions import _operator_token


async def _sql(db: AsyncSession, query: str, **params: Any) -> list[Any]:
    await db.execute(text("RESET ROLE"))
    return list((await db.execute(text(query), params)).all())


async def _checkpoint(
    db: AsyncSession,
    ctx: dict[str, Any],
    head: int,
    roster: int,
    at: datetime,
    kind: str = "contact",
) -> None:
    await _sql(
        db,
        "INSERT INTO device_checkpoints (store_id, device_id, seq_head, roster_version, kind, "
        "recorded_at) VALUES (:s, :d, :h, :r, :k, :at) RETURNING id",
        s=ctx["store_id"],
        d=ctx["device_id"],
        h=head,
        r=roster,
        k=kind,
        at=at,
    )


def _statuses(r: Any) -> list[tuple[str, str | None]]:
    assert r.status_code == 200, r.text
    return [(x["status"], x.get("error_code")) for x in r.json()["results"]]


async def _attribution(db: AsyncSession, sale_id: str) -> str:
    rows = await _sql(db, "SELECT attribution_status FROM sales WHERE id = :i", i=sale_id)
    return str(rows[0][0])


@pytest.mark.parametrize(
    ("seq", "h0", "h1", "expected"),
    [
        (5, 5, None, AttributionStatus.VERIFIED),
        (6, 5, None, AttributionStatus.OFFLINE_WINDOW),
        (9, 5, 9, AttributionStatus.OFFLINE_WINDOW),
        (10, 5, 9, None),
        (1, 0, 0, None),
    ],
)
def test_classify(seq: int, h0: int, h1: int | None, expected: AttributionStatus | None) -> None:
    assert classify(seq, h0, h1) == expected


@pytest.mark.asyncio
async def test_desactivation_classement(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    cashier, _ = await _operator_token(client, db_session, ctx, "cashier")
    now = datetime.now(UTC)
    await _checkpoint(db_session, ctx, 10, 1, now - timedelta(hours=2))
    await _checkpoint(db_session, ctx, 30, 2, now - timedelta(minutes=10))  # h1 : sait
    await _sql(
        db_session,
        "UPDATE store_members SET is_active = false, disabled_at = :at, "
        "disabled_roster_version = 2, disabled_reason = 'manual' WHERE id = :m RETURNING id",
        at=now - timedelta(hours=1),
        m=cashier,
    )
    # Horloge du téléphone sans effet : très ancienne ou dans le futur.
    sales = [
        _sale(_author(ctx, 10, member_id=cashier), created_at=now + timedelta(minutes=4)),
        _sale(_author(ctx, 11, member_id=cashier), created_at=now - timedelta(days=30)),
        _sale(_author(ctx, 30, member_id=cashier)),
        _sale(_author(ctx, 31, member_id=cashier), created_at=now - timedelta(days=30)),
    ]

    got = _statuses(await _push(client, ctx["access_token"], *sales))

    assert got == [("created", None)] * 3 + [("rejected", "member_disabled")]
    assert [await _attribution(db_session, s["id"]) for s in sales[:3]] == [
        "verified",
        "offline_window",
        "offline_window",
    ]
    anomalies = await _sql(
        db_session,
        "SELECT target_member_id, details->>'device_seq', details->>'h1', "
        "details->>'error_code' FROM store_activity_log WHERE event_type = 'attribution_anomaly'",
    )
    assert [tuple(a) for a in anomalies] == [(cashier, "31", "30", "member_disabled")]

    review = await client.get("/api/v1/operations/to-review", headers=_bearer(ctx["access_token"]))
    assert review.status_code == 200, review.text
    items = review.json()["items"]
    assert sorted(i["id"] for i in items) == sorted([sales[1]["id"], sales[2]["id"]])
    assert {(i["kind"], i["member_id"]) for i in items} == {("sale", str(cashier))}

    page = await client.get(
        "/api/v1/operations/to-review", params={"limit": 1}, headers=_bearer(ctx["access_token"])
    )
    assert page.json()["has_more"] is True
    rest = await client.get(
        "/api/v1/operations/to-review",
        params={"limit": 1, "cursor": page.json()["next_cursor"]},
        headers=_bearer(ctx["access_token"]),
    )
    assert rest.json()["has_more"] is False
    assert {page.json()["items"][0]["id"], rest.json()["items"][0]["id"]} == {
        sales[1]["id"],
        sales[2]["id"],
    }


@pytest.mark.asyncio
async def test_desactive_sans_contact_tout_en_fenetre(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Aucun point de contrôle depuis la désactivation : h1 inconnu, tout est accepté."""
    ctx = await _owner_device(client, db_session)
    cashier, _ = await _operator_token(client, db_session, ctx, "cashier")
    await _sql(
        db_session,
        "UPDATE store_members SET is_active = false, disabled_at = now(), "
        "disabled_roster_version = 2, disabled_reason = 'manual' WHERE id = :m RETURNING id",
        m=cashier,
    )
    sale = _sale(_author(ctx, 500, member_id=cashier))

    assert _statuses(await _push(client, ctx["access_token"], sale)) == [("created", None)]
    assert await _attribution(db_session, sale["id"]) == "offline_window"


@pytest.mark.asyncio
async def test_anomalie_conservee_sur_route_directe(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    cashier, _ = await _operator_token(client, db_session, ctx, "cashier")
    now = datetime.now(UTC)
    await _checkpoint(db_session, ctx, 3, 2, now - timedelta(minutes=5))
    await _sql(
        db_session,
        "UPDATE store_members SET is_active = false, disabled_at = :at, "
        "disabled_roster_version = 2, disabled_reason = 'manual' WHERE id = :m RETURNING id",
        at=now - timedelta(hours=1),
        m=cashier,
    )
    sale = _sale(_author(ctx, 4, member_id=cashier))

    r = await client.post("/api/v1/sales", json=sale, headers=_bearer(ctx["access_token"]))

    assert (r.status_code, _code(r)) == (403, "MEMBER_DISABLED")
    assert await _sql(db_session, "SELECT 1 FROM sales WHERE id = :i", i=sale["id"]) == []
    anomalies = await _sql(
        db_session,
        "SELECT details->>'device_seq' FROM store_activity_log "
        "WHERE event_type = 'attribution_anomaly'",
    )
    assert [a[0] for a in anomalies] == ["4"]


@pytest.mark.asyncio
async def test_revocation_classement_et_recuperation(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    now = datetime.now(UTC)
    await _checkpoint(db_session, ctx, 5, 1, now - timedelta(hours=2))
    installation = (
        await _sql(
            db_session,
            "UPDATE store_devices SET revoked_at = :at, revoke_reason = 'owner_revoked' "
            "WHERE id = :d RETURNING installation_id",
            at=now - timedelta(hours=1),
            d=ctx["device_id"],
        )
    )[0][0]

    # L'appareil révoqué apprend sa révocation (secret valide) : h1 = 8.
    refused = await client.post(
        "/api/v1/auth/device/refresh",
        json={"device_refresh": ctx["device_refresh"]},
        headers={"X-Device-Seq-Head": "8", "X-Roster-Version": "1"},
    )
    assert (refused.status_code, _code(refused)) == (401, "DEVICE_REVOKED")
    again = await _refresh(client, ctx["device_refresh"])
    assert again.status_code == 401
    seen = await _sql(
        db_session,
        "SELECT seq_head FROM device_checkpoints WHERE device_id = :d AND kind = 'revocation_seen'",
        d=ctx["device_id"],
    )
    assert [s[0] for s in seen] == [8]  # un seul point

    # Réenrôlement de la même installation, puis récupération de la file.
    user = ctx["user"]
    relogged = (await _login(client, user, _device(installation=installation))).json()
    sales = [_sale(_author(ctx, seq)) for seq in (5, 7, 8, 9)]
    got = _statuses(await _push(client, relogged["access_token"], *sales))

    assert got == [("created", None)] * 3 + [("rejected", "author_device_revoked")]
    assert [await _attribution(db_session, s["id"]) for s in sales[:3]] == [
        "verified",
        "offline_window",
        "offline_window",
    ]


@pytest.mark.asyncio
async def test_secret_inconnu_n_ecrit_pas_de_point(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    await _sql(
        db_session,
        "UPDATE store_devices SET revoked_at = now(), revoke_reason = 'owner_revoked' "
        "WHERE id = :d RETURNING id",
        d=ctx["device_id"],
    )
    store, device, _ = ctx["device_refresh"].split(".", 2)
    forged = f"{store}.{device}.{'x' * 43}"

    r = await _refresh(client, forged)

    assert r.status_code == 401
    assert (
        await _sql(
            db_session,
            "SELECT 1 FROM device_checkpoints WHERE kind = 'revocation_seen'",
        )
        == []
    )


@pytest.mark.asyncio
async def test_auteur_vu_seulement_sur_son_installation(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Le caissier activé sur la tablette A n'est pas accepté comme auteur sur B."""
    ctx = await _owner_device(client, db_session)
    cashier, _ = await _operator_token(client, db_session, ctx, "cashier")
    other = (await _login(client, ctx["user"], _device("Tablette B"))).json()
    other_ctx = {**ctx, "device_id": other["device_id"]}

    on_a = _sale(_author(ctx, 1, member_id=cashier))
    on_b = _sale(_author(other_ctx, 1, member_id=cashier))
    owner_on_b = _sale(_author(other_ctx, 2))

    assert _statuses(await _push(client, ctx["access_token"], on_a)) == [("created", None)]
    assert _statuses(await _push(client, other["access_token"], on_b, owner_on_b)) == [
        ("rejected", "author_not_seen_on_device"),
        ("created", None),
    ]


@pytest.mark.asyncio
async def test_operations_a_verifier_permission_et_isolation(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    other = await _owner_device(client, db_session, "other@example.com")
    _, cashier_token = await _operator_token(client, db_session, ctx, "cashier")
    manager, _ = await _operator_token(client, db_session, ctx, "manager")
    await _sql(
        db_session,
        "UPDATE store_members SET is_active = false, disabled_at = now(), "
        "disabled_roster_version = 2, disabled_reason = 'manual' WHERE id = :m RETURNING id",
        m=manager,
    )
    assert _statuses(
        await _push(client, ctx["access_token"], _sale(_author(ctx, 1, member_id=manager)))
    ) == [("created", None)]

    denied = await client.get("/api/v1/operations/to-review", headers=_bearer(cashier_token))
    foreign = await client.get(
        "/api/v1/operations/to-review", headers=_bearer(other["access_token"])
    )

    assert (denied.status_code, _code(denied)) == (403, "PERMISSION_DENIED")
    assert foreign.status_code == 200
    assert foreign.json()["items"] == []


@pytest.mark.asyncio
async def test_cinquante_ajustements_de_stock_concurrents(db_engine: Any) -> None:
    """C16 : 50 décomptes concurrents, sur des connexions distinctes, s'additionnent tous."""
    maker = async_sessionmaker(db_engine, expire_on_commit=False)
    async with maker() as setup:
        _, store = await create_user_with_store(setup, "stock@example.com")
        product = Product(store_id=store.id, name="Pain", selling_price=500, current_stock=100)
        setup.add(product)
        await setup.commit()

    async def adjust(delta: int) -> None:
        async with maker() as session:
            row = await session.get(Product, product.id)
            assert row is not None
            await ProductRepository(session).adjust_stock(row, delta, enable_tracking=False)
            await session.commit()

    await asyncio.gather(*(adjust(-1 if i % 2 else 3) for i in range(50)))

    async with maker() as check:
        final = await check.get(Product, product.id)
        assert final is not None
        assert final.current_stock == 100 + 25 * 3 - 25
