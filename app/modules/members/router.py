"""Routes du module members : PIN du membre (ADR-0020).

La gestion des employés (création, rôles, désactivation) arrive en phase 7.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, Request, status

from app.core.db import TenantDbSession
from app.core.dependencies import (
    CurrentDeviceId,
    CurrentMemberId,
    CurrentStoreId,
    CurrentUserId,
    FirstPinProof,
    StepUp,
    permission,
    step_up_valid,
)
from app.core.exceptions import ValidationError
from app.core.permissions import Permission
from app.modules.members import schemas
from app.modules.members.service import MemberService, PinService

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
    _proof: FirstPinProof,
) -> schemas.OperatorTokenResponse:
    """Propriétaire : définit le premier PIN à 6 chiffres (une seule fois).

    X-First-Pin-Token (`first_pin_token` de la connexion, 24 h, ADR-0022) ou
    X-Step-Up-Token ; 403 STEP_UP_REQUIRED sans l'un des deux.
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


# --- Gestion des employés (phase 7, propriétaire) -----------------------------------


@router.get(
    "",
    response_model=list[schemas.MemberSummary],
    status_code=status.HTTP_200_OK,
    summary="Membres de la boutique",
    dependencies=[permission(Permission.MEMBERS_MANAGE)],
)
async def list_members(
    db: TenantDbSession, _store_id: CurrentStoreId
) -> list[schemas.MemberSummary]:
    """Propriétaire : tous les membres, désactivés compris (sans aucun secret)."""
    return await MemberService(db).list_members()


@router.post(
    "",
    response_model=schemas.MemberCreatedResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Ajouter un employé",
    dependencies=[permission(Permission.MEMBERS_MANAGE)],
)
async def create_member(
    payload: schemas.MemberCreate,
    db: TenantDbSession,
    store_id: CurrentStoreId,
    device_id: CurrentDeviceId,
    member_id: CurrentMemberId,
    _step_up: StepUp,
) -> schemas.MemberCreatedResponse:
    """Propriétaire, X-Step-Up-Token : crée un gérant ou un caissier, sans PIN.

    Renvoie le code d'activation (8 chiffres, 24 h), affiché une seule fois ;
    l'employé choisit son PIN par POST /auth/activate. 403 PLAN_REQUIRED,
    409 OWNER_PIN_MIGRATION_REQUIRED, 409 DEVICES_OUTDATED, 409 MEMBER_NAME_TAKEN.
    """
    return await MemberService(db).create_employee(store_id, member_id, device_id, payload)


@router.patch(
    "/{target_id}",
    response_model=schemas.MemberSummary,
    status_code=status.HTTP_200_OK,
    summary="Modifier un employé",
    dependencies=[permission(Permission.MEMBERS_MANAGE)],
)
async def update_member(
    target_id: UUID,
    payload: schemas.MemberUpdate,
    db: TenantDbSession,
    store_id: CurrentStoreId,
    device_id: CurrentDeviceId,
    member_id: CurrentMemberId,
    _step_up: StepUp,
) -> schemas.MemberSummary:
    """Propriétaire, X-Step-Up-Token : nom, rôle, désactivation ou réactivation.

    Le propriétaire n'est pas modifiable (403 OWNER_NOT_EDITABLE). Une
    désactivation coupe aussitôt les sessions du membre ; ses opérations
    hors ligne sont classées (§9.4). Réactiver : formule Business, et le
    membre se reconnecte en ligne sur chaque appareil.
    """
    return await MemberService(db).update_employee(
        store_id, member_id, device_id, target_id, payload
    )
