"""Journal d'activité (phase 9 de Business, §11).

- Catalogue : événements écrits par trigger (création, modification, prix,
  suppression), rien quand seul le stock change.
- POST /sync/activity : événements de l'appareil, idempotents, auteur
  contrôlé comme une opération, `details` en liste blanche.
- GET /activity : opérations lues dans leurs tables + journal, sans
  duplication, filtres, pagination, permission, formule, isolation.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from tests.test_attribution import _author, _push, _result, _sale
from tests.test_devices import _bearer
from tests.test_member_pin import _owner_device
from tests.test_permissions import _member, _operator_token


async def _sql(db: AsyncSession, query: str, **params: Any) -> list[Any]:
    await db.execute(text("RESET ROLE"))
    return list((await db.execute(text(query), params)).all())


async def _events(db: AsyncSession, store_id: Any, prefix: str) -> list[Any]:
    return await _sql(
        db,
        "SELECT event_type, actor_member_id, details FROM store_activity_log "
        "WHERE store_id = :s AND event_type LIKE :p ORDER BY recorded_at, event_type",
        s=store_id,
        p=f"{prefix}%",
    )


def _event(
    ctx: dict[str, Any], event_type: str, seq: int, member: Any, **kw: Any
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": str(kw.pop("event_id", None) or uuid4()),
        "event_type": event_type,
        "author": _author(ctx, seq, member_id=member, auth_level="device"),
        "occurred_at": datetime.now(UTC).isoformat(),
    }
    if kw:
        body["details"] = {k: str(v) for k, v in kw.items()}
    return body


async def _push_events(client: AsyncClient, token: str, *events: dict[str, Any]) -> Response:
    return await client.post(
        "/api/v1/sync/activity", json={"events": list(events)}, headers=_bearer(token)
    )


async def _all_pages(client: AsyncClient, token: str, **params: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor = None
    while True:
        query = {**params, **({"cursor": cursor} if cursor else {})}
        r = await client.get("/api/v1/activity", params=query, headers=_bearer(token))
        assert r.status_code == 200, r.text
        body = r.json()
        items += body["items"]
        cursor = body["next_cursor"]
        if not body["has_more"]:
            return items


# --- Catalogue -------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_catalogue_journalise_sans_bruit_de_stock(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    manager, token = await _operator_token(client, db_session, ctx, "manager")
    headers = _bearer(token)

    created = await client.post(
        "/api/v1/products",
        json={"name": "Riz 5 kg", "unit_price": "5000.00", "current_stock": 10},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    product_id = created.json()["id"]
    updated = await client.patch(
        f"/api/v1/products/{product_id}", json={"unit_price": "5500.00"}, headers=headers
    )
    assert updated.status_code == 200, updated.text
    # Stock seul (une vente) ou valeur inchangée : aucun événement.
    await _sql(
        db_session,
        "UPDATE products SET current_stock = current_stock - 1, name = name WHERE id = :p "
        "RETURNING id",
        p=product_id,
    )
    deleted = await client.delete(f"/api/v1/products/{product_id}", headers=headers)
    assert deleted.status_code == 204, deleted.text

    # Même transaction en test : recorded_at égaux, on indexe par type.
    events = await _events(db_session, ctx["store_id"], "product_")
    by_type = {e[0]: e for e in events}
    assert len(events) == 3
    assert set(by_type) == {"product_created", "product_updated", "product_deleted"}
    assert {e[1] for e in events} == {manager}
    created_details = by_type["product_created"][2]
    assert created_details == {
        "product_id": product_id,
        "name": "Riz 5 kg",
        "selling_price": "5000.00",
    }
    assert by_type["product_updated"][2]["changed"] == ["selling_price"]
    assert by_type["product_updated"][2]["selling_price"] == {"old": "5000.00", "new": "5500.00"}


@pytest.mark.asyncio
async def test_prix_d_achat_jamais_en_valeur(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    headers = _bearer(ctx["access_token"])
    created = await client.post(
        "/api/v1/products",
        json={"name": "Huile", "unit_price": "1500.00", "purchase_price": "1100.00"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    product_id = created.json()["id"]
    r = await client.patch(
        f"/api/v1/products/{product_id}", json={"purchase_price": "1200.00"}, headers=headers
    )
    assert r.status_code == 200, r.text

    events = await _events(db_session, ctx["store_id"], "product_")
    updated = [e for e in events if e[0] == "product_updated"]
    assert [e[2]["changed"] for e in updated] == [["purchase_price"]]
    assert "1100" not in str(events)
    assert "1200" not in str(events)


# --- POST /sync/activity ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_evenements_de_l_appareil(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    cashier, _ = await _operator_token(client, db_session, ctx, "cashier")
    owner = ctx["member_id"]
    # Jeton d'appareil seul : la file est poussée sans session d'opérateur.
    token = ctx["access_token"]

    switched = _event(ctx, "operator_switched", 5, cashier, from_member_id=owner)
    locked = _event(ctx, "pin_locked", 6, cashier)
    r = await _push_events(client, token, switched, locked)
    assert r.status_code == 200, r.text
    assert [x["status"] for x in r.json()["results"]] == ["created", "created"]

    again = await _push_events(client, token, switched)
    assert again.json()["results"][0]["status"] == "already_exists"

    row = (
        await _sql(
            db_session,
            "SELECT actor_member_id, target_member_id, device_id, device_seq, "
            "attribution_status, client_occurred_at IS NOT NULL, details "
            "FROM store_activity_log WHERE id = :i",
            i=switched["id"],
        )
    )[0]
    assert tuple(row) == (
        cashier,
        UUID(owner),
        UUID(ctx["device_id"]),
        5,
        "verified",
        True,
        {"from_member_id": owner},
    )


@pytest.mark.asyncio
async def test_evenements_refuses(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    cashier, _ = await _operator_token(client, db_session, ctx, "cashier")
    never_seen = await _member(db_session, ctx["store_id"], "manager")
    token = ctx["access_token"]

    handover = _event(
        ctx,
        "cash_handover_skipped",
        7,
        cashier,
        to_member_id=ctx["member_id"],
        cash_session_id=uuid4(),
    )
    r = await _push_events(
        client,
        token,
        handover,
        _event(ctx, "operator_switched", 8, cashier, from_member_id=uuid4()),
        _event(ctx, "pin_locked", 9, never_seen),
    )
    assert r.status_code == 200, r.text
    assert [(x["status"], x["error_code"]) for x in r.json()["results"]] == [
        ("rejected", "cash_session_not_found"),
        ("rejected", "member_not_in_store"),
        ("rejected", "author_not_seen_on_device"),
    ]
    assert await _events(db_session, ctx["store_id"], "operator_switched") == []

    # Liste blanche : aucun autre champ dans details, ni à la racine.
    extra = _event(ctx, "pin_locked", 10, cashier)
    extra["details"] = {"pin": "123456"}
    assert (await _push_events(client, token, extra)).status_code == 422
    extra = _event(ctx, "pin_locked", 10, cashier)
    extra["note"] = "x"
    assert (await _push_events(client, token, extra)).status_code == 422


@pytest.mark.asyncio
async def test_passation_ignoree(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    cashier, cashier_token = await _operator_token(client, db_session, ctx, "cashier")
    opened = await client.post(
        "/api/v1/cash-sessions",
        json={
            "id": str(uuid4()),
            "device_id": str(uuid4()),
            "opening_amount": "10000",
            "opened_at": datetime.now(UTC).isoformat(),
            "author": _author(ctx, 1, member_id=cashier),
        },
        headers=_bearer(cashier_token),
    )
    assert opened.status_code == 201, opened.text
    session_id = opened.json()["id"]

    event = _event(
        ctx,
        "cash_handover_skipped",
        2,
        cashier,
        to_member_id=ctx["member_id"],
        cash_session_id=session_id,
    )
    r = await _push_events(client, ctx["access_token"], event)
    assert r.json()["results"][0]["status"] == "created", r.text
    events = await _events(db_session, ctx["store_id"], "cash_handover_skipped")
    assert events[0][1] == cashier
    assert events[0][2] == {"to_member_id": ctx["member_id"], "cash_session_id": session_id}


# --- GET /activity ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_activite_sans_duplication_filtres_et_pages(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    cashier, cashier_token = await _operator_token(client, db_session, ctx, "cashier")
    _, manager_token = await _operator_token(client, db_session, ctx, "manager")
    token = ctx["access_token"]

    sales = [_sale(_author(ctx, seq, member_id=cashier, auth_level="device")) for seq in (1, 2)]
    for sale in sales:
        assert _result(await _push(client, token, sale))["status"] == "created"
    owner_sale = _sale(_author(ctx, 3))
    assert _result(await _push(client, token, owner_sale))["status"] == "created"
    switched = _event(ctx, "operator_switched", 4, cashier, from_member_id=ctx["member_id"])
    assert (await _push_events(client, token, switched)).status_code == 200

    everything = await _all_pages(client, manager_token, limit=1)
    ids = [(i["kind"], i["id"]) for i in everything]
    assert len(ids) == len(set(ids))
    sale_ids = {s["id"] for s in [*sales, owner_sale]}
    assert sorted(i["id"] for i in everything if i["kind"] == "sale") == sorted(sale_ids)
    # Une vente n'est jamais recopiée dans le journal (ni ses mouvements de stock).
    assert all(i["id"] not in sale_ids for i in everything if i["kind"] != "sale")
    assert [i["at"] for i in everything] == sorted((i["at"] for i in everything), reverse=True)

    mine = await _all_pages(client, token, member_id=str(cashier))
    assert {i["id"] for i in mine} >= {sales[0]["id"], sales[1]["id"], switched["id"]}
    # Le reste : événements qui le visent (création, code d'activation, activation).
    assert all(str(cashier) in (i["member_id"], i["target_member_id"]) for i in mine)
    assert owner_sale["id"] not in {i["id"] for i in mine}
    # Le propriétaire est la cible du changement d'opérateur.
    owner_items = await _all_pages(client, token, member_id=ctx["member_id"])
    assert switched["id"] in {i["id"] for i in owner_items}

    only_sales = await _all_pages(client, token, kind="sale")
    assert {i["kind"] for i in only_sales} == {"sale"}
    events = await _all_pages(client, token, kind="event")
    event = next(i for i in events if i["id"] == switched["id"])
    assert event["event_type"] == "operator_switched"
    assert event["target_member_id"] == ctx["member_id"]

    future = datetime(2099, 1, 1, tzinfo=UTC).isoformat()
    assert await _all_pages(client, token, **{"from": future}) == []

    refused = await client.get("/api/v1/activity", headers=_bearer(cashier_token))
    assert refused.status_code == 403
    assert refused.json()["code"] == "PERMISSION_DENIED"


@pytest.mark.asyncio
async def test_activite_isolee_par_boutique(client: AsyncClient, db_session: AsyncSession) -> None:
    a = await _owner_device(client, db_session, "a@example.com")
    b = await _owner_device(client, db_session, "b@example.com")
    pushed = await _push(client, a["access_token"], _sale(_author(a, 1)))
    assert _result(pushed)["status"] == "created"
    created = await client.post(
        "/api/v1/products",
        json={"name": "Sucre", "unit_price": "800.00"},
        headers=_bearer(a["access_token"]),
    )
    assert created.status_code == 201

    seen_by_a = {i["id"] for i in await _all_pages(client, a["access_token"])}
    seen_by_b = {i["id"] for i in await _all_pages(client, b["access_token"])}
    assert created.json()["id"] not in str(seen_by_b)
    assert seen_by_a.isdisjoint(seen_by_b)
    events_a = await _sql(
        db_session, "SELECT id FROM store_activity_log WHERE store_id = :s", s=a["store_id"]
    )
    assert {str(e[0]) for e in events_a} <= seen_by_a


@pytest.mark.asyncio
@pytest.mark.real_plans
async def test_activite_reservee_a_business(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    r = await client.get("/api/v1/activity", headers=_bearer(ctx["access_token"]))
    assert r.status_code == 403
    assert r.json()["code"] == "PLAN_REQUIRED"
    assert r.json()["details"]["required_plan"] == "business"


@pytest.mark.asyncio
async def test_journal_immuable(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    cashier, _ = await _operator_token(client, db_session, ctx, "cashier")
    event = _event(ctx, "pin_locked", 3, cashier)
    assert (await _push_events(client, ctx["access_token"], event)).status_code == 200
    with pytest.raises(Exception, match="not allowed"):
        await _sql(
            db_session,
            "UPDATE store_activity_log SET details = '{}' WHERE id = :i RETURNING id",
            i=event["id"],
        )
