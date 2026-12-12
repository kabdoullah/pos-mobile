"""Routes commerçant du module subscriptions (ADR-0017).

Le client ne peut que lire son abonnement et soumettre une demande : aucune
route n'active une formule (réservé à l'admin, module admin).
"""

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, File, Form, Header, Response, UploadFile, status
from pydantic import ValidationError as PydanticValidationError

from app.core.db import TenantDbSession
from app.core.dependencies import CurrentStoreId, CurrentUserId, permission
from app.core.exceptions import ValidationError
from app.core.images import MAX_UPLOAD_BYTES, image_response
from app.core.permissions import Permission
from app.modules.subscriptions.plans import Plan
from app.modules.subscriptions.schemas import (
    MySubscriptionResponse,
    PaymentRequestCreate,
    PaymentRequestResponse,
    PlansResponse,
    SubscriptionHistoryResponse,
)
from app.modules.subscriptions.service import SubscriptionService

router = APIRouter()


@router.get(
    "/plans",
    response_model=PlansResponse,
    status_code=status.HTTP_200_OK,
    summary="Formules et instructions de paiement Wave",
    dependencies=[permission(Permission.STORE_VIEW)],
)
async def get_plans(db: TenantDbSession, _store_id: CurrentStoreId) -> PlansResponse:
    """Prix, fonctionnalités et numéro Wave de réception (réglé dans le backoffice)."""
    return await SubscriptionService(db).get_plans()


@router.get(
    "/me",
    response_model=MySubscriptionResponse,
    status_code=status.HTTP_200_OK,
    summary="Abonnement de la boutique",
    dependencies=[permission(Permission.STORE_VIEW)],
)
async def get_my_subscription(
    db: TenantDbSession, store_id: CurrentStoreId
) -> MySubscriptionResponse:
    """Formule effective, statut, échéance, droits et dernière demande."""
    return await SubscriptionService(db).get_mine(store_id)


@router.get(
    "/me/history",
    response_model=SubscriptionHistoryResponse,
    status_code=status.HTTP_200_OK,
    summary="Historique des abonnements et des demandes",
    dependencies=[permission(Permission.SUBSCRIPTION_MANAGE)],
)
async def get_my_history(
    db: TenantDbSession, store_id: CurrentStoreId
) -> SubscriptionHistoryResponse:
    """Périodes activées et demandes de paiement de la boutique."""
    return await SubscriptionService(db).get_history(store_id)


@router.post(
    "/requests",
    response_model=PaymentRequestResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_409_CONFLICT: {
            "description": "SUBSCRIPTIONS_UNAVAILABLE, PAYMENT_REQUEST_PENDING ou "
            "WAVE_REFERENCE_ALREADY_USED"
        },
    },
    summary="Soumettre une demande de validation de paiement Wave",
    dependencies=[permission(Permission.SUBSCRIPTION_MANAGE)],
)
async def create_payment_request(
    db: TenantDbSession,
    store_id: CurrentStoreId,
    user_id: CurrentUserId,
    plan: Annotated[Literal["starter", "business"], Form()],
    amount_fcfa: Annotated[int, Form()],
    sender_phone: Annotated[str, Form()],
    paid_on: Annotated[date, Form()],
    wave_reference: Annotated[str | None, Form()] = None,
    proof: Annotated[UploadFile | None, File()] = None,
) -> PaymentRequestResponse:
    """Multipart : champs du formulaire + `proof` (capture JPEG/PNG/WebP, facultative).

    Le montant doit être le prix de la formule : le serveur le vérifie.
    """
    try:
        payload = PaymentRequestCreate(
            plan=Plan(plan),
            amount_fcfa=amount_fcfa,
            sender_phone=sender_phone,
            wave_reference=wave_reference,
            paid_on=paid_on,
        )
    except PydanticValidationError as exc:
        first = exc.errors()[0]
        field = next((str(p) for p in first.get("loc", ()) if isinstance(p, str)), None)
        raise ValidationError(
            str(first.get("msg", "Invalid value")).removeprefix("Value error, "), field=field
        ) from exc
    raw = await proof.read(MAX_UPLOAD_BYTES + 1) if proof is not None else None
    return await SubscriptionService(db).create_request(store_id, user_id, payload, raw)


@router.get(
    "/requests/{request_id}/proof",
    status_code=status.HTTP_200_OK,
    response_class=Response,
    summary="Justificatif d'une demande",
    dependencies=[permission(Permission.SUBSCRIPTION_MANAGE)],
)
async def get_payment_proof(
    request_id: UUID,
    db: TenantDbSession,
    _store_id: CurrentStoreId,
    if_none_match: Annotated[str | None, Header()] = None,
) -> Response:
    """Image WebP du justificatif. 404 si absent ou d'une autre boutique."""
    content, content_type, sha256 = await SubscriptionService(db).get_proof(request_id)
    return image_response(content, content_type, sha256, if_none_match)
