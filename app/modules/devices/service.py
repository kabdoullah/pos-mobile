"""Appareils enregistrés d'une boutique (ADR-0019, phase 3 de Business).

L'appareil reçoit à l'enregistrement un secret opaque `<store_id>.<device_id>.<aléa>`,
stocké haché en base et remplacé à chaque renouvellement (TD-11) :

- secret courant : rotation ;
- secret précédent dans le délai de grâce (réponse perdue) : nouvelle rotation ;
- secret précédent après le délai : réutilisation, l'appareil est révoqué ;
- secret inconnu : refus simple, sans révocation (sinon n'importe qui
  connaissant l'identifiant d'un appareil pourrait le faire révoquer).
"""

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import (
    DeviceEnrollmentForbiddenError,
    DeviceRevokedError,
    NotFoundError,
    PermissionDeniedError,
    UnauthorizedError,
    ValidationError,
)
from app.core.permissions import Permission
from app.modules.activity.schemas import ActivityEvent
from app.modules.activity.service import ActivityService
from app.modules.attribution.service import AttributionService
from app.modules.cash_register.service import CashSessionService
from app.modules.devices import schemas
from app.modules.devices.exceptions import CashSessionOpenOnDeviceError
from app.modules.devices.models import StoreDevice
from app.modules.devices.repository import DeviceRepository
from app.modules.members.schemas import MemberRole, Membership
from app.modules.members.service import MemberService


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _new_secret(store_id: UUID, device_id: UUID) -> str:
    return f"{store_id}.{device_id}.{secrets.token_urlsafe(32)}"


def _matches(presented: str, current: str, previous: str | None) -> bool:
    """Le secret présenté est le courant ou le précédent (comparaison à temps constant)."""
    return hmac.compare_digest(presented, current) or (
        previous is not None and hmac.compare_digest(presented, previous)
    )


def _parse_secret(raw: str) -> tuple[UUID, UUID]:
    """(store_id, device_id) annoncés par le secret. Non prouvés : le haché décide."""
    parts = raw.split(".", 2)
    if len(parts) != 3:  # noqa: PLR2004
        raise UnauthorizedError("Invalid device refresh.")
    try:
        return UUID(parts[0]), UUID(parts[1])
    except ValueError as exc:
        raise UnauthorizedError("Invalid device refresh.") from exc


