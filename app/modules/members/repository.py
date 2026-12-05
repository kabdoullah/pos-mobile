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

    async def get_by_id(self, member_id: UUID, *, for_update: bool = False) -> StoreMember | None:
        """Membre par son id (visible seulement dans le contexte de sa boutique)."""
        stmt = select(StoreMember).where(StoreMember.id == member_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.db.execute(stmt)).scalar_one_or_none()

    async def initialize_owner_pin(self, member_id: UUID, pin_hash: str) -> int | None:
        """Pose le premier PIN du propriétaire, si aucun n'existe (écriture atomique, §20.9).

        Renvoie la nouvelle credential_version, ou None si le membre n'est pas
        le propriétaire actif ou a déjà un PIN.
        """
        result = await self.db.execute(
            text(
                "UPDATE store_members SET pin_hash = :h, "
                "credential_version = credential_version + 1, "
                "activated_at = coalesce(activated_at, now()), "
                "pin_failed_count = 0, pin_locked_until = NULL "
                "WHERE id = :id AND role = 'owner' AND is_active AND pin_hash IS NULL "
                "RETURNING credential_version"
            ),
            {"h": pin_hash, "id": member_id},
        )
        version: int | None = result.scalar_one_or_none()
        return version

    async def bump_roster_version(self, store_id: UUID) -> int:
        """Incrémente stores.roster_version (verrou de ligne : sérialise les changements)."""
        result = await self.db.execute(
            text(
                "UPDATE stores SET roster_version = roster_version + 1 WHERE id = :s "
                "RETURNING roster_version"
            ),
            {"s": store_id},
        )
        version: int = result.scalar_one()
        return version

    async def roster_version(self, store_id: UUID) -> int:
        """Version courante de la liste des membres de la boutique."""
        result = await self.db.execute(
            text("SELECT roster_version FROM stores WHERE id = :s"), {"s": store_id}
        )
        version: int = result.scalar_one()
        return version

    async def flush(self) -> None:
        """Écrit les modifications en attente."""
        await self.db.flush()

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

    async def list_all(self) -> list[StoreMember]:
        """Membres de la boutique : propriétaire d'abord, puis par nom."""
        result = await self.db.execute(
            select(StoreMember).order_by(
                (StoreMember.role != "owner"), StoreMember.display_name, StoreMember.id
            )
        )
        return list(result.scalars().all())

    async def changed_since(self, version: int | None) -> list[StoreMember]:
        """Membres modifiés après la version `version` de la liste (tous si None)."""
        stmt = select(StoreMember).order_by(StoreMember.roster_version, StoreMember.id)
        if version is not None:
            stmt = stmt.where(StoreMember.roster_version > version)
        return list((await self.db.execute(stmt)).scalars().all())

    async def owner_has_pin(self) -> bool:
        """Le propriétaire de la boutique a son PIN à 6 chiffres (RC-1)."""
        found: bool = (
            await self.db.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM store_members "
                    "WHERE role = 'owner' AND pin_hash IS NOT NULL)"
                )
            )
        ).scalar_one()
        return found

    async def outdated_device_count(self, min_build: int) -> int:
        """Appareils actifs (non révoqués) dont l'app est antérieure à `min_build` (§9.7).

        Lecture SQL de store_devices (sans son modèle : devices dépend de members).
        """
        count: int = (
            await self.db.execute(
                text(
                    "SELECT count(*) FROM store_devices WHERE revoked_at IS NULL AND app_build < :b"
                ),
                {"b": min_build},
            )
        ).scalar_one()
        return count
