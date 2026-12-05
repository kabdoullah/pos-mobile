"""Auteur des opérations et points de contrôle (phase 6a de Business, §9).

- Enveloppe `author` : membre et appareil contrôlés après l'idempotence ;
  refus définitifs (`rejected`) en synchro, 403 sur les routes directes.
- Ancienne app sans enveloppe : `legacy` si la boutique n'a qu'un membre
  actif, sinon 426 UPGRADE_REQUIRED.
- La permission est exigée de l'expéditeur ET de l'auteur : l'enveloppe,
  déclarée par l'app, n'élargit jamais les droits de l'opérateur connecté.
- Points de contrôle : X-Device-Seq-Head / X-Roster-Version, X-Min-Next-Seq.
- Caissier : ses ventes du jour seulement.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from tests.test_devices import _bearer, _code, _refresh
from tests.test_member_pin import _owner_device
from tests.test_permissions import _member, _operator_token


def _author(ctx: dict[str, Any], seq: int, member_id: Any = None, **kw: Any) -> dict[str, Any]:
    return {
        "member_id": str(member_id or ctx["member_id"]),
        "device_id": str(kw.get("device_id") or ctx["device_id"]),
        "device_seq": seq,
        "auth_level": kw.get("auth_level", "server"),
    }


def _sale(author: dict[str, Any] | None = None, **kw: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": str(kw.get("sale_id") or uuid4()),
        "items": [
            {
                "id": str(uuid4()),
                "product_name_at_sale": "Pain",
                "unit_price_at_sale": "500.00",
                "quantity": 2,
                "line_total": "1000.00",
            }
        ],
        "total_amount": "1000.00",
        "payment_method": "cash",
        "created_at": kw.get("created_at", datetime.now(UTC)).isoformat(),
    }
    if author is not None:
        body["author"] = author
    return body


async def _push(
    client: AsyncClient, token: str, *sales: dict[str, Any], **headers: str
) -> Response:
    return await client.post(
        "/api/v1/sync/sales", json={"sales": list(sales)}, headers={**_bearer(token), **headers}
    )


def _result(r: Response) -> dict[str, Any]:
    assert r.status_code == 200, r.text
    result: dict[str, Any] = r.json()["results"][0]
    return result


async def _row(db: AsyncSession, sql: str, **params: Any) -> Any:
    await db.execute(text("RESET ROLE"))
    return (await db.execute(text(sql), params)).one()


@pytest.mark.asyncio
async def test_vente_avec_auteur(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    sale = _sale(_author(ctx, 7, auth_level="device"))

    result = _result(await _push(client, ctx["access_token"], sale))

    assert result["status"] == "created"
    row = await _row(
        db_session,
        "SELECT performed_by_member_id, device_id, device_seq, auth_level, attribution_status "
        "FROM sales WHERE id = :id",
        id=sale["id"],
    )
    assert tuple(row) == (UUID(ctx["member_id"]), UUID(ctx["device_id"]), 7, "device", "verified")
    got = await client.get(f"/api/v1/sales/{sale['id']}", headers=_bearer(ctx["access_token"]))
    assert got.json()["performed_by_member_id"] == ctx["member_id"]
    assert got.json()["attribution_status"] == "verified"


@pytest.mark.asyncio
async def test_ancienne_app_seul_membre_legacy(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    sale = _sale()

    assert _result(await _push(client, ctx["access_token"], sale))["status"] == "created"

    row = await _row(
        db_session,
        "SELECT performed_by_member_id, device_id, device_seq, auth_level, attribution_status "
        "FROM sales WHERE id = :id",
        id=sale["id"],
    )
    assert tuple(row) == (UUID(ctx["member_id"]), UUID(ctx["device_id"]), None, "legacy", "legacy")


@pytest.mark.asyncio
async def test_ancienne_app_plusieurs_membres_426(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    await _member(db_session, ctx["store_id"], "cashier")

    r = await _push(client, ctx["access_token"], _sale())
    direct = await client.post("/api/v1/sales", json=_sale(), headers=_bearer(ctx["access_token"]))

    assert (r.status_code, _code(r)) == (426, "UPGRADE_REQUIRED")
    assert (direct.status_code, _code(direct)) == (426, "UPGRADE_REQUIRED")


@pytest.mark.asyncio
async def test_refus_de_l_auteur(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    other = await _owner_device(client, db_session, "other@example.com")
    disabled = await _member(db_session, ctx["store_id"], "cashier")
    await db_session.execute(
        text(
            "UPDATE store_members SET is_active = false, disabled_at = now(), "
            "disabled_roster_version = 2, disabled_reason = 'manual' WHERE id = :m"
        ),
        {"m": disabled},
    )
    cases = {
        "device_mismatch": _author(ctx, 1, device_id=uuid4()),
        "member_not_in_store": _author(ctx, 2, member_id=other["member_id"]),
        "member_disabled": _author(ctx, 3, member_id=disabled),
    }

    r = await _push(client, ctx["access_token"], *(_sale(a) for a in cases.values()))

    assert r.status_code == 200, r.text
    got = [(res["status"], res["error_code"]) for res in r.json()["results"]]
    assert got == [("rejected", code) for code in cases]
    direct = await client.post(
        "/api/v1/sales", json=_sale(cases["device_mismatch"]), headers=_bearer(ctx["access_token"])
    )
    assert (direct.status_code, _code(direct)) == (403, "DEVICE_MISMATCH")


@pytest.mark.asyncio
async def test_appareil_d_un_autre_magasin_refuse(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    other = await _owner_device(client, db_session, "other@example.com")

    result = _result(
        await _push(
            client, ctx["access_token"], _sale(_author(ctx, 1, device_id=other["device_id"]))
        )
    )

    assert (result["status"], result["error_code"]) == ("rejected", "device_mismatch")


@pytest.mark.asyncio
async def test_renvoi_jamais_refuse(client: AsyncClient, db_session: AsyncSession) -> None:
    """Idempotence d'abord (§9.5) : le renvoi d'une vente enregistrée n'est pas refusé."""
    ctx = await _owner_device(client, db_session)
    sale = _sale(_author(ctx, 1))
    assert _result(await _push(client, ctx["access_token"], sale))["status"] == "created"

    sale["author"] = _author(ctx, 1, device_id=uuid4())
    assert _result(await _push(client, ctx["access_token"], sale))["status"] == "already_exists"


