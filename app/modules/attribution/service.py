"""Auteur des opérations et points de contrôle des appareils (phase 6, §9).

Ordre des contrôles d'une opération (§9.5) : l'idempotence est vérifiée par
l'appelant AVANT `resolve` (un renvoi d'une opération déjà enregistrée n'est
jamais refusé), puis ici : appareil, appartenance, permission de l'auteur.
Le classement des opérations hors ligne (désactivation, révocation) arrive
en phase 6b : en 6a, un auteur inactif est refusé.
"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.attribution import Actor, AttributionStatus, AuthLevel, Author, OperationAuthor
from app.core.exceptions import (
    DeviceMismatchError,
    MemberDisabledError,
    MemberNotInStoreError,
    PermissionDeniedError,
    UpgradeRequiredError,
)
from app.core.permissions import Permission, permissions_for
from app.modules.attribution.repository import AttributionRepository


class AttributionService:
    """Résout l'auteur d'une opération ; enregistre les contacts des appareils."""

    def __init__(self, db: AsyncSession) -> None:
        self.repo = AttributionRepository(db)

    async def resolve(
        self, actor: Actor, envelope: OperationAuthor | None, needed: Permission
    ) -> Author:
        """Auteur retenu pour une opération qui exige `needed`.

        Sans enveloppe (ancienne app) : accepté seulement si la boutique n'a
        qu'un membre actif, attribué au membre de la requête (`legacy`) ;
        sinon UpgradeRequiredError (426). Avec enveloppe : DeviceMismatchError,
        MemberNotInStoreError, MemberDisabledError, PermissionDeniedError.
        """
        if envelope is None:
            if await self.repo.active_member_count() > 1:
                raise UpgradeRequiredError
            if needed not in permissions_for(actor.role):
                raise PermissionDeniedError(needed)
            return Author(
                member_id=actor.member_id,
                device_id=actor.device_id,
                device_seq=None,
                auth_level=AuthLevel.LEGACY,
                status=AttributionStatus.LEGACY,
            )

        if actor.device_id is None:
            raise DeviceMismatchError
        same_installation, role, active = await self.repo.author_context(
            envelope.member_id, envelope.device_id, actor.device_id
        )
        if not same_installation:
            raise DeviceMismatchError
        if role is None:
            raise MemberNotInStoreError
        if not active:
            raise MemberDisabledError
        if needed not in permissions_for(role):
            raise PermissionDeniedError(needed)
        return Author(
            member_id=envelope.member_id,
            device_id=envelope.device_id,
            device_seq=envelope.device_seq,
            auth_level=AuthLevel(envelope.auth_level),
            status=AttributionStatus.VERIFIED,
        )

    async def record_contact(
        self, store_id: UUID, device_id: UUID, seq_head: int | None, roster_version: int | None
    ) -> int:
        """Contact d'un appareil (§9.3) ; renvoie min_next_seq = last_seq_head + 1.

        last_seq_head ne fait que monter. Un point de contrôle n'est écrit que
        si l'appareil annonce ses deux valeurs et que l'une a changé depuis le
        dernier.
        """
        head = await self.repo.raise_seq_head(device_id, seq_head or 0)
        if seq_head is not None and roster_version is not None:
            last = await self.repo.last_checkpoint(device_id)
            if last is None or tuple(last) != (seq_head, roster_version):
                await self.repo.add_checkpoint(store_id, device_id, seq_head, roster_version)
        return head + 1
