"""Abonnements avec paiement Wave manuel (ADR-0017).

Formule gratuite par défaut, demande de paiement, validation et rejet par
l'admin, doublons, expiration, renouvellement, restrictions par formule et
isolation entre boutiques.
"""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.subscriptions.plans import PLANS, Plan, add_one_month
from tests.test_cash_register import _CASH_URL, _http_open, _movement_payload, _post_movement
from tests.test_images import _png
from tests.test_returns import _push_sale, _return_payload, _sale_payload, _setup
from tests.test_sync import _create_store, _create_user, _headers

pytestmark = pytest.mark.real_plans

_Admin = tuple[AsyncClient, dict[str, str]]
_URL = "/api/v1/subscriptions"
_ADMIN_URL = "/api/v1/admin"
_WAVE = "+2250700000001"
_SENDER = "+2250707070707"
_PNG = _png(4, 4)


async def _merchant(db: AsyncSession, email: str) -> tuple[UUID, UUID, dict[str, str]]:
    await db.execute(text("RESET ROLE"))
    user = await _create_user(db, email)
    store = await _create_store(db, user.id)
    await db.commit()
    return user.id, store.id, _headers(user.id, store.id)


async def _configure_wave(db: AsyncSession, phone: str | None = _WAVE) -> None:
    await db.execute(text("RESET ROLE"))
    await db.execute(
        text(
            "UPDATE subscription_settings "
            "SET wave_receiver_phone = :p, wave_receiver_name = 'Ma Caisse'"
        ),
        {"p": phone},
    )
    await db.commit()


async def _as_merchant(db: AsyncSession) -> None:
    """Retire le flag admin laissé par un appel précédent dans la transaction de test."""
    await db.execute(text("SET LOCAL app.is_platform_admin = 'off'"))


def _form(plan: str = "starter", amount: int = 2000, **extra: Any) -> dict[str, str]:
    data = {
        "plan": plan,
        "amount_fcfa": str(amount),
        "sender_phone": _SENDER,
        "paid_on": date.today().isoformat(),
    }
    data.update({k: str(v) for k, v in extra.items()})
    return data


async def _submit(client: AsyncClient, headers: dict[str, str], **kwargs: Any) -> Any:
    files = kwargs.pop("files", None)
    return await client.post(f"{_URL}/requests", data=_form(**kwargs), files=files, headers=headers)


async def _me(client: AsyncClient, headers: dict[str, str]) -> dict[str, Any]:
    response = await client.get(f"{_URL}/me", headers=headers)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def _insert_period(
    db: AsyncSession, store_id: UUID, plan: str, starts_at: datetime, expires_at: datetime
) -> None:
    """Période passée ou future insérée directement (superutilisateur)."""
    await db.execute(text("RESET ROLE"))
    request_id = uuid4()
    await db.execute(
        text(
            "INSERT INTO payment_requests (id, store_id, plan, amount_fcfa, sender_phone, "
            "paid_on, status, reviewed_at) VALUES (:id, :sid, :plan, 2000, :phone, "
            "current_date, 'approved', now())"
        ),
        {"id": request_id, "sid": store_id, "plan": plan, "phone": _SENDER},
    )
    await db.execute(
        text(
            "INSERT INTO subscriptions (id, store_id, plan, starts_at, expires_at, "
            "payment_request_id) VALUES (:id, :sid, :plan, :s, :e, :rid)"
        ),
        {
            "id": uuid4(),
            "sid": store_id,
            "plan": plan,
            "s": starts_at,
            "e": expires_at,
            "rid": request_id,
        },
    )
    await db.commit()


# ---------------------------------------------------------------------------
# Formule gratuite et catalogue
# ---------------------------------------------------------------------------


