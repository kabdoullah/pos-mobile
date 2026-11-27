"""Garde de démarrage : l'API refuse un rôle de connexion qui contourne la RLS.

Un superutilisateur, un rôle BYPASSRLS ou le propriétaire des tables verrait
les données de toutes les boutiques sans erreur (ADR-0002, ADR-0018).
"""

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import UnsafeDbRoleError, assert_rls_enforced_role


async def test_superuser_role_is_rejected(db_session: AsyncSession) -> None:
    # Les tests se connectent en `pos`, superutilisateur propriétaire des tables.
    with pytest.raises(UnsafeDbRoleError, match="pos"):
        await assert_rls_enforced_role(db_session)


async def test_app_role_is_accepted(db_session: AsyncSession) -> None:
    await db_session.execute(text("SET LOCAL ROLE pos_app"))

    await assert_rls_enforced_role(db_session)


async def test_table_owner_is_rejected(db_session: AsyncSession) -> None:
    await db_session.execute(
        text(
            "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'pos_owner_check') "
            "THEN CREATE ROLE pos_owner_check NOLOGIN; END IF; END $$"
        )
    )
    await db_session.execute(text("CREATE TABLE owned_check (id int)"))
    await db_session.execute(text("ALTER TABLE owned_check OWNER TO pos_owner_check"))
    await db_session.execute(text("SET LOCAL ROLE pos_owner_check"))

    with pytest.raises(UnsafeDbRoleError, match="propriétaire"):
        await assert_rls_enforced_role(db_session)
