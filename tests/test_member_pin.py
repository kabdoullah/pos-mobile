"""PIN des membres et sessions d'opérateur (phase 4 de Business, ADR-0020).

Règles de robustesse, hachage poivré, barème persistant, premier PIN du
propriétaire, activation par code, changement et réinitialisation, limite de
12 h d'une session d'opérateur. Les requêtes HTTP jouent sous pos_app.
"""

import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.core.config import settings
from app.core.dependencies import step_up_valid
from app.core.security import (
    create_operator_token,
    create_step_up_token,
    decode_token,
    hash_pin,
    verify_pin,
)
from app.modules.members.pin_policy import PinWeakness, pin_weakness
from tests.test_devices import _bearer, _code, _device, _login, _owner, _sql, _step_up
from tests.test_session_revocation import _protected_routes

_PIN = "482915"
_OTHER_PIN = "731604"
_TODAY = date(2026, 12, 4)


# --- Règles de robustesse (§6.4) -----------------------------------------------------


@pytest.mark.parametrize(
    ("pin", "reason"),
    [
        ("000000", PinWeakness.REPEATED),
        ("777777", PinWeakness.REPEATED),
        ("012345", PinWeakness.SEQUENCE),
        ("456789", PinWeakness.SEQUENCE),
        ("987654", PinWeakness.SEQUENCE),
        ("121212", PinWeakness.PATTERN),
        ("123123", PinWeakness.PATTERN),
        ("112233", PinWeakness.PATTERN),
        ("123321", PinWeakness.PATTERN),
        ("159753", PinWeakness.COMMON),
        ("147258", PinWeakness.COMMON),
        ("041226", PinWeakness.PREDICTABLE_DATE),  # JJMMAA, aujourd'hui
        ("261204", PinWeakness.PREDICTABLE_DATE),  # AAMMJJ
        ("120426", PinWeakness.PREDICTABLE_DATE),  # MMJJAA
        ("150325", PinWeakness.PREDICTABLE_DATE),  # année précédente
        ("010190", PinWeakness.PREDICTABLE_DATE),  # 1er janvier, toute année
        ("311299", PinWeakness.PREDICTABLE_DATE),  # 31 décembre
    ],
)
def test_pin_refuse(pin: str, reason: PinWeakness) -> None:
    assert pin_weakness(pin, _TODAY) is reason


@pytest.mark.parametrize("pin", [_PIN, _OTHER_PIN, "150390", "230787", "904173"])
def test_pin_accepte_y_compris_une_date_de_naissance(pin: str) -> None:
    assert pin_weakness(pin, _TODAY) is None


def test_part_refusee_raisonnable() -> None:
    refused = sum(pin_weakness(f"{n:06d}", _TODAY) is not None for n in range(10**6))
    assert refused < 10_000  # environ 0,6 % (§6.4)


# --- Hachage (TD-2) -------------------------------------------------------------------


def test_hash_poivre_et_propre_au_membre(monkeypatch: pytest.MonkeyPatch) -> None:
    a, b = UUID(int=1), UUID(int=2)
    stored = hash_pin(a, _PIN)

    assert verify_pin(a, _PIN, stored)
    assert not verify_pin(b, _PIN, stored)
    assert hash_pin(b, _PIN) != stored
    monkeypatch.setattr(settings, "pin_pepper", SecretStr("x" * 40))
    assert not verify_pin(a, _PIN, stored)


# --- Outils -----------------------------------------------------------------------------


async def _owner_device(
    client: AsyncClient, db: AsyncSession, email: str = "owner@example.com"
) -> dict[str, Any]:
    await db.execute(text("RESET ROLE"))
    user, store_id = await _owner(db, email)
    body = (await _login(client, user, _device())).json()
    return {**body, "store_id": store_id, "user": user}


async def _initialize(client: AsyncClient, ctx: dict[str, Any], pin: str = _PIN) -> Response:
    return await client.post(
        "/api/v1/members/me/pin/initialize",
        json={"pin": pin},
        headers=await _step_up(client, ctx["access_token"]),
    )