class DeviceService:
    """Enregistrement, renouvellement et révocation des appareils."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = DeviceRepository(db)
        self.members = MemberService(db)
        self.activity = ActivityService(db)

    # --- Enregistrement ------------------------------------------------------

    async def enroll_for_user(
        self, user_id: UUID, info: schemas.DeviceInfo
    ) -> schemas.EnrolledDevice:
        """Enregistre l'appareil pour le propriétaire du compte (DM-7).

        Une installation déjà enregistrée dans la boutique est remplacée :
        l'ancien enregistrement est révoqué (`replaced`).
        """
        membership = await self.members.active_membership(user_id)
        if membership is None or membership.role is not MemberRole.OWNER:
            raise DeviceEnrollmentForbiddenError
        await self.repo.set_store_context(membership.store_id)

        previous = await self.repo.get_active_by_installation(info.installation_id)
        if previous is not None:
            await self._revoke(previous, schemas.DeviceRevokeReason.REPLACED, membership.member_id)

        device_id = uuid4()
        secret = _new_secret(membership.store_id, device_id)
        now = datetime.now(UTC)
        await self.repo.add(
            StoreDevice(
                id=device_id,
                store_id=membership.store_id,
                installation_id=info.installation_id,
                name=info.device_name,
                platform=info.platform.value,
                app_build=info.app_build,
                enrolled_by_member_id=membership.member_id,
                refresh_hash=_hash(secret),
                refresh_rotated_at=now,
                last_seen_at=now,
            )
        )
        await self.activity.record(
            membership.store_id,
            ActivityEvent.DEVICE_ENROLLED,
            actor_member_id=membership.member_id,
            device_id=device_id,
            details={
                "name": info.device_name,
                "platform": info.platform.value,
                "app_build": info.app_build,
            },
        )
        return schemas.EnrolledDevice(
            store_id=membership.store_id,
            device_id=device_id,
            member_id=membership.member_id,
            device_refresh=secret,
        )

    # --- Renouvellement ------------------------------------------------------

    async def refresh(
        self,
        raw: str,
        seq_head: int | None = None,
        roster_version: int | None = None,
        app_build: int | None = None,
    ) -> schemas.EnrolledDevice:
        """Fait tourner le secret de l'appareil (TD-11) et renvoie le nouveau.

        Une révocation décidée ici (réutilisation, inactivité) est validée
        (commit) avant de lever l'erreur : la requête échoue, la révocation reste.
        Un appareil révoqué qui présente un secret valide (courant ou précédent)
        apprend sa révocation : point `revocation_seen` (h1, §9.4), validé aussi.
        """
        store_id, device_id = _parse_secret(raw)
        await self.repo.set_store_context(store_id)
        device = await self.repo.get_by_id(device_id, for_update=True)
        if device is None:
            raise UnauthorizedError("Invalid device refresh.")
        presented = _hash(raw)
        if device.revoked_at is not None:
            if _matches(presented, device.refresh_hash, device.refresh_prev_hash):
                await self._revocation_seen(device, seq_head, roster_version)
            raise DeviceRevokedError

        now = datetime.now(UTC)
        if device.last_seen_at < now - timedelta(days=settings.device_inactivity_days):
            await self._revoke(device, schemas.DeviceRevokeReason.INACTIVE, None)
            if _matches(presented, device.refresh_hash, device.refresh_prev_hash):
                await self._revocation_seen(device, seq_head, roster_version)
            await self.db.commit()
            raise DeviceRevokedError

        if not hmac.compare_digest(presented, device.refresh_hash):
            previous = device.refresh_prev_hash
            if previous is None or not hmac.compare_digest(presented, previous):
                raise UnauthorizedError("Invalid device refresh.")
            grace = timedelta(seconds=settings.device_refresh_grace_seconds)
            if now - device.refresh_rotated_at > grace:
                await self._revoke(device, schemas.DeviceRevokeReason.REFRESH_REUSE, None)
                await self.activity.record(
                    device.store_id, ActivityEvent.DEVICE_REFRESH_REUSE, device_id=device.id
                )
                await self.db.commit()
                raise DeviceRevokedError

        secret = _new_secret(device.store_id, device.id)
        device.refresh_prev_hash = device.refresh_hash
        device.refresh_hash = _hash(secret)
        device.refresh_rotated_at = now
        device.last_seen_at = now
        if app_build is not None:
            device.app_build = app_build
        await self.repo.flush()
        return schemas.EnrolledDevice(
            store_id=device.store_id,
            device_id=device.id,
            member_id=device.enrolled_by_member_id,
            device_refresh=secret,
        )

    # --- Gestion par le propriétaire ------------------------------------------

    async def list_for_owner(
        self, user_id: UUID, current_device_id: UUID | None
    ) -> list[schemas.DeviceResponse]:
        """Appareils de la boutique (propriétaire seulement)."""
        await self._require_owner(user_id)
        devices = await self.repo.list_all()
        return [
            schemas.DeviceResponse.model_validate(d).model_copy(
                update={"is_current": d.id == current_device_id}
            )
            for d in devices
        ]

    async def revoke_by_owner(
        self, user_id: UUID, device_id: UUID, current_device_id: UUID | None
    ) -> schemas.DeviceResponse:
        """Révoque un appareil (propriétaire, authentification renforcée). Idempotent."""
        owner = await self._require_owner(user_id)
        device = await self.repo.get_by_id(device_id, for_update=True)
        if device is None:
            raise NotFoundError("Device not found.")
        if device.revoked_at is None:
            await self._revoke(device, schemas.DeviceRevokeReason.OWNER_REVOKED, owner.member_id)
        return schemas.DeviceResponse.model_validate(device).model_copy(
            update={"is_current": device.id == current_device_id}
        )

    async def unenroll_current(self, user_id: UUID, device_id: UUID | None) -> None:
        """Retire l'appareil courant ; refusé si une caisse y est ouverte."""
        if device_id is None:
            raise ValidationError("This request does not come from an enrolled device.")
        membership = await self.members.active_membership(user_id)
        if membership is None:
            raise DeviceRevokedError
        await self.repo.set_store_context(membership.store_id)
        device = await self.repo.get_by_id(device_id, for_update=True)
        if device is None or device.revoked_at is not None:
            raise DeviceRevokedError
        if await CashSessionService(self.db).has_open_session(device.installation_id):
            raise CashSessionOpenOnDeviceError
        await self._revoke(device, schemas.DeviceRevokeReason.UNENROLLED, membership.member_id)

    async def revoke_all_for_user(self, user_id: UUID, reason: schemas.DeviceRevokeReason) -> int:
        """Révoque tous les appareils de la boutique du compte (ex. reset du mot de passe, DM-13)."""
        membership = await self.members.active_membership(user_id)
        if membership is None:
            return 0
        await self.repo.set_store_context(membership.store_id)
        devices = await self.repo.list_active()
        for device in devices:
            await self._revoke(device, reason, None)
        return len(devices)

    # --- Interne --------------------------------------------------------------

    async def _revocation_seen(
        self, device: StoreDevice, seq_head: int | None, roster_version: int | None
    ) -> None:
        await AttributionService(self.db).record_revocation_seen(
            device.store_id, device.id, seq_head, roster_version
        )
        await self.db.commit()

    async def _require_owner(self, user_id: UUID) -> Membership:
        """Appartenance du propriétaire. La route exige déjà `devices.revoke` (ADR-0021)."""
        membership = await self.members.active_membership(user_id)
        if membership is None or membership.role is not MemberRole.OWNER:
            raise PermissionDeniedError(Permission.DEVICES_REVOKE)
        await self.repo.set_store_context(membership.store_id)
        return membership

    async def _revoke(
        self,
        device: StoreDevice,
        reason: schemas.DeviceRevokeReason,
        by_member_id: UUID | None,
    ) -> None:
        device.revoked_at = datetime.now(UTC)
        device.revoked_by_member_id = by_member_id
        device.revoke_reason = reason.value
        await self.repo.flush()
        await self.activity.record(
            device.store_id,
            ActivityEvent.DEVICE_REVOKED,
            actor_member_id=by_member_id,
            device_id=device.id,
            details={"reason": reason.value},
        )