@pytest.mark.asyncio
async def test_permission_de_l_expediteur_et_de_l_auteur(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Un caissier ne fait pas de mouvement, même au nom du gérant ; l'auteur aussi est contrôlé."""
    ctx = await _owner_device(client, db_session)
    manager, _ = await _operator_token(client, db_session, ctx, "manager")
    cashier, cashier_token = await _operator_token(client, db_session, ctx, "cashier")
    headers = _bearer(cashier_token)
    opened = await client.post(
        "/api/v1/cash-sessions",
        json={
            "id": str(uuid4()),
            "device_id": str(uuid4()),
            "opening_amount": "10000",
            "opened_at": datetime.now(UTC).isoformat(),
            "author": _author(ctx, 1, member_id=cashier),
        },
        headers=headers,
    )
    assert opened.status_code == 201, opened.text
    assert opened.json()["opened_by_member_id"] == str(cashier)

    def movement(author_id: UUID, seq: int) -> dict[str, Any]:
        return {
            "id": str(uuid4()),
            "type": "cash_in",
            "reason": "other",
            "note": "Appoint",
            "amount": "500",
            "created_at": datetime.now(UTC).isoformat(),
            "author": _author(ctx, seq, member_id=author_id),
        }

    url = f"/api/v1/cash-sessions/{opened.json()['id']}/movements"
    device = _bearer(ctx["access_token"])
    forged = await client.post(url, json=movement(manager, 2), headers=headers)
    by_manager = await client.post(url, json=movement(manager, 3), headers=device)
    by_cashier = await client.post(url, json=movement(cashier, 5), headers=device)

    assert (forged.status_code, _code(forged)) == (403, "PERMISSION_DENIED")
    assert by_manager.status_code == 201, by_manager.text
    assert by_manager.json()["performed_by_member_id"] == str(manager)
    assert (by_cashier.status_code, _code(by_cashier)) == (403, "PERMISSION_DENIED")
    assert by_cashier.json()["details"] == {"permission": "cash.movement"}

    closed = await client.post(
        f"/api/v1/cash-sessions/{opened.json()['id']}/close",
        json={
            "counted_amount": "10500",
            "client_expected_amount": "10500",
            "closed_at": datetime.now(UTC).isoformat(),
            "author": _author(ctx, 4, member_id=cashier),
        },
        headers=headers,
    )
    assert closed.status_code == 200, closed.text
    assert closed.json()["session"]["closed_by_member_id"] == str(cashier)
    row = await _row(
        db_session,
        "SELECT open_device_seq, close_device_seq, attribution_status, close_attribution_status "
        "FROM cash_sessions WHERE id = :id",
        id=opened.json()["id"],
    )
    assert tuple(row) == (1, 4, "verified", "verified")


@pytest.mark.asyncio
async def test_retours_pousses_avec_le_jeton_d_appareil(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    manager, _ = await _operator_token(client, db_session, ctx, "manager")
    cashier, cashier_token = await _operator_token(client, db_session, ctx, "cashier")
    sale = _sale(_author(ctx, 1))
    assert _result(await _push(client, ctx["access_token"], sale))["status"] == "created"

    def sale_return(author_id: UUID, seq: int) -> dict[str, Any]:
        return {
            "id": str(uuid4()),
            "sale_id": sale["id"],
            "reason": "defective",
            "refund_method": "cash",
            "refund_amount": "500.00",
            "created_at": datetime.now(UTC).isoformat(),
            "items": [
                {
                    "id": str(uuid4()),
                    "sale_item_id": sale["items"][0]["id"],
                    "quantity": 1,
                    "condition": "damaged",
                    "refund_amount": "500.00",
                }
            ],
            "author": _author(ctx, seq, member_id=author_id),
        }

    by_cashier_session = await client.post(
        "/api/v1/sync/returns",
        json={"returns": [sale_return(manager, 2)]},
        headers=_bearer(cashier_token),
    )
    r = await client.post(
        "/api/v1/sync/returns",
        json={"returns": [sale_return(manager, 2), sale_return(cashier, 3)]},
        headers=_bearer(ctx["access_token"]),
    )

    assert (by_cashier_session.status_code, _code(by_cashier_session)) == (403, "PERMISSION_DENIED")
    assert r.status_code == 200, r.text
    got = [(res["status"], res["error_code"]) for res in r.json()["results"]]
    assert got == [("created", None), ("rejected", "permission_denied")]


@pytest.mark.asyncio
async def test_points_de_controle(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    token = ctx["access_token"]

    async def contact(head: int, roster: int) -> str:
        r = await client.get(
            "/api/v1/sync/changes",
            params={"since": datetime.now(UTC).isoformat()},
            headers={
                **_bearer(token),
                "X-Device-Seq-Head": str(head),
                "X-Roster-Version": str(roster),
            },
        )
        assert r.status_code == 200, r.text
        return r.headers["X-Min-Next-Seq"]

    assert await contact(5, 1) == "6"
    assert await contact(5, 1) == "6"  # rien n'a changé : pas de nouveau point
    assert await contact(7, 1) == "8"
    assert await contact(3, 2) == "8"  # last_seq_head ne redescend jamais

    await db_session.execute(text("RESET ROLE"))
    rows = (
        await db_session.execute(
            text("SELECT seq_head, roster_version FROM device_checkpoints WHERE device_id = :d"),
            {"d": ctx["device_id"]},
        )
    ).all()
    assert sorted(tuple(r) for r in rows) == [(3, 2), (5, 1), (7, 1)]

    refreshed = await _refresh(client, ctx["device_refresh"])
    assert refreshed.json()["min_next_seq"] == 8

    bad = await client.get(
        "/api/v1/sync/changes",
        params={"since": datetime.now(UTC).isoformat()},
        headers={**_bearer(token), "X-Device-Seq-Head": "-1"},
    )
    assert bad.status_code == 422


@pytest.mark.asyncio
async def test_points_de_controle_immuables_et_isoles(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    other = await _owner_device(client, db_session, "other@example.com")
    for c in (ctx, other):
        r = await _push(
            client,
            c["access_token"],
            _sale(),
            **{"X-Device-Seq-Head": "1", "X-Roster-Version": "1"},
        )
        assert r.status_code == 200, r.text

    await db_session.execute(text("SET LOCAL ROLE pos_app"))
    await db_session.execute(text(f"SET LOCAL app.current_store_id = '{ctx['store_id']}'"))
    visible = (
        await db_session.execute(text("SELECT DISTINCT store_id FROM device_checkpoints"))
    ).scalars()
    assert list(visible) == [ctx["store_id"]]
    with pytest.raises(Exception, match="not allowed"):
        async with db_session.begin_nested():
            await db_session.execute(text("UPDATE device_checkpoints SET seq_head = 0"))


@pytest.mark.asyncio
async def test_caissier_ne_voit_que_ses_ventes_du_jour(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    cashier, cashier_token = await _operator_token(client, db_session, ctx, "cashier")
    mine = _sale(_author(ctx, 1, member_id=cashier))
    yesterday = _sale(
        _author(ctx, 2, member_id=cashier), created_at=datetime.now(UTC) - timedelta(days=1)
    )
    owners = _sale(_author(ctx, 3))
    r = await _push(client, ctx["access_token"], mine, yesterday, owners)
    assert [res["status"] for res in r.json()["results"]] == ["created"] * 3
    headers = _bearer(cashier_token)

    listed = await client.get("/api/v1/sales", headers=headers)
    summary = await client.get("/api/v1/sales/today/summary", headers=headers)

    assert [s["id"] for s in listed.json()["items"]] == [mine["id"]]
    assert summary.json()["sales_count"] == 1
    assert (await client.get(f"/api/v1/sales/{mine['id']}", headers=headers)).status_code == 200
    for hidden in (owners, yesterday):
        assert (
            await client.get(f"/api/v1/sales/{hidden['id']}", headers=headers)
        ).status_code == 404
        receipt = await client.get(f"/api/v1/sales/{hidden['id']}/receipt", headers=headers)
        assert receipt.status_code == 404
    everything = await client.get("/api/v1/sales", headers=_bearer(ctx["access_token"]))
    assert len(everything.json()["items"]) == 3


@pytest.mark.asyncio
async def test_dernier_auteur_du_catalogue(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    manager, token = await _operator_token(client, db_session, ctx, "manager")

    created = await client.post(
        "/api/v1/products",
        json={"name": "Lait", "selling_price": "800"},
        headers=_bearer(token),
    )

    assert created.status_code == 201, created.text
    row = await _row(
        db_session,
        "SELECT updated_by_member_id FROM products WHERE id = :id",
        id=created.json()["id"],
    )
    assert row[0] == manager


@pytest.mark.asyncio
async def test_mouvement_de_stock_de_la_vente(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    cashier, _ = await _operator_token(client, db_session, ctx, "cashier")
    product = await client.post(
        "/api/v1/products",
        json={"name": "Riz", "selling_price": "500", "current_stock": 10},
        headers=_bearer(ctx["access_token"]),
    )
    assert product.status_code == 201, product.text
    sale = _sale(_author(ctx, 1, member_id=cashier))
    sale["items"][0]["product_id"] = product.json()["id"]

    assert _result(await _push(client, ctx["access_token"], sale))["status"] == "created"

    row = await _row(
        db_session,
        "SELECT m.performed_by_member_id, m.device_id, m.resulting_stock, p.current_stock "
        "FROM stock_movements m JOIN products p ON p.id = m.product_id WHERE m.sale_id = :id",
        id=sale["id"],
    )
    assert tuple(row) == (cashier, UUID(ctx["device_id"]), 8, 8)


@pytest.mark.asyncio
async def test_recu_au_nom_de_l_employe(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    cashier, _ = await _operator_token(client, db_session, ctx, "cashier")
    sale = _sale(_author(ctx, 1, member_id=cashier))
    assert _result(await _push(client, ctx["access_token"], sale))["status"] == "created"

    pdf = await client.get(
        f"/api/v1/sales/{sale['id']}/receipt", headers=_bearer(ctx["access_token"])
    )

    assert pdf.status_code == 200
    assert b"Vendeur" in pdf.content
    assert b"Cashier" in pdf.content
