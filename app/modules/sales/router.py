"""Routes du module sales."""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.attribution import Actor
from app.core.db import TenantDbSession
from app.core.dependencies import CurrentActor, CurrentStoreId, CurrentUserId, permission
from app.core.exceptions import NotFoundError, PermissionDeniedError
from app.core.pagination import CursorPage
from app.core.permissions import Permission, permissions_for
from app.modules.attribution.dependencies import record_device_contact
from app.modules.attribution.service import keep_anomalies
from app.modules.auth.service import UserService
from app.modules.cash_register.service import CashSessionService
from app.modules.members.service import MemberService
from app.modules.sales.models import Sale
from app.modules.sales.receipt_pdf import build_receipt_pdf
from app.modules.sales.schemas import DailySalesSummary, SaleCreate, SaleResponse
from app.modules.sales.service import SaleService
from app.modules.stores.service import StoreService
from app.modules.subscriptions.service import SubscriptionService

router = APIRouter()


def _own_scope(actor: Actor) -> UUID | None:
    """Membre dont seules les ventes du jour sont visibles, ou None (toutes les ventes).

    `sales.view_own` sans `sales.view_all` (caissier) : ses ventes du jour,
    fuseau Africa/Abidjan. Un compte sans membre ne voit rien.
    """
    if Permission.SALES_VIEW_ALL in permissions_for(actor.role):
        return None
    if actor.member_id is None:
        raise PermissionDeniedError(Permission.SALES_VIEW_ALL)
    return actor.member_id


async def _visible_sale(db: AsyncSession, sale_id: UUID, actor: Actor) -> Sale:
    """Vente visible par l'acteur ; 404 si elle n'est pas dans sa portée."""
    service = SaleService(db)
    sale = await service.get_sale(sale_id)
    member_id = _own_scope(actor)
    if member_id is not None and (
        sale.performed_by_member_id != member_id or sale.created_at < service.today_start()
    ):
        raise NotFoundError("Sale not found.")
    return sale


@router.post(
    "",
    response_model=SaleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Enregistrer une vente",
    dependencies=[permission(Permission.SALES_CREATE), Depends(record_device_contact)],
)
async def create_sale(
    payload: SaleCreate,
    db: TenantDbSession,
    store_id: CurrentStoreId,
    user_id: CurrentUserId,
    actor: CurrentActor,
) -> SaleResponse:
    """Enregistre une vente. Idempotent : si l'id existe déjà, retourne la vente existante.

    404 (field `cash_session_id`) si la session de caisse citée est inconnue
    ou d'une autre boutique. Le contrôle vit ici : cash_register.service
    importe sales.service, l'inverse créerait un cycle.
    """
    if payload.cash_session_id is not None and not await CashSessionService(db).exists(
        payload.cash_session_id
    ):
        raise NotFoundError("Cash session not found.", field="cash_session_id")
    async with keep_anomalies(db, store_id):
        sale, _ = await SaleService(db).create_sale(store_id, payload, user_id, actor=actor)
    return SaleResponse.model_validate(sale)


@router.get(
    "",
    response_model=CursorPage[SaleResponse],
    summary="Lister les ventes",
    dependencies=[permission(Permission.SALES_VIEW_OWN)],
)
async def list_sales(
    db: TenantDbSession,
    store_id: CurrentStoreId,
    actor: CurrentActor,
    cursor: str | None = Query(None),
    limit: int = Query(50, ge=1, le=100),
    date_from: datetime | None = Query(None),
    date_to: datetime | None = Query(None),
) -> CursorPage[SaleResponse]:
    """Liste paginée des ventes de la boutique, triées par date décroissante.

    Formule gratuite : limitée aux 30 derniers jours (ADR-0017). Caissier
    (`sales.view_own`) : ses ventes du jour seulement.
    """
    member_id = _own_scope(actor)
    floor = (
        SaleService.today_start()
        if member_id is not None
        else await SubscriptionService(db).history_start(store_id)
    )
    if floor is not None and (date_from is None or date_from < floor):
        date_from = floor
    return await SaleService(db).list_sales(
        store_id=store_id,
        cursor=cursor,
        limit=limit,
        date_from=date_from,
        date_to=date_to,
        member_id=member_id,
    )


# IMPORTANT : route statique avant /{sale_id} pour éviter que FastAPI
# tente de parser "today" comme un UUID.
@router.get(
    "/today/summary",
    response_model=DailySalesSummary,
    summary="Résumé du jour",
    dependencies=[permission(Permission.SALES_VIEW_OWN)],
)
async def get_today_summary(
    db: TenantDbSession,
    store_id: CurrentStoreId,
    actor: CurrentActor,
) -> DailySalesSummary:
    """Résumé agrégé des ventes du jour (total, par moyen de paiement, top produits).

    Caissier (`sales.view_own`) : ses ventes seulement.
    """
    return await SaleService(db).get_today_summary(store_id=store_id, member_id=_own_scope(actor))


@router.get(
    "/{sale_id}",
    response_model=SaleResponse,
    summary="Récupérer une vente",
    dependencies=[permission(Permission.SALES_VIEW_OWN)],
)
async def get_sale(
    sale_id: UUID,
    db: TenantDbSession,
    actor: CurrentActor,
) -> SaleResponse:
    """Retourne une vente par son id. 404 si introuvable ou hors de la portée du caissier."""
    return SaleResponse.model_validate(await _visible_sale(db, sale_id, actor))


@router.get(
    "/{sale_id}/receipt",
    summary="Télécharger le reçu PDF d'une vente",
    responses={
        status.HTTP_200_OK: {
            "description": "Reçu PDF de la vente.",
            "content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}},
        },
    },
    dependencies=[permission(Permission.SALES_VIEW_OWN)],
)
async def download_sale_receipt(
    sale_id: UUID,
    db: TenantDbSession,
    store_id: CurrentStoreId,
    actor: CurrentActor,
) -> Response:
    """Génère un reçu PDF (format ticket de caisse) pour une vente. 404 si introuvable.

    Vendeur : nom de l'employé auteur (ADR-0008 amendée), sinon celui du compte.
    """
    sale = await _visible_sale(db, sale_id, actor)
    stores = StoreService(db)
    store = await stores.get_by_id(store_id)
    logo = await stores.get_logo_content(store.id)
    seller_name = (
        await MemberService(db).employee_name(sale.performed_by_member_id)
        if sale.performed_by_member_id is not None
        else None
    ) or await UserService(db).get_display_name(sale.created_by)
    content = build_receipt_pdf(sale, store, logo=logo, seller_name=seller_name)
    filename = f"recu-{sale.receipt_number or sale.id}.pdf"
    return Response(
        content=content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
