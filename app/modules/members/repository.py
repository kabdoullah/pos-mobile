"""Accès aux données du module members."""

from uuid import UUID

from sqlalchemy import Row, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import set_store_context
from app.modules.members.models import StoreMember


class MemberRepository:
    """Repository pour StoreMember. Hors recherche par compte, exige le contexte boutique."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def find_active_membership(self, user_id: UUID) -> Row[tuple[UUID, UUID, str]] | None:
        """(store_id, member_id, role) de l'appartenance active du compte, ou None.

        Passe par active_membership_for_user (SECURITY DEFINER) : avant de
        connaître la boutique, la RLS cacherait la ligne. Un compte n'est
        membre actif que d'une boutique (uq_store_members_user_single_store).
        """
        result = await self.db.execute(
            text("SELECT store_id, member_id, role FROM active_membership_for_user(:uid)"),
            {"uid": user_id},
        )
        return result.one_or_none()

    async def set_store_context(self, store_id: UUID) -> None:
        """Pose app.current_store_id pour la transaction en cours (RLS)."""
        await set_store_context(self.db, store_id)

    async def get_by_id(self, member_id: UUID) -> StoreMember | None:
        """Membre par son id (visible seulement dans le contexte de sa boutique)."""
        return (
            await self.db.execute(select(StoreMember).where(StoreMember.id == member_id))
        ).scalar_one_or_none()

    async def create(self, member: StoreMember) -> StoreMember:
        """Crée un membre."""
        self.db.add(member)
        await self.db.flush()
        await self.db.refresh(member)
        return member

    async def update_display_name(self, member: StoreMember, display_name: str) -> None:
        """Renomme un membre."""
        member.display_name = display_name
        await self.db.flush()
