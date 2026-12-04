"""Logique métier du module members (ADR-0019).

Phase 2 de Ma Caisse Business : chaque boutique a son membre propriétaire et
la boutique d'un compte se résout par son appartenance. Les employés, leurs
PIN et leur gestion arrivent dans les phases suivantes.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.members import schemas
from app.modules.members.models import StoreMember
from app.modules.members.repository import MemberRepository


class MemberService:
    """Service des membres d'une boutique."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = MemberRepository(db)

    async def active_membership(self, user_id: UUID) -> schemas.Membership | None:
        """Appartenance active du compte, ou None (compte sans boutique)."""
        row = await self.repo.find_active_membership(user_id)
        if row is None:
            return None
        store_id, member_id, role = row
        return schemas.Membership(
            store_id=store_id, member_id=member_id, role=schemas.MemberRole(role)
        )

    async def create_owner(
        self,
        store_id: UUID,
        user_id: UUID,
        user_display_name: str | None,
        roster_version: int,
    ) -> schemas.Membership:
        """Crée le membre propriétaire d'une boutique qui vient d'être créée.

        Le contexte boutique doit déjà être posé (RLS) : l'appelant vient
        d'insérer la boutique dans la même transaction.
        """
        member = await self.repo.create(
            StoreMember(
                store_id=store_id,
                user_id=user_id,
                display_name=schemas.owner_display_name(user_display_name),
                role=schemas.MemberRole.OWNER,
                roster_version=roster_version,
            )
        )
        return schemas.Membership(
            store_id=store_id, member_id=member.id, role=schemas.MemberRole.OWNER
        )

    async def account_of(self, member_id: UUID) -> UUID | None:
        """Compte (users.id) d'un membre actif, ou None. Contexte boutique requis."""
        member = await self.repo.get_by_id(member_id)
        if member is None or not member.is_active:
            return None
        return member.user_id

    async def sync_owner_display_name(self, user_id: UUID, user_display_name: str | None) -> None:
        """Reporte le nom affiché du compte sur son membre propriétaire.

        Sans effet si le compte n'est propriétaire d'aucune boutique.
        """
        membership = await self.active_membership(user_id)
        if membership is None or membership.role is not schemas.MemberRole.OWNER:
            return
        await self.repo.set_store_context(membership.store_id)
        member = await self.repo.get_by_id(membership.member_id)
        if member is not None:
            await self.repo.update_display_name(
                member, schemas.owner_display_name(user_display_name)
            )
