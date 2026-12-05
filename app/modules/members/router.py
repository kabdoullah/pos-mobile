"""Routes du module members : PIN du membre (ADR-0020).

La gestion des employés (création, rôles, désactivation) arrive en phase 7.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Request

from app.core.db import TenantDbSession
from app.core.dependencies import (
    CurrentDeviceId,
    CurrentMemberId,
    CurrentStoreId,
    CurrentUserId,
    StepUp,
    permission,
    step_up_valid,
)
from app.core.exceptions import ValidationError
from app.core.permissions import Permission
from app.modules.members import schemas
from app.modules.members.service import PinService

router = APIRouter()


def _enrolled(device_id: UUID | None) -> UUID:
    if device_id is None:
        raise ValidationError("This request does not come from an enrolled device.")
    return device_id


@router.get("/me", response_model=schemas.MemberProfile, summary="Mon profil de membre")
async def my_profile(db: TenantDbSession, member_id: CurrentMemberId) -> schemas.MemberProfile:
    """Membre du jeton : `pin_set` faux → PIN à initialiser (propriétaire) ou à activer."""
    return await PinService(db).profile(member_id)


@router.post(
    "/me/pin/initialize",
    response_model=schemas.OperatorTokenResponse,
    summary="Premier PIN du propriétaire",
)
async def initialize_owner_pin(
    payload: schemas.PinInitializeRequest,
    db: TenantDbSession,
    user_id: CurrentUserId,
    store_id: CurrentStoreId,
    device_id: CurrentDeviceId,
    member_id: CurrentMemberId,
    _step_up: StepUp,
) -> schemas.OperatorTokenResponse:
    """Propriétaire, X-Step-Up-Token : définit le premier PIN à 6 chiffres (une seule fois).

    409 PIN_ALREADY_SET si un PIN existe, 422 PIN_TOO_WEAK, 403 PERMISSION_DENIED (employé).
    """
    return await PinService(db).initialize_owner_pin(
        user_id, store_id, _enrolled(device_id), member_id, payload.pin
    )


@router.put(
    "/me/pin",
    response_model=schemas.OperatorTokenResponse,
    summary="Changer mon PIN",
)
async def change_my_pin(
    payload: schemas.PinChangeRequest,
    request: Request,
    db: TenantDbSession,
    user_id: CurrentUserId,
    store_id: CurrentStoreId,
    device_id: CurrentDeviceId,
    member_id: CurrentMemberId,
    x_step_up_token: Annotated[str | None, Header()] = None,
) -> schemas.OperatorTokenResponse:
    """Avec `current_pin` (barème appliqué), ou, propriétaire, sans lui mais avec X-Step-Up-Token.

    Renvoie une nouvelle session d'opérateur : l'app recalcule son vérificateur local.
    """
    return await PinService(db).change_pin(
        user_id,
        store_id,
        _enrolled(device_id),
        member_id,
        payload,
        step_up=step_up_valid(request, user_id, x_step_up_token),
    )


@router.post(
    "/{target_id}/pin/reset",
    response_model=schemas.ActivationCodeResponse,
    summary="Réinitialiser le PIN d'un employé",
    dependencies=[permission(Permission.MEMBERS_MANAGE)],
)
async def reset_member_pin(
    target_id: UUID,
    db: TenantDbSession,
    store_id: CurrentStoreId,
    device_id: CurrentDeviceId,
    member_id: CurrentMemberId,
    _step_up: StepUp,
) -> schemas.ActivationCodeResponse:
    """Propriétaire, X-Step-Up-Token : efface le PIN et renvoie un code d'activation (24 h).

    Le code n'est affiché qu'une fois. L'employé choisit son nouveau PIN par
    POST /auth/activate.
    """
    return await PinService(db).reset_pin(store_id, member_id, _enrolled(device_id), target_id)
