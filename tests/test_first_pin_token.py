"""Autorisation de créer le premier PIN, donnée à la connexion (ADR-0022, UX-01).

Le propriétaire qui vient de taper son mot de passe reçoit `first_pin_token` tant
qu'il n'a pas de PIN : 24 h, lié au compte, à l'appareil et au membre, accepté
seulement par POST /members/me/pin/initialize. Les requêtes jouent sous pos_app.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import jwt
import pytest
from httpx import AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import (
    create_access_token,
    create_first_pin_token,
    decode_token,
)
from tests.test_devices import _bearer, _code, _device, _login, _refresh, _sql, _step_up
from tests.test_member_pin import _OTHER_PIN, _PIN, _cashier, _initialize, _owner_device

_INITIALIZE = "/api/v1/members/me/pin/initialize"


async def _first_pin(
    client: AsyncClient, access: str, token: str | None, pin: str = _PIN
) -> Response:
    headers = _bearer(access)
    if token is not None:
        headers["X-First-Pin-Token"] = token
    return await client.post(_INITIALIZE, json={"pin": pin}, headers=headers)


async def _pin_hashes(db: AsyncSession) -> set[Any]:
    return {r[0] for r in await _sql(db, "SELECT pin_hash FROM store_members")}


# --- Parcours normal --------------------------------------------------------------


@pytest.mark.asyncio
async def test_premier_pin_sans_retaper_le_mot_de_passe(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    claims = decode_token(ctx["first_pin_token"])
    assert claims is not None
    assert claims["type"] == "first_pin"
    assert (claims["sub"], claims["dev"], claims["mid"]) == (
        str(ctx["user"].id),
        ctx["device_id"],
        ctx["member_id"],
    )
    assert claims["exp"] - claims["iat"] == pytest.approx(24 * 3600, abs=2)

    # Un PIN trop simple ne consomme pas l'autorisation.
    weak = await _first_pin(client, ctx["access_token"], ctx["first_pin_token"], "123456")
    done = await _first_pin(client, ctx["access_token"], ctx["first_pin_token"])

    assert _code(weak) == "PIN_TOO_WEAK"
    assert done.status_code == 200, done.text
    assert done.json()["member"]["pin_set"] is True


@pytest.mark.asyncio
async def test_valable_apres_renouvellement_du_jeton_d_acces(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Inscription reprise plus tard : le jeton d'accès de 15 min a été renouvelé."""
    ctx = await _owner_device(client, db_session)
    renewed = (await _refresh(client, ctx["device_refresh"])).json()

    # Le secret de l'appareil ne prouve pas le mot de passe : pas de nouvelle autorisation.
    assert renewed["first_pin_token"] is None
    done = await _first_pin(client, renewed["access_token"], ctx["first_pin_token"])
    assert done.status_code == 200, done.text


