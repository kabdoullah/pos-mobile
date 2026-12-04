"""Accès aux données du module stores."""

from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import set_store_context
from app.core.images import ProcessedImage
from app.modules.stores.models import Store, StoreLogo


class StoreRepository:
    """Repository pour l'entité Store."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def get_by_id(self, store_id: UUID) -> Store | None:
        """Retourne la boutique par son id, ou None."""
        stmt = select(Store).where(Store.id == store_id)
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_owner_id(self, owner_id: UUID) -> Store | None:
        """Retourne la boutique dont l'utilisateur est propriétaire (stores.owner_id), ou None.

        Ne sert plus qu'à la suppression de compte : la boutique d'un compte se
        résout par son appartenance (MemberService, ADR-0019). Retirée à la
        contraction, avec stores.owner_id et store_id_for_owner.

        Sous RLS, une boutique n'est visible qu'une fois app.current_store_id
        posé sur son id : on obtient d'abord l'id par store_id_for_owner
        (SECURITY DEFINER), puis on pose le contexte pour la suite de la
        transaction et on lit la boutique.
        """
        result = await self.db.execute(
            text("SELECT store_id_for_owner(:owner_id)"), {"owner_id": owner_id}
        )
        store_id: UUID | None = result.scalar_one_or_none()
        if store_id is None:
            return None
        await self.set_store_context(store_id)
        return await self.get_by_id(store_id)

    async def set_store_context(self, store_id: UUID) -> None:
        """Pose app.current_store_id pour la transaction en cours (RLS)."""
        await set_store_context(self.db, store_id)

    async def purge(self, store: Store) -> None:
        """Supprime la boutique et toutes ses données (fonction SQL purge_store, ADR-0011).

        Exige app.current_store_id posé sur cette boutique (RLS).
        """
        await self.db.execute(text("SELECT purge_store(:store_id)"), {"store_id": store.id})
        self.db.expunge(store)

    async def create(self, store: Store) -> Store:
        """Crée et persiste une boutique."""
        self.db.add(store)
        await self.db.flush()
        await self.db.refresh(store)
        return store

    async def update(self, store: Store, updates: dict[str, Any]) -> Store:
        """Applique les champs fournis et persiste."""
        for field, value in updates.items():
            setattr(store, field, value)
        await self.db.flush()
        await self.db.refresh(store)
        return store

    async def set_suspension(self, store_id: UUID, suspended: bool, reason: str | None) -> bool:
        """Suspend ou réactive la boutique en un seul UPDATE atomique.

        Suspension : conserve la date existante et la raison si ``reason`` est None.
        Retourne False si la boutique n'existe pas (ou n'est pas visible via RLS).
        """
        if suspended:
            sql = (
                "UPDATE stores SET suspended_at = COALESCE(suspended_at, now()), "
                "suspension_reason = COALESCE(:reason, suspension_reason) "
                "WHERE id = :id RETURNING id"
            )
        else:
            sql = (
                "UPDATE stores SET suspended_at = NULL, suspension_reason = NULL "
                "WHERE id = :id RETURNING id"
            )
        result = await self.db.execute(text(sql), {"id": store_id, "reason": reason})
        return result.first() is not None

    async def get_logo(self, store_id: UUID) -> StoreLogo | None:
        """Logo de la boutique, ou None."""
        return await self.db.get(StoreLogo, store_id)

    async def upsert_logo(self, store: Store, image: ProcessedImage) -> Store:
        """Remplace le logo et met à jour sa version."""
        row = await self.get_logo(store.id)
        if row is None:
            row = StoreLogo(store_id=store.id)
            self.db.add(row)
        row.content = image.content
        row.content_type = image.content_type
        row.width = image.width
        row.height = image.height
        row.sha256 = image.sha256
        store.logo_version = image.sha256
        await self.db.flush()
        await self.db.refresh(store)
        return store

    async def delete_logo(self, store: Store) -> Store:
        """Supprime le logo (sans erreur s'il n'y en a pas)."""
        row = await self.get_logo(store.id)
        if row is not None:
            await self.db.delete(row)
        store.logo_version = None
        await self.db.flush()
        await self.db.refresh(store)
        return store