async def test_new_store_is_on_free_discovery_plan(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    _, _, headers = await _merchant(db_session, "sub-free@test.com")

    me = await _me(client, headers)

    assert me["plan"] == "discovery"
    assert me["status"] == "free"
    assert me["features"] == []
    assert me["history_days"] == 30
    assert me["expires_at"] is None


async def test_plans_expose_prices_and_configured_wave_number(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    _, _, headers = await _merchant(db_session, "sub-plans@test.com")
    await _configure_wave(db_session)

    body = (await client.get(f"{_URL}/plans", headers=headers)).json()

    assert [(p["plan"], p["price_fcfa"]) for p in body["plans"]] == [
        ("discovery", 0),
        ("starter", 2000),
        ("business", 4000),
    ]
    assert "returns" in body["plans"][1]["features"]
    assert body["payment"] == {
        "available": True,
        "wave_receiver_phone": _WAVE,
        "wave_receiver_name": "Ma Caisse",
    }


async def test_starter_highlights_announce_only_existing_features(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Dépenses et rapports restent dans les droits Starter sans être annoncés."""
    _, _, headers = await _merchant(db_session, "sub-highlights@test.com")

    body = (await client.get(f"{_URL}/plans", headers=headers)).json()
    starter = body["plans"][1]

    assert [p["price_fcfa"] for p in body["plans"]] == [0, 2000, 4000]
    assert starter["highlights"] == [
        "Tout Découverte",
        "Historique illimité",
        "Retours clients",
        "Entrées et sorties de caisse",
        "Billetterie et écarts de caisse",
    ]
    assert {"expenses", "sales_reports"} <= set(starter["features"])


async def test_business_highlights_announce_only_existing_features(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Rapports avancés et assistance prioritaire : dans les droits, pas annoncés."""
    _, _, headers = await _merchant(db_session, "sub-business-highlights@test.com")

    body = (await client.get(f"{_URL}/plans", headers=headers)).json()
    business = body["plans"][2]

    assert business["highlights"] == [
        "Tout Starter",
        "Gestion des employés",
        "Rôles et permissions",
        "Suivi des activités par employé",
    ]
    assert {"employees", "roles", "employee_activity"} <= set(business["features"])
    assert {"advanced_reports", "priority_support"} <= set(business["features"])


async def test_business_request_is_accepted(client: AsyncClient, db_session: AsyncSession) -> None:
    _, _, headers = await _merchant(db_session, "sub-business-on@test.com")
    await _configure_wave(db_session)

    response = await _submit(client, headers, plan="business", amount=4000)

    assert response.status_code == 201
    latest = (await _me(client, headers))["latest_request"]
    assert latest["plan"] == "business"
    assert latest["status"] == "pending"


async def test_plan_off_sale_is_hidden_and_refused(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`on_sale=False` reste utilisable pour retirer une formule de la vente."""
    monkeypatch.setitem(PLANS, Plan.business, replace(PLANS[Plan.business], on_sale=False))
    _, _, headers = await _merchant(db_session, "sub-business-off@test.com")
    await _configure_wave(db_session)

    plans = (await client.get(f"{_URL}/plans", headers=headers)).json()["plans"]
    assert [p["plan"] for p in plans] == ["discovery", "starter"]

    response = await _submit(client, headers, plan="business", amount=4000)

    assert response.status_code == 422
    assert response.json()["field"] == "plan"
    assert (await _me(client, headers))["latest_request"] is None


async def test_requires_authentication(client: AsyncClient) -> None:
    assert (await client.get(f"{_URL}/me")).status_code == 401


# ---------------------------------------------------------------------------
# Demande de paiement
# ---------------------------------------------------------------------------


async def test_create_request_marks_subscription_pending(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    _, _, headers = await _merchant(db_session, "sub-create@test.com")
    await _configure_wave(db_session)

    response = await _submit(
        client, headers, wave_reference="T_ABC123", files={"proof": ("p.png", _PNG, "image/png")}
    )

    assert response.status_code == 201, response.text
    created = response.json()
    assert created["status"] == "pending"
    assert created["amount_fcfa"] == 2000
    assert created["has_proof"] is True
    me = await _me(client, headers)
    assert (me["status"], me["plan"]) == ("pending", "discovery")
    proof = await client.get(f"{_URL}/requests/{created['id']}/proof", headers=headers)
    assert proof.status_code == 200
    assert proof.headers["content-type"] == "image/webp"


async def test_request_refused_while_wave_number_not_configured(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    _, _, headers = await _merchant(db_session, "sub-unconfigured@test.com")
    await _configure_wave(db_session, None)

    response = await _submit(client, headers)

    assert response.status_code == 409
    assert response.json()["code"] == "SUBSCRIPTIONS_UNAVAILABLE"


async def test_amount_must_match_server_price(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    _, _, headers = await _merchant(db_session, "sub-amount@test.com")
    await _configure_wave(db_session)

    response = await _submit(client, headers, plan="starter", amount=4000)

    assert response.status_code == 422
    assert response.json()["field"] == "amount_fcfa"


async def test_free_plan_cannot_be_requested(client: AsyncClient, db_session: AsyncSession) -> None:
    _, _, headers = await _merchant(db_session, "sub-freeplan@test.com")
    await _configure_wave(db_session)

    response = await _submit(client, headers, plan="discovery", amount=1)

    assert response.status_code == 422


async def test_only_one_pending_request_per_store(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    _, _, headers = await _merchant(db_session, "sub-onepending@test.com")
    await _configure_wave(db_session)
    assert (await _submit(client, headers)).status_code == 201

    response = await _submit(client, headers)

    assert response.status_code == 409
    assert response.json()["code"] == "PAYMENT_REQUEST_PENDING"


async def test_wave_reference_cannot_be_reused_by_another_store(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    _, _, headers_a = await _merchant(db_session, "sub-dup-a@test.com")
    _, _, headers_b = await _merchant(db_session, "sub-dup-b@test.com")
    await _configure_wave(db_session)
    assert (await _submit(client, headers_a, wave_reference="T_DUP1")).status_code == 201

    response = await _submit(client, headers_b, wave_reference="t_dup1")

    assert response.status_code == 409
    assert response.json()["code"] == "WAVE_REFERENCE_ALREADY_USED"


async def test_future_payment_date_is_rejected(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    _, _, headers = await _merchant(db_session, "sub-future@test.com")
    await _configure_wave(db_session)
    data = _form()
    data["paid_on"] = (date.today() + timedelta(days=5)).isoformat()

    response = await client.post(f"{_URL}/requests", data=data, headers=headers)

    assert response.status_code == 422


# ---------------------------------------------------------------------------
# Validation et rejet par l'admin
# ---------------------------------------------------------------------------


async def test_admin_approval_activates_plan_for_one_month_and_is_audited(
    admin_client: _Admin, db_session: AsyncSession
) -> None:
    client, admin_headers = admin_client
    _, store_id, headers = await _merchant(db_session, "sub-approve@test.com")
    await _configure_wave(db_session)
    request_id = (await _submit(client, headers, wave_reference="T_OK1")).json()["id"]

    pending = (await client.get(f"{_ADMIN_URL}/payment-requests", headers=admin_headers)).json()
    assert [i["id"] for i in pending["items"]] == [request_id]
    assert pending["items"][0]["store_name"] == "Ma boutique"

    response = await client.post(
        f"{_ADMIN_URL}/payment-requests/{request_id}/approve", headers=admin_headers
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "approved"

    await _as_merchant(db_session)
    me = await _me(client, headers)
    assert (me["status"], me["plan"]) == ("active", "starter")
    starts = datetime.fromisoformat(me["starts_at"])
    assert datetime.fromisoformat(me["expires_at"]) == add_one_month(starts)
    assert me["history_days"] is None
    assert me["latest_request"]["status"] == "approved"

    audit = (await client.get(f"{_ADMIN_URL}/audit-log", headers=admin_headers)).json()
    entry = audit["items"][0]
    assert (entry["action"], entry["store_id"]) == ("payment_approved", str(store_id))


async def test_request_cannot_be_reviewed_twice(
    admin_client: _Admin, db_session: AsyncSession
) -> None:
    client, admin_headers = admin_client
    _, _, headers = await _merchant(db_session, "sub-twice@test.com")
    await _configure_wave(db_session)
    request_id = (await _submit(client, headers)).json()["id"]
    url = f"{_ADMIN_URL}/payment-requests/{request_id}"
    assert (await client.post(f"{url}/approve", headers=admin_headers)).status_code == 200

    again = await client.post(f"{url}/approve", headers=admin_headers)
    reject = await client.post(f"{url}/reject", json={"reason": "Trop tard"}, headers=admin_headers)

    assert again.status_code == 409
    assert again.json()["code"] == "PAYMENT_REQUEST_ALREADY_REVIEWED"
    assert reject.status_code == 409
    await _as_merchant(db_session)
    history = (await client.get(f"{_URL}/me/history", headers=headers)).json()
    assert len(history["periods"]) == 1


async def test_rejection_keeps_free_plan_and_allows_new_request(
    admin_client: _Admin, db_session: AsyncSession
) -> None:
    client, admin_headers = admin_client
    _, _, headers = await _merchant(db_session, "sub-reject@test.com")
    await _configure_wave(db_session)
    request_id = (await _submit(client, headers, wave_reference="T_TYPO")).json()["id"]

    response = await client.post(
        f"{_ADMIN_URL}/payment-requests/{request_id}/reject",
        json={"reason": "Paiement introuvable"},
        headers=admin_headers,
    )
    assert response.status_code == 200

    await _as_merchant(db_session)
    me = await _me(client, headers)
    assert (me["status"], me["plan"]) == ("rejected", "discovery")
    assert me["latest_request"]["rejection_reason"] == "Paiement introuvable"
    # Une référence rejetée (faute de frappe) peut être soumise à nouveau.
    retry = await _submit(client, headers, wave_reference="T_TYPO")
    assert retry.status_code == 201, retry.text


async def test_merchant_token_cannot_call_admin_routes(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    _, _, headers = await _merchant(db_session, "sub-notadmin@test.com")

    response = await client.post(
        f"{_ADMIN_URL}/payment-requests/{uuid4()}/approve", headers=headers
    )

    assert response.status_code == 401


async def test_admin_updates_wave_settings_and_it_is_audited(
    admin_client: _Admin, db_session: AsyncSession
) -> None:
    client, admin_headers = admin_client
    _, _, headers = await _merchant(db_session, "sub-settings@test.com")

    response = await client.put(
        f"{_ADMIN_URL}/subscription-settings",
        json={"wave_receiver_phone": "+2250102030405", "wave_receiver_name": "KAC Services"},
        headers=admin_headers,
    )

    assert response.status_code == 200, response.text
    await _as_merchant(db_session)
    payment = (await client.get(f"{_URL}/plans", headers=headers)).json()["payment"]
    assert payment["wave_receiver_phone"] == "+2250102030405"
    audit = (await client.get(f"{_ADMIN_URL}/audit-log", headers=admin_headers)).json()
    assert audit["items"][0]["action"] == "subscription_settings_updated"


async def test_admin_rejects_invalid_wave_number(admin_client: _Admin) -> None:
    client, admin_headers = admin_client

    response = await client.put(
        f"{_ADMIN_URL}/subscription-settings",
        json={"wave_receiver_phone": "0700000000"},
        headers=admin_headers,
    )

    assert response.status_code == 422


# ---------------------------------------------------------------------------
# Expiration, renouvellement, changement de formule
# ---------------------------------------------------------------------------


async def test_expired_subscription_falls_back_to_discovery_without_data_loss(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    _, store_id, headers = await _merchant(db_session, "sub-expired@test.com")
    now = datetime.now(UTC)
    await _insert_period(
        db_session, store_id, "starter", now - timedelta(days=40), now - timedelta(days=9)
    )

    me = await _me(client, headers)

    assert (me["status"], me["plan"]) == ("expired", "discovery")
    history = (await client.get(f"{_URL}/me/history", headers=headers)).json()
    assert len(history["periods"]) == 1


async def test_early_renewal_starts_after_current_period(
    admin_client: _Admin, db_session: AsyncSession
) -> None:
    client, admin_headers = admin_client
    _, store_id, headers = await _merchant(db_session, "sub-renew@test.com")
    await _configure_wave(db_session)
    now = datetime.now(UTC)
    current_end = now + timedelta(days=10)
    await _insert_period(db_session, store_id, "starter", now - timedelta(days=20), current_end)
    request_id = (await _submit(client, headers)).json()["id"]

    await client.post(f"{_ADMIN_URL}/payment-requests/{request_id}/approve", headers=admin_headers)

    await _as_merchant(db_session)
    me = await _me(client, headers)
    assert datetime.fromisoformat(me["expires_at"]) == current_end
    assert datetime.fromisoformat(me["paid_until"]) == add_one_month(current_end)


async def test_pending_business_request_can_be_approved(
    admin_client: _Admin, db_session: AsyncSession
) -> None:
    """Passage de Starter à Business par validation d'une demande."""
    client, admin_headers = admin_client
    _, store_id, headers = await _merchant(db_session, "sub-upgrade@test.com")
    await _configure_wave(db_session)
    now = datetime.now(UTC)
    await _insert_period(
        db_session, store_id, "starter", now - timedelta(days=5), now + timedelta(days=25)
    )
    request_id = uuid4()
    await db_session.execute(
        text(
            "INSERT INTO payment_requests (id, store_id, plan, amount_fcfa, sender_phone, "
            "paid_on, status) VALUES (:id, :sid, 'business', 4000, :phone, current_date, "
            "'pending')"
        ),
        {"id": request_id, "sid": store_id, "phone": _SENDER},
    )
    await db_session.commit()

    await client.post(f"{_ADMIN_URL}/payment-requests/{request_id}/approve", headers=admin_headers)

    await _as_merchant(db_session)
    me = await _me(client, headers)
    assert me["plan"] == "business"
    assert "employees" in me["features"]


def test_add_one_month_clamps_to_last_day() -> None:
    assert add_one_month(datetime(2026, 1, 31, tzinfo=UTC)) == datetime(2026, 2, 28, tzinfo=UTC)
    assert add_one_month(datetime(2026, 12, 15, tzinfo=UTC)) == datetime(2027, 1, 15, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Restrictions par formule (contrôle serveur)
# ---------------------------------------------------------------------------


async def test_free_plan_cannot_record_cash_movement(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    _, _, headers = await _merchant(db_session, "sub-cashmove@test.com")
    session_id = await _http_open(client, headers)

    response = await _post_movement(client, headers, session_id, _movement_payload())

    assert response.status_code == 403
    body = response.json()
    assert body["code"] == "PLAN_REQUIRED"
    assert body["details"] == {"feature": "cash_movements", "required_plan": "starter"}


async def test_free_plan_can_open_cash_without_count_but_not_with_billetterie(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    _, _, headers = await _merchant(db_session, "sub-cashcount@test.com")
    payload = {
        "id": str(uuid4()),
        "device_id": str(uuid4()),
        "opening_amount": "10000",
        "opened_at": datetime.now(UTC).isoformat(),
        "opening_count": [{"denomination_type": "bill", "denomination": 10000, "quantity": 1}],
    }

    response = await client.post(_CASH_URL, json=payload, headers=headers)

    assert response.status_code == 403
    assert response.json()["details"]["feature"] == "cash_count"


async def test_starter_plan_can_record_cash_movement(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    _, store_id, headers = await _merchant(db_session, "sub-cashmove-ok@test.com")
    now = datetime.now(UTC)
    await _insert_period(
        db_session, store_id, "starter", now - timedelta(days=1), now + timedelta(days=29)
    )
    session_id = await _http_open(client, headers)

    response = await _post_movement(client, headers, session_id, _movement_payload(type_="cash_in"))

    assert response.status_code == 201, response.text


async def test_return_synced_on_free_plan_is_rejected(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    user, store, product = await _setup(db_session, "sub-return@test.com")
    await db_session.commit()
    headers = _headers(user.id, store.id)
    line = uuid4()
    sale = _sale_payload([{"id": line, "product_id": product.id, "price": "1000", "quantity": 1}])
    await _push_sale(client, headers, sale)

    response = await client.post(
        "/api/v1/sync/returns",
        json={"returns": [_return_payload(sale["id"], [(line, 1, "resellable", "1000")])]},
        headers=headers,
    )

    result = response.json()["results"][0]
    assert (result["status"], result["error_code"]) == ("rejected", "plan_required")


async def test_return_created_offline_while_subscribed_is_accepted_after_expiry(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    user, store, product = await _setup(db_session, "sub-return-offline@test.com")
    await db_session.commit()
    now = datetime.now(UTC)
    await _insert_period(
        db_session, store.id, "starter", now - timedelta(days=31), now - timedelta(hours=1)
    )
    headers = _headers(user.id, store.id)
    line = uuid4()
    sale = _sale_payload([{"id": line, "product_id": product.id, "price": "1000", "quantity": 1}])
    sale["created_at"] = (now - timedelta(hours=3)).isoformat()
    await _push_sale(client, headers, sale)
    payload = _return_payload(sale["id"], [(line, 1, "resellable", "1000")])
    payload["created_at"] = (now - timedelta(hours=2)).isoformat()

    response = await client.post(
        "/api/v1/sync/returns", json={"returns": [payload]}, headers=headers
    )

    assert response.json()["results"][0]["status"] == "created", response.text


async def test_operation_backdated_beyond_grace_uses_current_plan(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    user, store, product = await _setup(db_session, "sub-return-backdated@test.com")
    await db_session.commit()
    now = datetime.now(UTC)
    # Ancienne période payée, terminée depuis longtemps.
    await _insert_period(
        db_session, store.id, "starter", now - timedelta(days=90), now - timedelta(days=60)
    )
    headers = _headers(user.id, store.id)
    line = uuid4()
    sale = _sale_payload([{"id": line, "product_id": product.id, "price": "1000", "quantity": 1}])
    await _push_sale(client, headers, sale)
    payload = _return_payload(sale["id"], [(line, 1, "resellable", "1000")])
    payload["created_at"] = (now - timedelta(days=75)).isoformat()

    response = await client.post(
        "/api/v1/sync/returns", json={"returns": [payload]}, headers=headers
    )

    assert response.json()["results"][0]["error_code"] == "plan_required"


async def test_free_plan_sales_history_is_limited_to_30_days(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    user, store, product = await _setup(db_session, "sub-history@test.com")
    await db_session.commit()
    headers = _headers(user.id, store.id)
    old = _sale_payload([{"id": uuid4(), "product_id": product.id, "price": "500", "quantity": 1}])
    old["created_at"] = (datetime.now(UTC) - timedelta(days=45)).isoformat()
    recent = _sale_payload(
        [{"id": uuid4(), "product_id": product.id, "price": "500", "quantity": 1}]
    )
    await _push_sale(client, headers, old)
    await _push_sale(client, headers, recent)

    items = (await client.get("/api/v1/sales", headers=headers)).json()["items"]

    assert [i["id"] for i in items] == [recent["id"]]


# ---------------------------------------------------------------------------
# Isolation (RLS)
# ---------------------------------------------------------------------------


async def test_store_cannot_see_other_store_requests_or_proof(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    _, _, headers_a = await _merchant(db_session, "sub-iso-a@test.com")
    _, _, headers_b = await _merchant(db_session, "sub-iso-b@test.com")
    await _configure_wave(db_session)
    request_id = (
        await _submit(client, headers_a, files={"proof": ("p.png", _PNG, "image/png")})
    ).json()["id"]

    proof = await client.get(f"{_URL}/requests/{request_id}/proof", headers=headers_b)
    history = (await client.get(f"{_URL}/me/history", headers=headers_b)).json()
    me = await _me(client, headers_b)

    assert proof.status_code == 404
    assert history["requests"] == []
    assert me["latest_request"] is None


async def test_merchant_role_cannot_insert_subscription(db_session: AsyncSession) -> None:
    await db_session.execute(text("RESET ROLE"))
    user = await _create_user(db_session, "sub-rls-insert@test.com")
    store = await _create_store(db_session, user.id)
    await db_session.commit()
    await db_session.execute(text("SET LOCAL ROLE pos_app"))
    await db_session.execute(text(f"SET LOCAL app.current_store_id = '{store.id}'"))

    with pytest.raises(DBAPIError):
        await db_session.execute(
            text(
                "INSERT INTO subscriptions (id, store_id, plan, starts_at, expires_at, "
                "payment_request_id) VALUES (:id, :sid, 'business', now(), "
                "now() + interval '1 month', :rid)"
            ),
            {"id": uuid4(), "sid": store.id, "rid": uuid4()},
        )
    await db_session.rollback()


async def test_merchant_role_cannot_change_wave_settings(db_session: AsyncSession) -> None:
    await db_session.execute(text("SET LOCAL ROLE pos_app"))

    result = await db_session.execute(
        text("UPDATE subscription_settings SET wave_receiver_phone = '+2250999999999'")
    )

    assert result.rowcount == 0  # type: ignore[attr-defined]
    await db_session.rollback()


# ---------------------------------------------------------------------------
# Backoffice : abonnement d'une boutique et indicateurs
# ---------------------------------------------------------------------------


async def test_admin_store_detail_shows_subscription_and_requests(
    admin_client: _Admin, db_session: AsyncSession
) -> None:
    client, admin_headers = admin_client
    _, store_id, headers = await _merchant(db_session, "sub-detail@test.com")
    await _configure_wave(db_session)
    url = f"{_ADMIN_URL}/stores/{store_id}"

    free = (await client.get(url, headers=admin_headers)).json()["subscription"]
    assert (free["plan"], free["status"], free["requests"]) == ("discovery", "free", [])

    await _as_merchant(db_session)
    request_id = (await _submit(client, headers, wave_reference="T_DET1")).json()["id"]
    await client.post(f"{_ADMIN_URL}/payment-requests/{request_id}/approve", headers=admin_headers)

    active = (await client.get(url, headers=admin_headers)).json()["subscription"]
    assert (active["plan"], active["status"]) == ("starter", "active")
    assert active["expires_at"] is not None
    assert [(r["id"], r["status"]) for r in active["requests"]] == [(request_id, "approved")]


async def test_admin_metrics_count_paying_stores_by_best_plan_and_revenue(
    admin_client: _Admin, db_session: AsyncSession
) -> None:
    client, admin_headers = admin_client
    now = datetime.now(UTC)
    _, starter, _ = await _merchant(db_session, "m-starter@test.com")
    _, business, _ = await _merchant(db_session, "m-business@test.com")
    _, expired, _ = await _merchant(db_session, "m-expired@test.com")
    _, _, pending_headers = await _merchant(db_session, "m-pending@test.com")
    await _insert_period(
        db_session, starter, "starter", now - timedelta(days=1), now + timedelta(days=20)
    )
    await _insert_period(
        db_session, business, "starter", now - timedelta(days=2), now + timedelta(days=5)
    )
    await _insert_period(
        db_session, business, "business", now - timedelta(days=1), now + timedelta(days=29)
    )
    await _insert_period(
        db_session, expired, "starter", now - timedelta(days=40), now - timedelta(days=9)
    )
    await _configure_wave(db_session)
    await _submit(client, pending_headers, wave_reference="T_MET1")

    response = await client.get(f"{_ADMIN_URL}/metrics", headers=admin_headers)

    assert response.status_code == 200, response.text
    # 4 paiements validés à 2000 FCFA (reviewed_at = now() pour les périodes insérées).
    assert response.json()["subscriptions"] == {
        "stores_starter": 1,
        "stores_business": 1,
        "payments_pending": 1,
        "payments_approved_30d": 4,
        "revenue_30d_fcfa": 8000,
    }


# ---------------------------------------------------------------------------
# Paiement reçu sans demande du commerçant, saisi au backoffice
# ---------------------------------------------------------------------------


def _received(**extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": str(uuid4()),
        "plan": "starter",
        "amount_fcfa": 2000,
        "sender_phone": _SENDER,
        "paid_on": datetime.now(UTC).date().isoformat(),
    }
    data.update(extra)
    return data


async def _record(
    admin_client: _Admin, store_id: UUID, payload: dict[str, Any] | None = None
) -> Any:
    client, admin_headers = admin_client
    return await client.post(
        f"{_ADMIN_URL}/stores/{store_id}/payments",
        json=payload or _received(),
        headers=admin_headers,
    )


async def test_pending_request_without_proof_can_be_approved(
    admin_client: _Admin, db_session: AsyncSession
) -> None:
    client, admin_headers = admin_client
    _, _, headers = await _merchant(db_session, "sub-noproof@test.com")
    await _configure_wave(db_session)
    request = (await _submit(client, headers)).json()
    assert request["has_proof"] is False

    response = await client.post(
        f"{_ADMIN_URL}/payment-requests/{request['id']}/approve", headers=admin_headers
    )

    assert response.status_code == 200, response.text


async def test_admin_records_received_payment_and_activates_plan(
    admin_client: _Admin, db_session: AsyncSession
) -> None:
    client, admin_headers = admin_client
    _, store_id, headers = await _merchant(db_session, "sub-record@test.com")
    payload = _received(wave_reference=" T_REC1 ", note="Dépôt vu sur Wave")

    response = await _record(admin_client, store_id, payload)

    assert response.status_code == 201, response.text
    body = response.json()
    assert (body["id"], body["status"], body["has_proof"]) == (payload["id"], "approved", False)
    assert (body["amount_fcfa"], body["wave_reference"]) == (2000, "T_REC1")
    assert (body["store_id"], body["store_name"]) == (str(store_id), "Ma boutique")
    audit = (await client.get(f"{_ADMIN_URL}/audit-log", headers=admin_headers)).json()
    entry = audit["items"][0]
    assert (entry["action"], entry["store_id"]) == ("payment_approved", str(store_id))
    assert "saisi au backoffice" in entry["reason"]
    assert "Dépôt vu sur Wave" in entry["reason"]

    await _as_merchant(db_session)
    me = await _me(client, headers)
    assert (me["status"], me["plan"]) == ("active", "starter")
    starts = datetime.fromisoformat(me["starts_at"])
    assert datetime.fromisoformat(me["expires_at"]) == add_one_month(starts)


async def test_replayed_received_payment_activates_a_single_month(
    admin_client: _Admin, db_session: AsyncSession
) -> None:
    client, admin_headers = admin_client
    _, store_id, headers = await _merchant(db_session, "sub-record-replay@test.com")
    payload = _received()

    first = await _record(admin_client, store_id, payload)
    again = await _record(admin_client, store_id, payload)
    changed = await _record(admin_client, store_id, {**payload, "wave_reference": "T_OTHER"})

    assert (first.status_code, again.status_code) == (201, 201), again.text
    assert again.json()["id"] == payload["id"]
    assert changed.status_code == 409
    assert changed.json()["code"] == "PAYMENT_ALREADY_RECORDED"
    audit = (await client.get(f"{_ADMIN_URL}/audit-log", headers=admin_headers)).json()
    assert [e["action"] for e in audit["items"]].count("payment_approved") == 1
    await _as_merchant(db_session)
    history = (await client.get(f"{_URL}/me/history", headers=headers)).json()
    assert len(history["periods"]) == 1


async def test_received_payment_id_cannot_be_reused_for_another_store(
    admin_client: _Admin, db_session: AsyncSession
) -> None:
    _, store_a, _ = await _merchant(db_session, "sub-record-a@test.com")
    _, store_b, _ = await _merchant(db_session, "sub-record-b@test.com")
    payload = _received()
    assert (await _record(admin_client, store_a, payload)).status_code == 201

    response = await _record(admin_client, store_b, payload)

    assert response.status_code == 409
    assert response.json()["code"] == "PAYMENT_ALREADY_RECORDED"


async def test_received_payment_is_refused_while_a_request_is_pending(
    admin_client: _Admin, db_session: AsyncSession
) -> None:
    client, _ = admin_client
    _, store_id, headers = await _merchant(db_session, "sub-record-pending@test.com")
    await _configure_wave(db_session)
    assert (await _submit(client, headers)).status_code == 201

    response = await _record(admin_client, store_id)

    assert response.status_code == 409
    assert response.json()["code"] == "PAYMENT_REQUEST_PENDING"


async def test_received_payment_refuses_a_wave_reference_already_used(
    admin_client: _Admin, db_session: AsyncSession
) -> None:
    _, store_a, _ = await _merchant(db_session, "sub-record-ref-a@test.com")
    _, store_b, _ = await _merchant(db_session, "sub-record-ref-b@test.com")
    first = await _record(admin_client, store_a, _received(wave_reference="T_DUP"))
    assert first.status_code == 201, first.text

    response = await _record(admin_client, store_b, _received(wave_reference="t_dup"))

    assert response.status_code == 409
    assert response.json()["code"] == "WAVE_REFERENCE_ALREADY_USED"


async def test_received_payment_extends_the_period_already_paid(
    admin_client: _Admin, db_session: AsyncSession
) -> None:
    client, _ = admin_client
    _, store_id, headers = await _merchant(db_session, "sub-record-renew@test.com")
    assert (await _record(admin_client, store_id)).status_code == 201
    assert (await _record(admin_client, store_id)).status_code == 201

    await _as_merchant(db_session)
    periods = (await client.get(f"{_URL}/me/history", headers=headers)).json()["periods"]

    assert len(periods) == 2
    assert periods[0]["starts_at"] == periods[1]["expires_at"]


@pytest.mark.parametrize(
    "change",
    [
        {"amount_fcfa": 1500},
        {"plan": "business"},
        {"plan": "discovery"},
        {"sender_phone": "0707070707"},
        {"paid_on": (date.today() + timedelta(days=5)).isoformat()},
    ],
)
async def test_invalid_received_payment_is_refused(
    admin_client: _Admin, db_session: AsyncSession, change: dict[str, Any]
) -> None:
    _, store_id, _ = await _merchant(db_session, "sub-record-invalid@test.com")

    response = await _record(admin_client, store_id, _received(**change))

    assert response.status_code == 422, response.text


async def test_received_payment_for_unknown_store_is_not_found(admin_client: _Admin) -> None:
    response = await _record(admin_client, uuid4())

    assert response.status_code == 404


async def test_merchant_cannot_record_a_received_payment(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    _, store_id, headers = await _merchant(db_session, "sub-record-merchant@test.com")

    response = await client.post(
        f"{_ADMIN_URL}/stores/{store_id}/payments", json=_received(), headers=headers
    )

    assert response.status_code == 401
