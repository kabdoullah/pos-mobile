"""Gestion des employés par le propriétaire (phase 7a de Business).

- GET/POST /members, PATCH /members/{id} : members.manage + step-up (écritures).
- Création : formule Business, PIN du propriétaire (RC-1), appareils à jour
  (§9.7), homonyme actif refusé ; code d'activation renvoyé une fois.
- Modification : propriétaire intouchable ; désactivation possible sans la
  formule ; chaque changement incrémente roster_version et est journalisé.
- Delta des membres au refresh d'appareil et dans /sync/changes.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from tests.test_devices import _bearer, _code, _step_up
from tests.test_member_pin import _activate, _initialize, _owner_device
from tests.test_permissions import _member, _operator_token

_URL = "/api/v1/members"


async def _sql(db: AsyncSession, query: str, **params: Any) -> list[Any]:
    await db.execute(text("RESET ROLE"))
    return list((await db.execute(text(query), params)).all())


async def _ready_owner(
    client: AsyncClient, db: AsyncSession, email: str = "owner@example.com"
) -> dict[str, Any]:
    ctx = await _owner_device(client, db, email)
    assert (await _initialize(client, ctx)).status_code == 200
    return ctx


async def _create(
    client: AsyncClient, ctx: dict[str, Any], name: str = "Awa", role: str = "cashier"
) -> Response:
    return await client.post(
        _URL,
        json={"display_name": name, "role": role},
        headers=await _step_up(client, ctx["access_token"]),
    )


async def _patch(client: AsyncClient, ctx: dict[str, Any], member_id: Any, **body: Any) -> Response:
    return await client.patch(
        f"{_URL}/{member_id}", json=body, headers=await _step_up(client, ctx["access_token"])
    )


async def _roster(db: AsyncSession, store_id: Any) -> int:
    return int(
        (await _sql(db, "SELECT roster_version FROM stores WHERE id = :s", s=store_id))[0][0]
    )


async def _events(db: AsyncSession, store_id: Any) -> list[str]:
    rows = await _sql(
        db,
        "SELECT event_type FROM store_activity_log WHERE store_id = :s "
        "AND event_type LIKE 'member\\_%' AND event_type <> 'member_activated' "
        "ORDER BY recorded_at, event_type",
        s=store_id,
    )
    return [r[0] for r in rows]


@pytest.mark.asyncio
async def test_creation_puis_activation(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _ready_owner(client, db_session)
    before = await _roster(db_session, ctx["store_id"])

    r = await _create(client, ctx, "  Awa  ")

    assert r.status_code == 201, r.text
    body = r.json()
    member = body["member"]
    assert (member["display_name"], member["role"], member["is_active"], member["pin_set"]) == (
        "Awa",
        "cashier",
        True,
        False,
    )
    assert len(body["activation_code"]) == 8
    assert "activation_code_hash" not in member
    assert "pin_hash" not in member
    assert await _roster(db_session, ctx["store_id"]) == before + 1
    assert member["roster_version"] == before + 1
    assert await _events(db_session, ctx["store_id"]) == ["member_created"]

    activated = await _activate(client, ctx, UUID(member["id"]), body["activation_code"])
    assert activated.status_code == 200, activated.text

    listed = await client.get(_URL, headers=_bearer(ctx["access_token"]))
    assert listed.status_code == 200
    assert [(m["role"], m["pin_set"]) for m in listed.json()] == [
        ("owner", True),
        ("cashier", True),
    ]


@pytest.mark.asyncio
async def test_pin_du_proprietaire_exige(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _owner_device(client, db_session)

    r = await _create(client, ctx)

    assert (r.status_code, _code(r)) == (409, "OWNER_PIN_MIGRATION_REQUIRED")


@pytest.mark.asyncio
async def test_step_up_et_permissions(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _ready_owner(client, db_session)
    _, manager = await _operator_token(client, db_session, ctx, "manager")

    no_step_up = await client.post(
        _URL, json={"display_name": "Awa", "role": "cashier"}, headers=_bearer(ctx["access_token"])
    )
    as_manager = await client.get(_URL, headers=_bearer(manager))
    owner_role = await client.post(
        _URL,
        json={"display_name": "Awa", "role": "owner"},
        headers=await _step_up(client, ctx["access_token"]),
    )

    assert (no_step_up.status_code, _code(no_step_up)) == (403, "STEP_UP_REQUIRED")
    assert (as_manager.status_code, _code(as_manager)) == (403, "PERMISSION_DENIED")
    assert owner_role.status_code == 422


@pytest.mark.asyncio
async def test_homonyme_actif(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _ready_owner(client, db_session)
    first = (await _create(client, ctx, "Awa")).json()["member"]

    twin = await _create(client, ctx, "AWA")
    assert (twin.status_code, _code(twin)) == (409, "MEMBER_NAME_TAKEN")

    assert (await _patch(client, ctx, first["id"], is_active=False)).status_code == 200
    assert (await _create(client, ctx, "Awa")).status_code == 201
    back = await _patch(client, ctx, first["id"], is_active=True)
    assert (back.status_code, _code(back)) == (409, "MEMBER_NAME_TAKEN")


@pytest.mark.asyncio
async def test_modification_et_desactivation(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _ready_owner(client, db_session)
    member_id, token = await _operator_token(client, db_session, ctx, "cashier")

    owner = await _patch(client, ctx, ctx["member_id"], display_name="Moi")
    assert (owner.status_code, _code(owner)) == (403, "OWNER_NOT_EDITABLE")
    missing = await _patch(client, ctx, ctx["store_id"], is_active=False)
    assert missing.status_code == 404

    before = await _roster(db_session, ctx["store_id"])
    changed = await _patch(client, ctx, member_id, display_name="Koffi", role="manager")
    assert changed.status_code == 200, changed.text
    assert (changed.json()["display_name"], changed.json()["role"]) == ("Koffi", "manager")
    assert await _roster(db_session, ctx["store_id"]) == before + 1  # une seule fois

    same = await _patch(client, ctx, member_id, display_name="Koffi")
    assert same.status_code == 200
    assert await _roster(db_session, ctx["store_id"]) == before + 1  # rien n'a changé

    disabled = await _patch(client, ctx, member_id, is_active=False)
    assert disabled.status_code == 200
    row = (
        await _sql(
            db_session,
            "SELECT is_active, disabled_reason::text, disabled_roster_version, "
            "disabled_by_member_id FROM store_members WHERE id = :m",
            m=member_id,
        )
    )[0]
    assert tuple(row) == (False, "manual", before + 2, UUID(ctx["member_id"]))
    cut = await client.get("/api/v1/members/me", headers=_bearer(token))
    assert (cut.status_code, _code(cut)) == (401, "OPERATOR_SESSION_EXPIRED")

    again = await _patch(client, ctx, member_id, is_active=False)
    assert again.status_code == 200
    assert await _roster(db_session, ctx["store_id"]) == before + 2

    reactivated = await _patch(client, ctx, member_id, is_active=True)
    assert reactivated.json()["is_active"] is True
    assert reactivated.json()["disabled_reason"] is None
    assert await _events(db_session, ctx["store_id"]) == [
        "member_disabled",
        "member_reactivated",
        "member_renamed",
        "member_role_changed",
    ]


@pytest.mark.asyncio
async def test_plan_downgrade_vers_manual(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _ready_owner(client, db_session)
    member = await _member(db_session, ctx["store_id"], "cashier")
    disabled_at = datetime(2026, 11, 1, tzinfo=UTC)
    await _sql(
        db_session,
        "UPDATE store_members SET is_active = false, disabled_at = :at, "
        "disabled_roster_version = 1, disabled_reason = 'plan_downgrade' "
        "WHERE id = :m RETURNING id",
        at=disabled_at,
        m=member,
    )

    r = await _patch(client, ctx, member, is_active=False)

    assert r.json()["disabled_reason"] == "manual"
    row = (
        await _sql(
            db_session,
            "SELECT disabled_at, disabled_roster_version FROM store_members WHERE id = :m",
            m=member,
        )
    )[0]
    assert tuple(row) == (disabled_at, 1)  # le classement hors ligne garde sa référence


@pytest.mark.asyncio
@pytest.mark.real_plans
async def test_formule_business_exigee(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _ready_owner(client, db_session)
    member = await _member(db_session, ctx["store_id"], "cashier")

    created = await _create(client, ctx)
    renamed = await _patch(client, ctx, member, display_name="Autre")
    disabled = await _patch(client, ctx, member, is_active=False)
    reactivated = await _patch(client, ctx, member, is_active=True)

    assert (created.status_code, _code(created)) == (403, "PLAN_REQUIRED")
    assert (renamed.status_code, _code(renamed)) == (403, "PLAN_REQUIRED")
    assert disabled.status_code == 200
    assert (reactivated.status_code, _code(reactivated)) == (403, "PLAN_REQUIRED")


@pytest.mark.asyncio
async def test_appareils_trop_anciens(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = await _ready_owner(client, db_session)
    monkeypatch.setattr(settings, "members_min_app_build", 30)

    refused = await _create(client, ctx)
    assert (refused.status_code, _code(refused)) == (409, "DEVICES_OUTDATED")
    assert refused.json()["details"] == {"outdated_devices": "1"}

    refreshed = await client.post(
        "/api/v1/auth/device/refresh",
        json={"device_refresh": ctx["device_refresh"], "app_build": 30},
    )
    assert refreshed.status_code == 200, refreshed.text
    ctx["access_token"] = refreshed.json()["access_token"]
    assert (await _create(client, ctx)).status_code == 201


@pytest.mark.asyncio
async def test_delta_des_membres(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _ready_owner(client, db_session)
    seen = await _roster(db_session, ctx["store_id"])
    created = (await _create(client, ctx, "Awa")).json()["member"]

    def refresh(secret: str, roster: int | None) -> Any:
        headers = {} if roster is None else {"X-Roster-Version": str(roster)}
        return client.post(
            "/api/v1/auth/device/refresh", json={"device_refresh": secret}, headers=headers
        )

    r = await refresh(ctx["device_refresh"], seen)
    assert r.status_code == 200, r.text
    roster = r.json()["roster"]
    assert roster["roster_version"] == seen + 1
    assert [m["id"] for m in roster["members"]] == [created["id"]]

    r2 = await refresh(r.json()["device_refresh"], seen + 1)
    assert r2.json()["roster"]["members"] == []
    r3 = await refresh(r2.json()["device_refresh"], None)
    assert len(r3.json()["roster"]["members"]) == 2

    token = r3.json()["access_token"]
    changes = await client.get(
        "/api/v1/sync/changes", headers={**_bearer(token), "X-Roster-Version": str(seen)}
    )
    assert changes.status_code == 200, changes.text
    assert [m["id"] for m in changes.json()["roster"]["members"]] == [created["id"]]
    assert "activation_code" not in str(changes.json()["roster"])


@pytest.mark.asyncio
async def test_activation_annoncee_aux_appareils(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Sans elle, les téléphones laissent l'employé « à activer » et lui
    redemandent un code déjà utilisé."""
    ctx = await _ready_owner(client, db_session)
    body = (await _create(client, ctx, "Awa")).json()
    member_id, code = body["member"]["id"], body["activation_code"]
    seen = await _roster(db_session, ctx["store_id"])

    refused = await _activate(client, ctx, UUID(member_id), "00000000")
    assert _code(refused) == "ACTIVATION_INVALID"
    assert await _roster(db_session, ctx["store_id"]) == seen  # rien n'a changé

    activated = await _activate(client, ctx, UUID(member_id), code)
    assert activated.status_code == 200, activated.text

    assert await _roster(db_session, ctx["store_id"]) == seen + 1
    changes = await client.get(
        "/api/v1/sync/changes",
        headers={**_bearer(ctx["access_token"]), "X-Roster-Version": str(seen)},
    )
    assert changes.status_code == 200, changes.text
    roster = changes.json()["roster"]
    assert roster["roster_version"] == seen + 1
    assert [(m["id"], m["pin_set"]) for m in roster["members"]] == [(member_id, True)]
    # Le téléphone de l'activation a déjà cette version du PIN : il garde la
    # session ouverte (une version différente la terminerait).
    assert (
        roster["members"][0]["credential_version"]
        == activated.json()["member"]["credential_version"]
    )


@pytest.mark.asyncio
async def test_isolation(client: AsyncClient, db_session: AsyncSession) -> None:
    ctx = await _ready_owner(client, db_session)
    other = await _ready_owner(client, db_session, "other@example.com")
    foreign = (await _create(client, other, "Awa")).json()["member"]

    listed = await client.get(_URL, headers=_bearer(ctx["access_token"]))
    patched = await _patch(client, ctx, foreign["id"], is_active=False)

    assert [m["role"] for m in listed.json()] == ["owner"]
    assert patched.status_code == 404
