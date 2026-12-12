"""Accès aux données du module members."""

from datetime import datetime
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

    async def plan_suspended_at(
        self, store_id: UUID, *, for_update: bool = False
    ) -> datetime | None:
        """stores.members_plan_suspended_at ; verrou de ligne avec `for_update` (§9.8)."""
        query = "SELECT members_plan_suspended_at FROM stores WHERE id = :s"
        if for_update:
            query += " FOR UPDATE"
        value: datetime | None = (await self.db.execute(text(query), {"s": store_id})).scalar_one()
        return value

    async def set_plan_suspended_at(self, store_id: UUID, value: datetime | None) -> None:
        """Pose ou efface le marqueur de suspension par la formule."""
        await self.db.execute(
            text("UPDATE stores SET members_plan_suspended_at = :v WHERE id = :s"),
            {"s": store_id, "v": value},
        )

    async def has_active_employees(self, store_id: UUID) -> bool:
        """Au moins un membre actif autre que le propriétaire.

        Filtre explicite par boutique, en plus de la RLS : la réconciliation
        tourne aussi dans la session admin (validation d'un paiement), qui
        lit toutes les boutiques.
        """
        found: bool = (
            await self.db.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM store_members "
                    "WHERE store_id = :s AND is_active AND role <> 'owner')"
                ),
                {"s": store_id},
            )
        ).scalar_one()
        return found

    async def suspend_employees(
        self, store_id: UUID, ended_at: datetime, version: int
    ) -> list[UUID]:
        """Désactive les employés actifs pour cause de formule (`plan_downgrade`)."""
        result = await self.db.execute(
            text(
                "UPDATE store_members SET is_active = false, disabled_at = :at, "
                "disabled_roster_version = :v, disabled_reason = 'plan_downgrade', "
                "disabled_by_member_id = NULL, roster_version = :v, "
                "activation_code_hash = NULL, activation_expires_at = NULL, "
                "activation_failed_count = 0 "
                "WHERE store_id = :s AND is_active AND role <> 'owner' RETURNING id"
            ),
            {"s": store_id, "at": ended_at, "v": version},
        )
        return [r[0] for r in result.all()]

    async def restore_employees(self, store_id: UUID, version: int) -> list[UUID]:
        """Réactive les seuls membres `plan_downgrade` (DM-24).

        Un membre dont le nom est entre-temps pris par un membre actif reste
        désactivé (le propriétaire le renommera puis le réactivera).
        """
        result = await self.db.execute(
            text(
                "UPDATE store_members m SET is_active = true, disabled_at = NULL, "
                "disabled_roster_version = NULL, disabled_reason = NULL, "
                "disabled_by_member_id = NULL, roster_version = :v "
                "WHERE m.store_id = :s AND m.disabled_reason = 'plan_downgrade' AND NOT EXISTS ("
                "  SELECT 1 FROM store_members o WHERE o.store_id = m.store_id AND o.is_active "
                "  AND lower(o.display_name) = lower(m.display_name)) "
                "RETURNING m.id"
            ),
            {"s": store_id, "v": version},
        )
        return [r[0] for r in result.all()]