@pytest.mark.asyncio
async def test_usage_unique_et_plus_donnee_une_fois_le_pin_choisi(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    await _first_pin(client, ctx["access_token"], ctx["first_pin_token"])
    before = await _pin_hashes(db_session)

    again = await _first_pin(client, ctx["access_token"], ctx["first_pin_token"], _OTHER_PIN)
    relogin = (await _login(client, ctx["user"], _device())).json()

    assert _code(again) == "PIN_ALREADY_SET"
    assert await _pin_hashes(db_session) == before
    assert relogin["first_pin_token"] is None


@pytest.mark.asyncio
async def test_connexion_sans_appareil_sans_autorisation(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    assert (await _login(client, ctx["user"], None)).json()["first_pin_token"] is None


@pytest.mark.asyncio
async def test_mot_de_passe_recent_toujours_accepte(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Apps déjà publiées : X-Step-Up-Token, même avec une autorisation périmée à côté."""
    ctx = await _owner_device(client, db_session)
    headers = await _step_up(client, ctx["access_token"])

    r = await client.post(
        _INITIALIZE, json={"pin": _PIN}, headers={**headers, "X-First-Pin-Token": "perime"}
    )

    assert r.status_code == 200, r.text


# --- Refus ----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_refusee_pour_un_autre_compte_appareil_ou_membre(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    other = await _owner_device(client, db_session, "other@example.com")
    second = (await _login(client, ctx["user"], _device("Téléphone"))).json()
    user_id, device_id = ctx["user"].id, UUID(ctx["device_id"])
    wrong = {
        "absente": None,
        "illisible": "abc",
        "autre boutique": other["first_pin_token"],
        "autre appareil": second["first_pin_token"],
        "autre compte": create_first_pin_token(other["user"].id, device_id, UUID(ctx["member_id"])),
        "autre membre": create_first_pin_token(user_id, device_id, uuid4()),
    }

    for reason, token in wrong.items():
        r = await _first_pin(client, ctx["access_token"], token)
        assert (r.status_code, _code(r)) == (403, "STEP_UP_REQUIRED"), reason
    assert await _pin_hashes(db_session) == {None}


@pytest.mark.asyncio
async def test_refusee_une_fois_expiree(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)
    claims = decode_token(ctx["first_pin_token"])
    assert claims is not None
    past = datetime.now(UTC) - timedelta(seconds=1)
    expired = jwt.encode(
        {**claims, "exp": past},
        settings.jwt_secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )

    assert _code(await _first_pin(client, ctx["access_token"], expired)) == "STEP_UP_REQUIRED"


@pytest.mark.asyncio
async def test_refusee_apres_un_changement_de_mot_de_passe(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    await db_session.execute(text("RESET ROLE"))
    await db_session.execute(
        text("UPDATE users SET password_changed_at = :now WHERE id = :u"),
        # Horloge de l'API, comme UserRepository.update_password.
        {"u": ctx["user"].id, "now": datetime.now(UTC)},
    )
    # Session neuve du même appareil : seule l'autorisation est ancienne.
    access = create_access_token(
        ctx["user"].id, ctx["store_id"], UUID(ctx["device_id"]), UUID(ctx["member_id"])
    )

    assert _code(await _first_pin(client, access, ctx["first_pin_token"])) == "STEP_UP_REQUIRED"


@pytest.mark.asyncio
async def test_refusee_apres_le_retrait_de_l_appareil(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    left = await client.post("/api/v1/devices/me/unenroll", headers=_bearer(ctx["access_token"]))
    assert left.status_code < 300, left.text

    r = await _first_pin(client, ctx["access_token"], ctx["first_pin_token"])

    assert _code(r) == "DEVICE_REVOKED"
    assert await _pin_hashes(db_session) == {None}


@pytest.mark.asyncio
async def test_un_employe_ne_peut_pas_s_en_servir(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    ctx = await _owner_device(client, db_session)
    cashier = await _cashier(db_session, ctx["store_id"])
    user_id, device_id = ctx["user"].id, UUID(ctx["device_id"])

    r = await _first_pin(
        client,
        create_access_token(user_id, ctx["store_id"], device_id, cashier),
        create_first_pin_token(user_id, device_id, cashier),
    )

    assert _code(r) == "PERMISSION_DENIED"
    assert await _pin_hashes(db_session) == {None}


@pytest.mark.asyncio
async def test_refusee_partout_ailleurs(client: AsyncClient, db_session: AsyncSession) -> None:
    """Ni jeton d'accès, ni preuve de mot de passe pour une autre action."""
    ctx = await _owner_device(client, db_session)
    token = ctx["first_pin_token"]
    both = {
        **_bearer(ctx["access_token"]),
        "X-Step-Up-Token": token,
        "X-First-Pin-Token": token,
    }
    revoke = f"/api/v1/devices/{ctx['device_id']}/revoke"

    as_bearer = await client.get("/api/v1/stores/me", headers=_bearer(token))
    as_refresh = await client.post("/api/v1/auth/refresh", json={"refresh_token": token})
    as_step_up = await client.post(
        _INITIALIZE,
        json={"pin": _PIN},
        headers={**_bearer(ctx["access_token"]), "X-Step-Up-Token": token},
    )
    assert as_bearer.status_code == 401
    assert as_refresh.status_code == 401
    assert _code(as_step_up) == "STEP_UP_REQUIRED"
    assert _code(await client.post(revoke, headers=both)) == "STEP_UP_REQUIRED"
    member = {"display_name": "Koffi", "role": "cashier"}
    assert (
        _code(await client.post("/api/v1/members", json=member, headers=both)) == "STEP_UP_REQUIRED"
    )

    # Remplacer un PIN existant demande toujours le mot de passe ou le PIN actuel.
    await _initialize(client, ctx)
    replaced = await client.put(
        "/api/v1/members/me/pin", json={"new_pin": _OTHER_PIN}, headers=both
    )
    assert _code(replaced) == "PIN_INVALID"
