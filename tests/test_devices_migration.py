"""Migration 1bb4101967a3 (store_devices, store_activity_log) sur une base dédiée.

Upgrade, downgrade et nouvel upgrade ; downgrade refusé dès qu'un appareil existe.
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

_DB = "pos_migtest_devices"
_SERVER_URL = settings.database_url.rsplit("/", 1)[0]
_URL = f"{_SERVER_URL}/{_DB}"
_BACKEND_DIR = Path(__file__).parent.parent
_PREVIOUS = "de803566a021"
_TARGET = "1bb4101967a3"
_TABLES = (
    "SELECT count(*) FROM information_schema.tables "
    "WHERE table_name IN ('store_devices', 'store_activity_log')"
)
_COLUMN = (
    "SELECT count(*) FROM information_schema.columns "
    "WHERE table_name = 'cash_sessions' AND column_name = 'store_device_id'"
)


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


_U = "00000000-0000-4000-8000-000000000401"
_S = "00000000-0000-4000-8000-00000000040a"


@pytest.mark.asyncio
@pytest.mark.usefixtures("migtest_db")
async def test_migration_store_devices() -> None:
    previous = await _alembic("upgrade", _PREVIOUS)
    assert previous.returncode == 0, previous.stderr
    await _sql(
        f"INSERT INTO users (id, phone_number, password_hash) VALUES ('{_U}', '+2250700000401', 'x')",
        f"INSERT INTO stores (id, owner_id, name) VALUES ('{_S}', '{_U}', 'B')",
        "INSERT INTO store_members (store_id, user_id, display_name, role, roster_version) "
        f"VALUES ('{_S}', '{_U}', 'Awa', 'owner', 1)",
    )

    up = await _alembic("upgrade", _TARGET)
    assert up.returncode == 0, up.stderr
    assert await _sql(_TABLES) == [(2,)]
    assert await _sql(_COLUMN) == [(1,)]

    down = await _alembic("downgrade", _PREVIOUS)
    assert down.returncode == 0, down.stderr
    assert await _sql(_TABLES) == [(0,)]
    assert await _sql(_COLUMN) == [(0,)]
    # purge_store revenue à sa version précédente : elle fonctionne toujours.
    assert await _sql(f"SELECT count(*) FROM stores WHERE id = '{_S}'") == [(1,)]

    again = await _alembic("upgrade", _TARGET)
    assert again.returncode == 0, again.stderr

    # Correctif 026b9d9a9391 : colonne de coupure des anciens refresh, aller-retour.
    cutoff = (
        "SELECT count(*) FROM information_schema.columns "
        "WHERE table_name = 'users' AND column_name = 'legacy_refresh_cutoff_at'"
    )
    assert (await _alembic("upgrade", "026b9d9a9391")).returncode == 0
    assert await _sql(cutoff) == [(1,)]
    assert (await _alembic("downgrade", _TARGET)).returncode == 0
    assert await _sql(cutoff) == [(0,)]
    await _sql(
        "INSERT INTO store_devices (store_id, installation_id, name, platform, app_build, "
        "enrolled_by_member_id, refresh_hash, refresh_rotated_at, last_seen_at) "
        f"SELECT '{_S}', gen_random_uuid(), 'Tablette', 'android', 1, id, repeat('a', 64), "
        f"now(), now() FROM store_members WHERE store_id = '{_S}'"
    )
    refused = await _alembic("downgrade", _PREVIOUS)
    assert refused.returncode != 0
    assert "des appareils sont enregistrés" in refused.stderr

    # purge_store supprime appareils, journal et membres.
    await _sql(
        "INSERT INTO store_activity_log (id, store_id, event_type) "
        f"VALUES (gen_random_uuid(), '{_S}', 'device_enrolled')",
        f"SELECT purge_store('{_S}')",
    )
    assert await _sql("SELECT count(*) FROM store_devices") == [(0,)]
    assert await _sql("SELECT count(*) FROM store_activity_log") == [(0,)]


_PIN_COLUMN = (
    "SELECT count(*) FROM information_schema.columns "
    "WHERE table_name = 'store_members' AND column_name = 'pin_hash'"
)


@pytest.mark.asyncio
@pytest.mark.usefixtures("migtest_db")
async def test_migration_pin_des_membres() -> None:
    """77454967b426 : aller-retour, puis downgrade refusé dès qu'un PIN existe."""
    assert (await _alembic("upgrade", "026b9d9a9391")).returncode == 0
    await _sql(
        f"INSERT INTO users (id, phone_number, password_hash) VALUES ('{_U}', '+2250700000401', 'x')",
        f"INSERT INTO stores (id, owner_id, name) VALUES ('{_S}', '{_U}', 'B')",
        "INSERT INTO store_members (store_id, user_id, display_name, role, roster_version) "
        f"VALUES ('{_S}', '{_U}', 'Awa', 'owner', 1)",
    )

    assert (await _alembic("upgrade", "77454967b426")).returncode == 0
    assert await _sql(_PIN_COLUMN) == [(1,)]
    assert await _sql("SELECT credential_version, pin_failed_count FROM store_members") == [(1, 0)]
    assert (await _alembic("downgrade", "026b9d9a9391")).returncode == 0
    assert await _sql(_PIN_COLUMN) == [(0,)]

    assert (await _alembic("upgrade", "77454967b426")).returncode == 0
    await _sql("UPDATE store_members SET pin_hash = 'x'")
    refused = await _alembic("downgrade", "026b9d9a9391")
    assert refused.returncode != 0
    assert "des PIN sont définis" in refused.stderr
