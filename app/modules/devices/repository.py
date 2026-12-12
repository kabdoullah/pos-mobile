"""Accès aux données du module devices (contexte boutique requis : RLS)."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import set_store_context
from app.modules.devices.models import StoreDevice


class DeviceRepository:
    """Repository pour StoreDevice."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def set_store_context(self, store_id: UUID) -> None:
        """Pose app.current_store_id pour la transaction en cours (RLS)."""
        await set_store_context(self.db, store_id)

    async def get_by_id(self, device_id: UUID, *, for_update: bool = False) -> StoreDevice | None:
        """Appareil par id (seulement dans sa boutique). `for_update` : verrou de ligne."""
        stmt = select(StoreDevice).where(StoreDevice.id == device_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.db.execute(stmt)).scalar_one_or_none()

    async def get_active_by_installation(self, installation_id: UUID) -> StoreDevice | None:
        """Enregistrement actif d'une installation dans la boutique courante."""
        stmt = select(StoreDevice).where(
            StoreDevice.installation_id == installation_id, StoreDevice.revoked_at.is_(None)
        )
        return (await self.db.execute(stmt)).scalar_one_or_none()

    async def list_all(self) -> list[StoreDevice]:
        """Appareils de la boutique courante : actifs d'abord, puis les plus récents."""
        stmt = select(StoreDevice).order_by(
            StoreDevice.revoked_at.is_not(None), StoreDevice.enrolled_at.desc()
        )
        return list((await self.db.execute(stmt)).scalars())

    async def list_active(self) -> list[StoreDevice]:
        """Appareils non révoqués de la boutique courante."""
        stmt = select(StoreDevice).where(StoreDevice.revoked_at.is_(None))
        return list((await self.db.execute(stmt)).scalars())

    async def add(self, device: StoreDevice) -> StoreDevice:
        """Crée un enregistrement."""
        self.db.add(device)
        await self.db.flush()
        await self.db.refresh(device)
        return device

    async def flush(self) -> None:
        """Écrit les modifications en attente."""
        await self.db.flush()
