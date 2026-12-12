"""Auteur des opérations et points de contrôle des appareils (phase 6, §9).

Ordre des contrôles d'une opération (§9.5) : l'idempotence est vérifiée par
l'appelant AVANT `resolve` (un renvoi d'une opération déjà enregistrée n'est
jamais refusé), puis ici : appareil, appartenance, session vue sur
l'installation, classement hors ligne (§9.4), permission de l'auteur. La
permission de l'expéditeur est vérifiée avant, par la route : l'enveloppe est
déclarée par l'app et n'élargit jamais les droits.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.attribution import (
    Actor,
    AttributionStatus,
    AuthLevel,
    Author,
    OperationAuthor,
    classify,
)
from app.core.exceptions import (
    AttributionRejectedError,
    AuthorDeviceRevokedError,
    AuthorNotSeenOnDeviceError,
    DeviceMismatchError,
    MemberDisabledError,
    MemberNotInStoreError,
    PermissionDeniedError,
    UpgradeRequiredError,
)
from app.core.pagination import decode_cursor, encode_cursor
from app.core.permissions import Permission, permissions_for
from app.modules.activity.schemas import ActivityEvent
from app.modules.activity.service import ActivityService
from app.modules.attribution.repository import AttributionRepository
from app.modules.attribution.schemas import OperationsToReview, OperationToReview


class AttributionService:
    """Résout l'auteur d'une opération ; enregistre les contacts des appareils."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = AttributionRepository(db)

    async def resolve(
        self, actor: Actor, envelope: OperationAuthor | None, needed: Permission
    ) -> Author:
        """Auteur retenu pour une opération qui exige `needed`.

        Sans enveloppe (ancienne app) : accepté seulement si la boutique n'a
        qu'un membre actif, attribué au membre de la requête (`legacy`) ;
        sinon UpgradeRequiredError (426). Avec enveloppe : DeviceMismatchError,
        MemberNotInStoreError, AuthorNotSeenOnDeviceError, MemberDisabledError /
        AuthorDeviceRevokedError (l'appareil savait : anomalie), PermissionDeniedError.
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
        ctx = await self.repo.author_context(
            envelope.member_id, envelope.device_id, actor.device_id
        )
        if ctx is None:
            raise DeviceMismatchError
        if ctx.member_id is None:
            raise MemberNotInStoreError
        if ctx.member_id != ctx.enrolled_by_member_id and not ctx.seen:
            raise AuthorNotSeenOnDeviceError

        status = await self._classify(envelope, ctx)
        if needed not in permissions_for(ctx.role):
            raise PermissionDeniedError(needed)
        return Author(
            member_id=envelope.member_id,
            device_id=envelope.device_id,
            device_seq=envelope.device_seq,
            auth_level=AuthLevel(envelope.auth_level),
            status=status,
        )

    async def _classify(self, envelope: OperationAuthor, ctx: Any) -> AttributionStatus:
        """Classement §9.4 face à la désactivation du membre et à la révocation de l'appareil."""
        status = AttributionStatus.VERIFIED
        seq, device = envelope.device_seq, envelope.device_id
        if not ctx.is_active:
            h1 = await self.repo.first_seq_head_knowing_roster(device, ctx.disabled_roster_version)
            decided = classify(seq, await self.repo.seq_head_before(device, ctx.disabled_at), h1)
            if decided is None:
                raise _anomaly(MemberDisabledError(), envelope, h1, "member_disabled")
            status = max(status, decided, key=_SEVERITY.__getitem__)
        if ctx.revoked_at is not None:
            h1 = await self.repo.first_seq_head_knowing_revocation(device)
            decided = classify(seq, await self.repo.seq_head_before(device, ctx.revoked_at), h1)
            if decided is None:
                raise _anomaly(AuthorDeviceRevokedError(), envelope, h1, "device_revoked")
            status = max(status, decided, key=_SEVERITY.__getitem__)
        return status

    async def record_member_session(self, store_id: UUID, device_id: UUID, member_id: UUID) -> None:
        """Le membre vient d'ouvrir une session en ligne (PIN vérifié par le serveur)."""
        await self.repo.add_member_session(store_id, device_id, member_id)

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

    async def record_revocation_seen(
        self, store_id: UUID, device_id: UUID, seq_head: int | None, roster_version: int | None
    ) -> None:
        """Un appareil révoqué, authentifié par son secret, l'apprend (h1, §9.4).

        Seul le premier point compte : les suivants ne sont pas écrits.
        """
        if await self.repo.has_revocation_seen(device_id):
            return
        head = await self.repo.raise_seq_head(device_id, seq_head or 0)
        await self.repo.add_checkpoint(
            store_id,
            device_id,
            seq_head if seq_head is not None else head,
            roster_version or 0,
            kind="revocation_seen",
        )

    async def record_anomaly(self, store_id: UUID, exc: AttributionRejectedError) -> None:
        """Journalise l'anomalie d'un refus, dans la transaction en cours."""
        if exc.anomaly is None:
            return
        await ActivityService(self.db).record(
            store_id,
            ActivityEvent.ATTRIBUTION_ANOMALY,
            target_member_id=UUID(exc.anomaly["member_id"]),
            device_id=UUID(exc.anomaly["device_id"]),
            details={**exc.anomaly, "error_code": exc.code.lower()},
        )

    async def to_review(self, cursor: str | None, limit: int) -> OperationsToReview:
        """Opérations acceptées en fenêtre hors ligne, à vérifier par le propriétaire."""
        before = _parse_cursor(cursor)
        rows = await self.repo.to_review(limit + 1, before)
        has_more = len(rows) > limit
        rows = rows[:limit]
        next_cursor = (
            encode_cursor({"at": rows[-1].received_at.isoformat(), "id": str(rows[-1].id)})
            if has_more and rows
            else None
        )
        return OperationsToReview(
            items=[OperationToReview.model_validate(r, from_attributes=True) for r in rows],
            next_cursor=next_cursor,
            has_more=has_more,
        )


# Pire classement l'emporte (une opération à la fois désactivée et révoquée).
_SEVERITY = {AttributionStatus.VERIFIED: 0, AttributionStatus.OFFLINE_WINDOW: 1}


def _anomaly(
    exc: AttributionRejectedError, envelope: OperationAuthor, h1: int | None, event: str
) -> AttributionRejectedError:
    exc.anomaly = {
        "event": event,
        "member_id": str(envelope.member_id),
        "device_id": str(envelope.device_id),
        "device_seq": str(envelope.device_seq),
        "h1": str(h1),
    }
    return exc


def _parse_cursor(cursor: str | None) -> tuple[datetime, UUID] | None:
    data = decode_cursor(cursor) if cursor else None
    if not data:
        return None
    try:
        return datetime.fromisoformat(str(data["at"])), UUID(str(data["id"]))
    except (KeyError, ValueError):
        return None


@asynccontextmanager
async def keep_anomalies(db: AsyncSession, store_id: UUID) -> AsyncIterator[None]:
    """Route directe : un refus avec anomalie garde son entrée au journal.

    `resolve` est appelé avant toute écriture de l'opération (après les seules
    lectures d'idempotence) : valider la transaction n'enregistre que
    l'anomalie et le point de contrôle du contact, jamais l'opération refusée.
    """
    try:
        yield
    except AttributionRejectedError as exc:
        if exc.anomaly is not None:
            await AttributionService(db).record_anomaly(store_id, exc)
            await db.commit()
        raise
