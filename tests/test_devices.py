"""Appareils enregistrés (phase 3 de Business, ADR-0019, TD-11).

Enregistrement au login et par l'ancien refresh, rotation du secret, délai de
grâce, réutilisation, révocation (propriétaire, reset du mot de passe,
inactivité), authentification renforcée, retrait de l'appareil courant.
Les requêtes HTTP jouent sous pos_app (RLS appliquée).
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import create_refresh_token, decode_token, hash_password
from app.modules.auth.models import User
from tests.factories import (
    auth_headers,
    create_numbered_store,
    create_user,
    create_user_with_store,
)
from tests.test_session_revocation import _protected_routes

_PASSWORD = "Mot-de-passe-1"
_Admin = tuple[AsyncClient, dict[str, str]]


def _device(name: str = "Tablette comptoir", installation: UUID | None = None) -> dict[str, Any]:
    return {
        "installation_id": str(installation or uuid4()),
        "device_name": name,
        "platform": "android",
        "app_build": 20,
    }


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _code(response: Response) -> str | None:
    code: str | None = response.json().get("code")
    return code


async def _owner(db: AsyncSession, email: str = "owner@example.com") -> tuple[User, UUID]:
    user, store = await create_user_with_store(db, email)
    user.password_hash = hash_password(_PASSWORD)
    await db.flush()
    return user, store.id


async def _login(client: AsyncClient, user: User, device: dict[str, Any] | None) -> Response:
    body: dict[str, Any] = {"phone_number": user.phone_number, "password": _PASSWORD}
    if device is not None:
        body["device"] = device
    return await client.post("/api/v1/auth/login", json=body)


async def _refresh(client: AsyncClient, secret: str) -> Response:
    return await client.post("/api/v1/auth/device/refresh", json={"device_refresh": secret})


async def _sql(db: AsyncSession, query: str) -> list[tuple[Any, ...]]:
    """Lecture en superutilisateur (hors RLS)."""
    await db.execute(text("RESET ROLE"))
    return [tuple(r) for r in await db.execute(text(query))]


async def _step_up(client: AsyncClient, access: str) -> dict[str, str]:
    r = await client.post(
        "/api/v1/auth/step-up", json={"password": _PASSWORD}, headers=_bearer(access)
    )
    assert r.status_code == 200, r.text
    return {**_bearer(access), "X-Step-Up-Token": r.json()["step_up_token"]}


# --- Enregistrement --------------------------------------------------------------


@pytest.mark.asyncio
async def test_login_avec_appareil_enregistre_l_appareil(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    user, store_id = await _owner(db_session)

    r = await _login(client, user, _device())

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["refresh_token"] is None
    assert body["expires_in"] == 15 * 60
    assert body["device_refresh"].startswith(f"{store_id}.{body['device_id']}.")
    claims = decode_token(body["access_token"])
    assert claims is not None
    assert claims["dev"] == body["device_id"]
    assert claims["ver"] == 2
    assert claims["store_id"] == str(store_id)
    assert "mid" in claims
    me = await client.get("/api/v1/stores/me", headers=_bearer(body["access_token"]))
    assert me.status_code == 200

    rows = await _sql(db_session, "SELECT name, platform, revoked_at FROM store_devices")
    assert rows == [("Tablette comptoir", "android", None)]
    events = await _sql(db_session, "SELECT event_type FROM store_activity_log")
    assert events == [("device_enrolled",)]


@pytest.mark.asyncio
async def test_login_sans_appareil_inchange(client: AsyncClient, db_session: AsyncSession) -> None:
    user, _ = await _owner(db_session)

    body = (await _login(client, user, None)).json()

    assert body["refresh_token"] is not None
    assert body["device_id"] is None
    assert body["device_refresh"] is None
    assert body["expires_in"] == settings.jwt_access_token_expire_minutes * 60


@pytest.mark.asyncio
async def test_seul_le_proprietaire_enregistre_un_appareil(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    _, store_id = await _owner(db_session)
    cashier = await create_user(db_session, "caissier@example.com")
    cashier.password_hash = hash_password(_PASSWORD)
    await db_session.execute(
        text(
            "INSERT INTO store_members (store_id, user_id, display_name, role, roster_version) "
            "VALUES (:s, :u, 'Koffi', 'cashier', 1)"
        ),
        {"s": store_id, "u": cashier.id},
    )

    r = await _login(client, cashier, _device())

    assert r.status_code == 403
    assert _code(r) == "DEVICE_ENROLLMENT_FORBIDDEN"
    # Identifiants justes : la tentative n'est pas comptée comme un échec.
    for _ in range(6):
        assert (await _login(client, cashier, _device())).status_code == 403


@pytest.mark.asyncio
async def test_gestion_des_appareils_reservee_au_proprietaire(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    _, store_id = await _owner(db_session)
    cashier = await create_user(db_session, "caissier2@example.com")
    await db_session.execute(
        text(
            "INSERT INTO store_members (store_id, user_id, display_name, role, roster_version) "
            "VALUES (:s, :u, 'Koffi', 'cashier', 1)"
        ),
        {"s": store_id, "u": cashier.id},
    )

    r = await client.get("/api/v1/devices", headers=auth_headers(cashier.id, store_id))

    assert r.status_code == 403
    assert _code(r) == "PERMISSION_DENIED"


@pytest.mark.asyncio
async def test_reenregistrer_la_meme_installation_remplace_l_ancien(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    user, _ = await _owner(db_session)
    installation = uuid4()
    first = (await _login(client, user, _device(installation=installation))).json()

    second = await _login(client, user, _device(installation=installation))

    assert second.status_code == 200
    assert _code(await _refresh(client, first["device_refresh"])) == "DEVICE_REVOKED"
    rows = await _sql(db_session, "SELECT coalesce(revoke_reason, '') FROM store_devices")
    assert sorted(r[0] for r in rows) == ["", "replaced"]


@pytest.mark.asyncio
async def test_transition_ancien_refresh_vers_appareil(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    user, _ = await _owner(db_session)
    legacy = create_refresh_token(user.id)

    r = await client.post(
        "/api/v1/devices/enroll", json={"refresh_token": legacy, "device": _device()}
    )
    assert r.status_code == 200, r.text
    assert r.json()["device_refresh"]

    monkeypatch.setattr(settings, "legacy_refresh_until", datetime.now(UTC) - timedelta(days=1))
    late = await client.post(
        "/api/v1/devices/enroll", json={"refresh_token": legacy, "device": _device()}
    )
    old_refresh = await client.post("/api/v1/auth/refresh", json={"refresh_token": legacy})
    assert late.status_code == 401
    assert _code(late) == "LEGACY_REFRESH_EXPIRED"
    assert _code(old_refresh) == "LEGACY_REFRESH_EXPIRED"


@pytest.mark.asyncio
async def test_ancien_refresh_inutilisable_apres_enregistrement(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Un refresh historique volé ne réenregistre pas un appareil révoqué."""
    user, _ = await _owner(db_session)
    legacy = create_refresh_token(user.id)
    enrolled = await client.post(
        "/api/v1/devices/enroll", json={"refresh_token": legacy, "device": _device()}
    )
    assert enrolled.status_code == 200
    await db_session.execute(text("RESET ROLE"))
    await db_session.execute(
        text("UPDATE store_devices SET revoked_at = now(), revoke_reason = 'owner_revoked'")
    )

    again = await client.post(
        "/api/v1/devices/enroll", json={"refresh_token": legacy, "device": _device()}
    )
    refreshed = await client.post("/api/v1/auth/refresh", json={"refresh_token": legacy})

    assert again.status_code == 401
    assert refreshed.status_code == 401
    # Le login avec mot de passe reste possible.
    assert (await _login(client, user, _device())).status_code == 200