async def _operator(client: AsyncClient, ctx: dict[str, Any], member_id: Any, pin: str) -> Response:
    return await client.post(
        "/api/v1/auth/operator",
        json={"member_id": str(member_id), "pin": pin},
        headers=_bearer(ctx["access_token"]),
    )


async def _cashier(db: AsyncSession, store_id: UUID, name: str = "Koffi") -> UUID:
    await db.execute(text("RESET ROLE"))
    member_id: UUID = (
        await db.execute(
            text(
                "INSERT INTO store_members (store_id, display_name, role, roster_version) "
                "VALUES (:s, :n, 'cashier', 1) RETURNING id"
            ),
            {"s": store_id, "n": name},
        )
    ).scalar_one()
    return member_id


# --- Premier PIN du propriétaire (§20.9) ----------------------------------------------------


@pytest.mark.asyncio
async def test_initialisation_du_pin_proprietaire(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    me = await client.get("/api/v1/members/me", headers=_bearer(ctx["access_token"]))
    assert me.json()["pin_set"] is False

    without = await client.post(
        "/api/v1/members/me/pin/initialize",
        json={"pin": _PIN},
        headers=_bearer(ctx["access_token"]),
    )
    weak = await _initialize(client, ctx, "123456")
    done = await _initialize(client, ctx)
    again = await _initialize(client, ctx, _OTHER_PIN)

    assert _code(without) == "STEP_UP_REQUIRED"
    assert weak.status_code == 422
    assert _code(weak) == "PIN_TOO_WEAK"
    assert weak.json()["details"] == {"reason": "sequence"}
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["member"]["pin_set"] is True
    assert body["member"]["role"] == "owner"
    assert body["member"]["credential_version"] == 2
    claims = decode_token(body["access_token"])
    assert claims is not None
    assert claims["alv"] == "server"
    assert claims["mid"] == ctx["member_id"]
    assert claims["dev"] == ctx["device_id"]
    assert claims["cv"] == 2
    assert {"osid", "osat"} <= claims.keys()
    assert _code(again) == "PIN_ALREADY_SET"
    events = {r[0] for r in await _sql(db_session, "SELECT event_type FROM store_activity_log")}
    assert "owner_pin_initialized" in events


@pytest.mark.asyncio
async def test_routes_pin_exigent_un_appareil(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    user, _ = await _owner(db_session)
    legacy = (await _login(client, user, None)).json()["access_token"]

    r = await client.post(
        "/api/v1/auth/operator",
        json={"member_id": str(UUID(int=1)), "pin": _PIN},
        headers=_bearer(legacy),
    )

    assert r.status_code == 422


# --- Session d'opérateur et barème (§6.5) ---------------------------------------------------


@pytest.mark.asyncio
async def test_session_d_operateur(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    await _initialize(client, ctx)

    ok = await _operator(client, ctx, ctx["member_id"], _PIN)

    assert ok.status_code == 200, ok.text
    token = ok.json()["access_token"]
    assert ok.json()["expires_in"] == 900
    assert (await client.get("/api/v1/stores/me", headers=_bearer(token))).status_code == 200


@pytest.mark.asyncio
async def test_membre_inconnu_sans_pin_ou_d_une_autre_boutique(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    other = await _owner_device(client, db_session, "other@example.com")
    cashier = await _cashier(db_session, ctx["store_id"])

    unknown = await _operator(client, ctx, UUID(int=7), _PIN)
    not_set = await _operator(client, ctx, cashier, _PIN)
    foreign = await _operator(client, other, cashier, _PIN)

    assert _code(unknown) == "PIN_INVALID"
    assert _code(not_set) == "PIN_NOT_SET"
    assert _code(foreign) == "PIN_INVALID"


@pytest.mark.asyncio
async def test_bareme_progressif_persistant(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    await _initialize(client, ctx)
    member = ctx["member_id"]

    for _ in range(4):
        assert _code(await _operator(client, ctx, member, _OTHER_PIN)) == "PIN_INVALID"
    fifth = await _operator(client, ctx, member, _OTHER_PIN)
    locked = await _operator(client, ctx, member, _PIN)

    assert fifth.json()["details"] == {"retry_after_seconds": "30"}
    assert locked.status_code == 429
    assert _code(locked) == "PIN_LOCKED"
    assert int(locked.headers["Retry-After"]) <= 31

    for _ in range(5):  # échecs 6 à 10, en levant l'attente à chaque fois
        await db_session.execute(text("RESET ROLE"))
        await db_session.execute(
            text("UPDATE store_members SET pin_locked_until = now() - interval '1 second'")
        )
        last = await _operator(client, ctx, member, _OTHER_PIN)
    assert _code(last) == "PIN_BLOCKED"
    # Le blocage est en base : il ne dépend pas du limiteur en mémoire de l'API.
    assert await _sql(db_session, "SELECT pin_failed_count FROM store_members") == [(10,)]
    assert _code(await _operator(client, ctx, member, _PIN)) == "PIN_BLOCKED"
    events = {r[0] for r in await _sql(db_session, "SELECT event_type FROM store_activity_log")}
    assert "pin_blocked" in events

    # Propriétaire bloqué : nouveau PIN par mot de passe (step-up, A8).
    unblocked = await client.put(
        "/api/v1/members/me/pin",
        json={"new_pin": _OTHER_PIN},
        headers=await _step_up(client, ctx["access_token"]),
    )
    assert unblocked.status_code == 200, unblocked.text
    assert (await _operator(client, ctx, member, _OTHER_PIN)).status_code == 200


@pytest.mark.asyncio
async def test_changement_de_pin(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    await _initialize(client, ctx)

    no_proof = await client.put(
        "/api/v1/members/me/pin", json={"new_pin": _OTHER_PIN}, headers=_bearer(ctx["access_token"])
    )
    changed = await client.put(
        "/api/v1/members/me/pin",
        json={"current_pin": _PIN, "new_pin": _OTHER_PIN},
        headers=_bearer(ctx["access_token"]),
    )

    assert _code(no_proof) == "PIN_INVALID"
    assert changed.status_code == 200
    assert changed.json()["member"]["credential_version"] == 3
    assert _code(await _operator(client, ctx, ctx["member_id"], _PIN)) == "PIN_INVALID"
    assert (await _operator(client, ctx, ctx["member_id"], _OTHER_PIN)).status_code == 200


# --- Limite de 12 h (TD-8) --------------------------------------------------------------------


def _operator_token(ctx: dict[str, Any], age: timedelta, cv: int = 2) -> str:
    return create_operator_token(
        ctx["user"].id,
        ctx["store_id"],
        UUID(ctx["device_id"]),
        UUID(ctx["member_id"]),
        credential_version=cv,
        osid="session-1",
        osat=(datetime.now(UTC) - age).timestamp(),
    )


@pytest.mark.asyncio
async def test_session_limitee_a_12_heures(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    await _initialize(client, ctx)
    young = _operator_token(ctx, timedelta(hours=11, minutes=59))
    old = _operator_token(ctx, timedelta(hours=12, minutes=1))

    route_old = await client.get("/api/v1/stores/me", headers=_bearer(old))
    renewed = await client.post(
        "/api/v1/auth/device/refresh",
        json={"device_refresh": ctx["device_refresh"], "operator_token": young},
    )
    ended = await client.post(
        "/api/v1/auth/device/refresh",
        json={"device_refresh": renewed.json()["device_refresh"], "operator_token": old},
    )

    assert _code(route_old) == "OPERATOR_SESSION_EXPIRED"
    assert renewed.status_code == 200, renewed.text
    new_claims = decode_token(renewed.json()["operator"]["access_token"])
    old_claims = decode_token(young)
    assert new_claims is not None
    assert old_claims is not None
    assert (new_claims["osid"], new_claims["osat"]) == (old_claims["osid"], old_claims["osat"])
    assert ended.status_code == 200
    assert ended.json()["operator"] is None
    assert ended.json()["operator_session_end_reason"] == "expired"


@pytest.mark.asyncio
async def test_renouvellement_refuse_apres_changement_de_pin(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    await _initialize(client, ctx)
    session = _operator_token(ctx, timedelta(minutes=5), cv=2)
    await client.put(
        "/api/v1/members/me/pin",
        json={"current_pin": _PIN, "new_pin": _OTHER_PIN},
        headers=_bearer(ctx["access_token"]),
    )

    r = await client.post(
        "/api/v1/auth/device/refresh",
        json={"device_refresh": ctx["device_refresh"], "operator_token": session},
    )

    assert r.json()["operator_session_end_reason"] == "credential_changed"
    assert r.json()["access_token"]  # le jeton d'appareil est renouvelé quand même


# --- Activation d'un employé (TD-1) -------------------------------------------------------------


async def _reset(client: AsyncClient, ctx: dict[str, Any], member_id: UUID) -> Response:
    return await client.post(
        f"/api/v1/members/{member_id}/pin/reset",
        headers=await _step_up(client, ctx["access_token"]),
    )


async def _activate(
    client: AsyncClient, ctx: dict[str, Any], member_id: UUID, code: str, pin: str = _OTHER_PIN
) -> Response:
    return await client.post(
        "/api/v1/auth/activate",
        json={"member_id": str(member_id), "activation_code": code, "pin": pin},
        headers=_bearer(ctx["access_token"]),
    )


def _wrong(code: str) -> str:
    return "00000000" if code != "00000000" else "11111111"


@pytest.mark.asyncio
async def test_activation_par_code(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    cashier = await _cashier(db_session, ctx["store_id"])

    reset = await _reset(client, ctx, cashier)
    assert reset.status_code == 200, reset.text
    code = reset.json()["activation_code"]
    assert len(code) == 8
    wrong = await _activate(client, ctx, cashier, _wrong(code))
    weak = await _activate(client, ctx, cashier, code, "111111")
    ok = await _activate(client, ctx, cashier, code)
    reused = await _activate(client, ctx, cashier, code, _PIN)

    assert _code(wrong) == "ACTIVATION_INVALID"
    assert _code(weak) == "PIN_TOO_WEAK"
    assert ok.status_code == 200, ok.text
    assert ok.json()["member"]["role"] == "cashier"
    claims = decode_token(ok.json()["access_token"])
    assert claims is not None
    assert claims["mid"] == str(cashier)
    assert _code(reused) == "ACTIVATION_INVALID"
    assert (await _operator(client, ctx, cashier, _OTHER_PIN)).status_code == 200
    rows = await _sql(
        db_session,
        "SELECT activated_at IS NOT NULL, activation_code_hash IS NULL FROM store_members "
        "WHERE role = 'cashier'",
    )
    assert rows == [(True, True)]
    events = {r[0] for r in await _sql(db_session, "SELECT event_type FROM store_activity_log")}
    assert {"pin_reset", "member_activated"} <= events


@pytest.mark.asyncio
async def test_code_efface_apres_cinq_echecs_et_expire(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    cashier = await _cashier(db_session, ctx["store_id"])
    code = (await _reset(client, ctx, cashier)).json()["activation_code"]

    for _ in range(5):
        await _activate(client, ctx, cashier, _wrong(code))
    assert _code(await _activate(client, ctx, cashier, code)) == "ACTIVATION_INVALID"

    fresh = (await _reset(client, ctx, cashier)).json()["activation_code"]
    await db_session.execute(text("RESET ROLE"))
    await db_session.execute(
        text(
            "UPDATE store_members SET activation_expires_at = now() - interval '1 second' "
            "WHERE role = 'cashier'"
        )
    )
    assert _code(await _activate(client, ctx, cashier, fresh)) == "ACTIVATION_INVALID"


@pytest.mark.asyncio
async def test_reinitialisation_reservee_au_proprietaire(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    cashier = await _cashier(db_session, ctx["store_id"])
    code = (await _reset(client, ctx, cashier)).json()["activation_code"]
    cashier_token = (await _activate(client, ctx, cashier, code)).json()["access_token"]
    roster = await _sql(db_session, "SELECT roster_version FROM stores")

    own = await _reset(client, ctx, UUID(ctx["member_id"]))
    by_cashier = await client.post(
        f"/api/v1/members/{cashier}/pin/reset",
        headers={
            **_bearer(cashier_token),
            "X-Step-Up-Token": (await _step_up(client, cashier_token))["X-Step-Up-Token"],
        },
    )

    assert roster == [(3,)]  # +1 à la réinitialisation, +1 à l'activation
    assert own.status_code == 422
    assert _code(by_cashier) == "PERMISSION_DENIED"


# --- Aucun PIN ni code dans les logs -------------------------------------------------------


@pytest.mark.asyncio
async def test_aucun_pin_ni_code_dans_les_logs(
    client: AsyncClient,
    db_session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    ctx = await _owner_device(client, db_session)
    await _initialize(client, ctx)
    await _operator(client, ctx, ctx["member_id"], _OTHER_PIN)
    cashier = await _cashier(db_session, ctx["store_id"])
    code = (await _reset(client, ctx, cashier)).json()["activation_code"]
    await _activate(client, ctx, cashier, code)

    captured = capsys.readouterr()
    logs = caplog.text + captured.out + captured.err
    for secret in (_PIN, _OTHER_PIN, code):
        assert secret not in logs


@pytest.mark.asyncio
async def test_toutes_les_routes_refusent_une_session_de_plus_de_12_heures(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    headers = _bearer(_operator_token(ctx, timedelta(hours=13)))

    accepted = []
    for method, path in _protected_routes():
        response = await client.request(method, path, headers=headers, json={})
        if response.status_code != 401:
            accepted.append(f"{method} {path} -> {response.status_code}")
    assert accepted == []


@pytest.mark.asyncio
async def test_reinitialisation_coupe_la_session_aussitot(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Sans attendre l'expiration du jeton de 15 min."""
    ctx = await _owner_device(client, db_session)
    cashier = await _cashier(db_session, ctx["store_id"])
    code = (await _reset(client, ctx, cashier)).json()["activation_code"]
    cashier_token = (await _activate(client, ctx, cashier, code)).json()["access_token"]
    assert (
        await client.get("/api/v1/stores/me", headers=_bearer(cashier_token))
    ).status_code == 200

    await _reset(client, ctx, cashier)
    after_reset = await client.get("/api/v1/stores/me", headers=_bearer(cashier_token))

    assert _code(after_reset) == "OPERATOR_SESSION_EXPIRED"


@pytest.mark.asyncio
async def test_desactivation_coupe_la_session_aussitot(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    cashier = await _cashier(db_session, ctx["store_id"])
    code = (await _reset(client, ctx, cashier)).json()["activation_code"]
    cashier_token = (await _activate(client, ctx, cashier, code)).json()["access_token"]
    await db_session.execute(text("RESET ROLE"))
    await db_session.execute(
        text(
            "UPDATE store_members SET is_active = false, disabled_at = now(), "
            "disabled_roster_version = 2, disabled_reason = 'manual' WHERE id = :m"
        ),
        {"m": cashier},
    )

    r = await client.get("/api/v1/stores/me", headers=_bearer(cashier_token))

    assert _code(r) == "OPERATOR_SESSION_EXPIRED"


def test_step_up_lie_au_membre() -> None:
    """Le jeton de step-up du propriétaire ne sert pas au caissier qui prend l'appareil.

    Testé sur la fonction : depuis la phase 5, le caissier n'atteint aucune
    route à step-up (PERMISSION_DENIED avant), le lien au membre reste une
    seconde barrière.
    """
    account, device, owner, cashier = UUID(int=1), UUID(int=2), UUID(int=3), UUID(int=4)
    token = create_step_up_token(account, device, owner)

    def request(member: UUID) -> Request:
        req = Request({"type": "http", "headers": []})
        req.state.device_id = device
        req.state.member_id = member
        return req

    assert step_up_valid(request(owner), account, token)
    assert not step_up_valid(request(cashier), account, token)
