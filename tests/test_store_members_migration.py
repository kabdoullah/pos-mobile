"""Migration de803566a021 (store_members) sur une base dédiée.

Données de départ au format de la révision précédente, puis upgrade,
downgrade, nouvel upgrade, et refus du downgrade quand un employé existe.
"""

import asyncio
import os
import subprocess
from collections.abc import AsyncGenerator
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings

_DB = "pos_migtest_members"
_SERVER_URL = settings.database_url.rsplit("/", 1)[0]
_URL = f"{_SERVER_URL}/{_DB}"
_BACKEND_DIR = Path(__file__).parent.parent
_PREVIOUS = "c119812f7d7b"
_TARGET = "de803566a021"


async def _alembic(*args: str) -> subprocess.CompletedProcess[str]:
    return await asyncio.to_thread(
        subprocess.run,
        ["uv", "run", "alembic", *args],
        env={**os.environ, "DATABASE_URL": _URL},
        cwd=str(_BACKEND_DIR),
        capture_output=True,
        text=True,
        check=False,
    )


async def _sql(*queries: str) -> list[tuple[object, ...]]:
    """Exécute les requêtes dans l'ordre ; renvoie les lignes de la dernière."""
    engine = create_async_engine(_URL, isolation_level="AUTOCOMMIT")
    rows: list[tuple[object, ...]] = []
    try:
        async with engine.connect() as conn:
            for query in queries:
                result = await conn.execute(text(query))
                rows = [tuple(r) for r in result] if result.returns_rows else []
    finally:
        await engine.dispose()
    return rows


@pytest.fixture
async def migtest_db() -> AsyncGenerator[None, None]:
    admin = create_async_engine(f"{_SERVER_URL}/postgres", isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f"DROP DATABASE IF EXISTS {_DB} WITH (FORCE)"))
            await conn.execute(text(f"CREATE DATABASE {_DB} WITH OWNER pos"))
        yield
        async with admin.connect() as conn:
            await conn.execute(text(f"DROP DATABASE IF EXISTS {_DB} WITH (FORCE)"))
    finally:
        await admin.dispose()


_OWNERS = (
    "SELECT u.phone_number, m.display_name, m.role::text, m.is_active, m.user_id = s.owner_id "
    "FROM store_members m JOIN stores s ON s.id = m.store_id "
    "JOIN users u ON u.id = s.owner_id ORDER BY u.phone_number"
)
_EXPECTED = [
    ("+2250700000301", "Awa", "owner", True, True),
    ("+2250700000302", "Propriétaire", "owner", True, True),
    ("+2250700000303", "Koné", "owner", True, True),
]
_U = "00000000-0000-4000-8000-00000000030"
_S = "00000000-0000-4000-8000-0000000003a"


@pytest.mark.asyncio
@pytest.mark.usefixtures("migtest_db")
async def test_migration_store_members() -> None:
    previous = await _alembic("upgrade", _PREVIOUS)
    assert previous.returncode == 0, previous.stderr
    await _sql(
        "INSERT INTO users (id, phone_number, password_hash, display_name) VALUES "
        f"('{_U}1', '+2250700000301', 'x', 'Awa'), ('{_U}2', '+2250700000302', 'x', NULL), "
        f"('{_U}3', '+2250700000303', 'x', ' Koné '), ('{_U}4', '+2250700000304', 'x', NULL)",
        "INSERT INTO stores (id, owner_id, name) VALUES "
        f"('{_S}1', '{_U}1', 'A'), ('{_S}2', '{_U}2', 'B'), ('{_S}3', '{_U}3', 'C')",
    )

    # Upgrade : un propriétaire par boutique, nom repris du compte ; le compte
    # sans boutique n'a pas de membre.
    up = await _alembic("upgrade", _TARGET)
    assert up.returncode == 0, up.stderr
    assert await _sql(_OWNERS) == _EXPECTED
    assert await _sql("SELECT count(*) FROM store_members") == [(3,)]

    # Downgrade puis nouvel upgrade : même résultat.
    down = await _alembic("downgrade", _PREVIOUS)
    assert down.returncode == 0, down.stderr
    assert await _sql("SELECT to_regclass('store_members')::text") == [(None,)]
    assert (await _alembic("upgrade", _TARGET)).returncode == 0
    assert await _sql(_OWNERS) == _EXPECTED

    # Un employé existe : downgrade refusé, rien n'est perdu.
    await _sql(
        "INSERT INTO store_members (store_id, display_name, role, roster_version) "
        f"VALUES ('{_S}1', 'Koffi', 'cashier', 1)"
    )
    refused = await _alembic("downgrade", _PREVIOUS)
    assert refused.returncode != 0
    assert "des employés existent" in refused.stderr
    assert await _sql("SELECT count(*) FROM store_members") == [(4,)]