@pytest.mark.asyncio
async def test_login_avec_appareil_coupe_les_anciens_refresh(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    user, _ = await _owner(db_session)
    legacy = (await _login(client, user, None)).json()["refresh_token"]

    await _login(client, user, _device())

    r = await client.post("/api/v1/auth/refresh", json={"refresh_token": legacy})
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_step_up_limite_les_echecs(client: AsyncClient, db_session: AsyncSession) -> None:
    user, _ = await _owner(db_session)
    access = (await _login(client, user, _device())).json()["access_token"]

    codes = [
        (
            await client.post(
                "/api/v1/auth/step-up", json={"password": "faux"}, headers=_bearer(access)
            )
        ).status_code
        for _ in range(6)
    ]

    assert codes == [403] * 5 + [429]


@pytest.mark.asyncio
async def test_transition_refusee_si_refresh_invalide(client: AsyncClient) -> None:
    r = await client.post(
        "/api/v1/devices/enroll", json={"refresh_token": "nimporte", "device": _device()}
    )
    assert r.status_code == 401


# --- Renouvellement et réutilisation (TD-11) ---------------------------------------


@pytest.mark.asyncio
async def test_rotation_du_secret(client: AsyncClient, db_session: AsyncSession) -> None:
    user, _ = await _owner(db_session)
    s0 = (await _login(client, user, _device())).json()["device_refresh"]

    r1 = await _refresh(client, s0)

    assert r1.status_code == 200, r1.text
    s1 = r1.json()["device_refresh"]
    assert s1 != s0
    claims = decode_token(r1.json()["access_token"])
    assert claims is not None
    assert claims["dev"] == r1.json()["device_id"]
    assert (await _refresh(client, s1)).status_code == 200


@pytest.mark.asyncio
async def test_secret_precedent_dans_le_delai_de_grace(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Réponse perdue : l'app renvoie l'ancien secret, nouvelle rotation sans révocation."""
    user, _ = await _owner(db_session)
    s0 = (await _login(client, user, _device())).json()["device_refresh"]
    assert (await _refresh(client, s0)).status_code == 200  # réponse « perdue »

    retry = await _refresh(client, s0)

    assert retry.status_code == 200
    assert (await _refresh(client, retry.json()["device_refresh"])).status_code == 200
    assert await _sql(db_session, "SELECT revoked_at FROM store_devices") == [(None,)]


@pytest.mark.asyncio
async def test_reutilisation_apres_le_delai_revoque_l_appareil(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    user, _ = await _owner(db_session)
    s0 = (await _login(client, user, _device())).json()["device_refresh"]
    s1 = (await _refresh(client, s0)).json()["device_refresh"]
    await db_session.execute(text("RESET ROLE"))
    await db_session.execute(
        text("UPDATE store_devices SET refresh_rotated_at = now() - interval '3 minutes'")
    )

    reused = await _refresh(client, s0)

    assert reused.status_code == 401
    assert _code(reused) == "DEVICE_REVOKED"
    assert _code(await _refresh(client, s1)) == "DEVICE_REVOKED"
    assert await _sql(db_session, "SELECT revoke_reason FROM store_devices") == [("refresh_reuse",)]
    events = {r[0] for r in await _sql(db_session, "SELECT event_type FROM store_activity_log")}
    assert {"device_refresh_reuse", "device_revoked"} <= events


@pytest.mark.asyncio
async def test_secret_inconnu_ou_boutique_falsifiee_sans_revocation(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    user, store_id = await _owner(db_session)
    login = (await _login(client, user, _device())).json()
    device_id, secret = login["device_id"], login["device_refresh"]
    await db_session.execute(text("RESET ROLE"))
    _, other_store = await create_numbered_store(db_session, 7)
    random_part = secret.rsplit(".", 1)[1]

    unknown = await _refresh(client, f"{store_id}.{device_id}.inconnu")
    forged = await _refresh(client, f"{other_store.id}.{device_id}.{random_part}")
    garbage = await _refresh(client, "pas-un-secret")

    assert [unknown.status_code, forged.status_code, garbage.status_code] == [401, 401, 401]
    assert _code(unknown) == "UNAUTHORIZED"
    assert await _sql(db_session, "SELECT revoked_at FROM store_devices") == [(None,)]
    assert (await _refresh(client, secret)).status_code == 200


@pytest.mark.asyncio
async def test_appareil_inactif_60_jours_revoque(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    user, _ = await _owner(db_session)
    secret = (await _login(client, user, _device())).json()["device_refresh"]
    await db_session.execute(text("RESET ROLE"))
    await db_session.execute(
        text("UPDATE store_devices SET last_seen_at = now() - interval '61 days'")
    )

    r = await _refresh(client, secret)

    assert _code(r) == "DEVICE_REVOKED"
    assert await _sql(db_session, "SELECT revoke_reason FROM store_devices") == [("inactive",)]


# --- Révocation --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_revocation_par_le_proprietaire_avec_step_up(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    user, _ = await _owner(db_session)
    counter = (await _login(client, user, _device("Comptoir"))).json()
    phone = (await _login(client, user, _device("Téléphone"))).json()
    url = f"/api/v1/devices/{counter['device_id']}/revoke"

    without = await client.post(url, headers=_bearer(phone["access_token"]))
    wrong = await client.post(
        "/api/v1/auth/step-up", json={"password": "faux"}, headers=_bearer(phone["access_token"])
    )
    # Jeton de step-up obtenu sur un autre appareil : refusé.
    foreign = await _step_up(client, counter["access_token"])
    cross = await client.post(
        url,
        headers={**_bearer(phone["access_token"]), "X-Step-Up-Token": foreign["X-Step-Up-Token"]},
    )
    revoked = await client.post(url, headers=await _step_up(client, phone["access_token"]))

    assert _code(without) == "STEP_UP_REQUIRED"
    assert wrong.status_code == 403
    assert _code(cross) == "STEP_UP_REQUIRED"
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["revoke_reason"] == "owner_revoked"
    # Bloqué dès sa requête suivante, sur les routes et au refresh.
    for path in ("/api/v1/stores/me", "/api/v1/users/me"):
        r = await client.get(path, headers=_bearer(counter["access_token"]))
        assert _code(r) == "DEVICE_REVOKED", path
    assert _code(await _refresh(client, counter["device_refresh"])) == "DEVICE_REVOKED"
    # L'appareil appelant fonctionne toujours.
    listed = await client.get("/api/v1/devices", headers=_bearer(phone["access_token"]))
    assert [(d["name"], d["is_current"], d["revoked_at"] is None) for d in listed.json()] == [
        ("Téléphone", True, True),
        ("Comptoir", False, False),
    ]


@pytest.mark.asyncio
async def test_toutes_les_routes_protegees_refusent_un_appareil_revoque(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    user, _ = await _owner(db_session)
    login = (await _login(client, user, _device())).json()
    await db_session.execute(text("RESET ROLE"))
    await db_session.execute(
        text("UPDATE store_devices SET revoked_at = now(), revoke_reason = 'owner_revoked'")
    )
    headers = _bearer(login["access_token"])

    accepted = []
    for method, path in _protected_routes():
        response = await client.request(method, path, headers=headers, json={})
        if response.status_code != 401:
            accepted.append(f"{method} {path} -> {response.status_code}")
    assert accepted == []


@pytest.mark.asyncio
async def test_reset_du_mot_de_passe_revoque_tous_les_appareils(
    admin_client: _Admin, db_session: AsyncSession
) -> None:
    client, admin_headers = admin_client
    owner, _ = await create_numbered_store(db_session, 1)
    owner.password_hash = hash_password(_PASSWORD)
    await db_session.commit()
    a = (await _login(client, owner, _device("A"))).json()
    b = (await _login(client, owner, _device("B"))).json()

    link = await client.post(
        f"/api/v1/admin/users/{owner.id}/password-reset-link",
        json={"reason": "Identité vérifiée par appel au numéro du compte"},
        headers=admin_headers,
    )
    token = link.json()["link"].split("#token=", 1)[1]
    reset = await client.post(
        "/api/v1/auth/reset-password", json={"token": token, "new_password": "Nouveau-mdp-123"}
    )

    assert reset.status_code == 204
    for device in (a, b):
        assert _code(await _refresh(client, device["device_refresh"])) == "DEVICE_REVOKED"
    reasons = await _sql(db_session, "SELECT DISTINCT revoke_reason FROM store_devices")
    assert reasons == [("password_reset",)]


@pytest.mark.asyncio
async def test_retrait_de_l_appareil_courant(client: AsyncClient, db_session: AsyncSession) -> None:
    user, store_id = await _owner(db_session)
    installation = uuid4()
    login = (await _login(client, user, _device(installation=installation))).json()
    headers = _bearer(login["access_token"])
    opened = await client.post(
        "/api/v1/cash-sessions",
        json={
            "id": str(uuid4()),
            "device_id": str(installation),
            "opening_amount": "1000",
            "opened_at": datetime.now(UTC).isoformat(),
        },
        headers=headers,
    )
    assert opened.status_code == 201, opened.text
    linked = await _sql(db_session, "SELECT store_device_id::text FROM cash_sessions")
    assert linked == [(login["device_id"],)]

    refused = await client.post("/api/v1/devices/me/unenroll", headers=headers)
    assert _code(refused) == "CASH_SESSION_OPEN"

    # Les sessions ne se suppriment que pendant purge_store : on simule la fermeture.
    await db_session.execute(text("RESET ROLE"))
    await db_session.execute(
        text("SELECT set_config('app.purging_store_id', :s, true)"), {"s": str(store_id)}
    )
    await db_session.execute(text("DELETE FROM cash_sessions"))
    done = await client.post("/api/v1/devices/me/unenroll", headers=headers)
    assert done.status_code == 204
    assert (await client.get("/api/v1/stores/me", headers=headers)).status_code == 401


@pytest.mark.asyncio
async def test_retrait_exige_un_appareil(client: AsyncClient, db_session: AsyncSession) -> None:
    user, _ = await _owner(db_session)
    legacy = (await _login(client, user, None)).json()["access_token"]

    r = await client.post("/api/v1/devices/me/unenroll", headers=_bearer(legacy))

    assert r.status_code == 422


# --- Isolation et immuabilité --------------------------------------------------------


@pytest.mark.asyncio
async def test_isolation_et_journal_immuable(client: AsyncClient, db_session: AsyncSession) -> None:
    user_a, store_a = await _owner(db_session, "a@example.com")
    user_b, _ = await _owner(db_session, "b@example.com")
    await _login(client, user_a, _device("A"))
    await _login(client, user_b, _device("B"))

    await db_session.execute(text("RESET ROLE"))
    await db_session.execute(text("SET LOCAL ROLE pos_app"))
    await db_session.execute(text(f"SET LOCAL app.current_store_id = '{store_a}'"))
    names = (await db_session.execute(text("SELECT name FROM store_devices"))).scalars().all()
    logs = (await db_session.execute(text("SELECT store_id FROM store_activity_log"))).scalars()

    assert list(names) == ["A"]
    assert set(logs) == {store_a}
    with pytest.raises(DBAPIError, match="UPDATE not allowed"):
        await db_session.execute(text("UPDATE store_activity_log SET event_type = 'x'"))
