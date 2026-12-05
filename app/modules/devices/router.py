"""Routes du module devices (appareils enregistrés, ADR-0019)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status

from app.core.db import DbSession, TenantDbSession
from app.core.dependencies import CurrentDeviceId, CurrentUserId, StepUp, permission
from app.core.email import EmailService, get_email_service
from app.core.permissions import Permission
from app.modules.auth.schemas import TokenResponse
from app.modules.auth.service import AuthService
from app.modules.devices import schemas
from app.modules.devices.service import DeviceService

router = APIRouter()


@router.post(
    "/enroll",
    response_model=TokenResponse,
    summary="Enregistrer l'appareil avec l'ancien refresh (transition)",
)
async def enroll_with_legacy_refresh(
    payload: schemas.DeviceEnrollRequest,
    db: DbSession,
    email_service: Annotated[EmailService, Depends(get_email_service)],
) -> TokenResponse:
    """L'app déjà connectée échange son refresh JWT contre un enregistrement, sans mot de passe.

    Propriétaire uniquement (403 DEVICE_ENROLLMENT_FORBIDDEN). Refusé après
    LEGACY_REFRESH_UNTIL (401 LEGACY_REFRESH_EXPIRED) : il faut alors se reconnecter.
    """
    return await AuthService(db, email_service).enroll_with_legacy_refresh(
        payload.refresh_token, payload.device
    )


@router.get(
    "",
    response_model=list[schemas.DeviceResponse],
    summary="Appareils de la boutique",
    dependencies=[permission(Permission.DEVICES_REVOKE)],
)
async def list_devices(
    db: TenantDbSession, user_id: CurrentUserId, device_id: CurrentDeviceId
) -> list[schemas.DeviceResponse]:
    """Appareils actifs puis révoqués ; `is_current` marque l'appareil appelant.

    Propriétaire uniquement (403 PERMISSION_DENIED, `devices.revoke`).
    """
    return await DeviceService(db).list_for_owner(user_id, device_id)


@router.post(
    "/me/unenroll",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Retirer cet appareil",
    dependencies=[permission(Permission.DEVICES_ENROLL)],
)
async def unenroll_current_device(
    db: TenantDbSession, user_id: CurrentUserId, device_id: CurrentDeviceId
) -> None:
    """Révoque l'appareil appelant (déconnexion définitive de l'appareil).

    409 CASH_SESSION_OPEN si une caisse y est ouverte. L'app ne l'appelle
    qu'avec une file de synchronisation vide.
    """
    await DeviceService(db).unenroll_current(user_id, device_id)


@router.post(
    "/{device_id}/revoke",
    response_model=schemas.DeviceResponse,
    summary="Révoquer un appareil",
    dependencies=[permission(Permission.DEVICES_REVOKE)],
)
async def revoke_device(
    device_id: UUID,
    db: TenantDbSession,
    user_id: CurrentUserId,
    current_device_id: CurrentDeviceId,
    _step_up: StepUp,
) -> schemas.DeviceResponse:
    """Révoque un appareil de la boutique : bloqué dès sa requête suivante. Idempotent.

    Propriétaire uniquement, avec X-Step-Up-Token (403 STEP_UP_REQUIRED).
    """
    return await DeviceService(db).revoke_by_owner(user_id, device_id, current_device_id)
