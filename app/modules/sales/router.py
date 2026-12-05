"""Routes du module sales."""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Query, Response, status

from app.core.db import TenantDbSession
from app.core.dependencies import CurrentStoreId, CurrentUserId, permission
from app.core.exceptions import NotFoundError
from app.core.pagination import CursorPage
from app.core.permissions import Permission
from app.modules.auth.service import UserService
from app.modules.cash_register.service import CashSessionService
from app.modules.sales.receipt_pdf import build_receipt_pdf
from app.modules.sales.schemas import DailySalesSummary, SaleCreate, SaleResponse
from app.modules.sales.service import SaleService
from app.modules.stores.service import StoreService
from app.modules.subscriptions.service import SubscriptionService

router = APIRouter()


@router.post(
    "",
    response_model=SaleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Enregistrer une vente",
    dependencies=[permission(Permission.SALES_CREATE)],
)
async def create_sale(
    payload: SaleCreate,
    db: TenantDbSession,
    store_id: CurrentStoreId,
    user_id: CurrentUserId,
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
    sale, _ = await SaleService(db).create_sale(store_id, payload, user_id)
    return SaleResponse.model_validate(sale)


@router.get(
    "",
    response_model=CursorPage[SaleResponse],
    summary="Lister les ventes",
    dependencies=[permission(Permission.SALES_VIEW_ALL)],
)
async def list_sales(
    db: TenantDbSession,
    store_id: CurrentStoreId,
    cursor: str | None = Query(None),
    limit: int = Query(50, ge=1, le=100),
    date_from: datetime | None = Query(None),
    date_to: datetime | None = Query(None),
) -> CursorPage[SaleResponse]:
    """Liste paginée des ventes de la boutique, triées par date décroissante.

    Formule gratuite : limitée aux 30 derniers jours (ADR-0017).
    """
    floor = await SubscriptionService(db).history_start(store_id)
    if floor is not None and (date_from is None or date_from < floor):
        date_from = floor
    return await SaleService(db).list_sales(
        store_id=store_id, cursor=cursor, limit=limit, date_from=date_from, date_to=date_to
    )


# IMPORTANT : route statique avant /{sale_id} pour éviter que FastAPI
# tente de parser "today" comme un UUID.
@router.get(
    "/today/summary",
    response_model=DailySalesSummary,
    summary="Résumé du jour",
    dependencies=[permission(Permission.SALES_VIEW_ALL)],
)
async def get_today_summary(
    db: TenantDbSession,
    store_id: CurrentStoreId,
) -> DailySalesSummary:
    """Résumé agrégé des ventes du jour (total, par moyen de paiement, top produits)."""
    return await SaleService(db).get_today_summary(store_id=store_id)


@router.get(
    "/{sale_id}",
    response_model=SaleResponse,
    summary="Récupérer une vente",
    dependencies=[permission(Permission.SALES_VIEW_ALL)],
)
async def get_sale(
    sale_id: UUID,
    db: TenantDbSession,
    _store_id: CurrentStoreId,
) -> SaleResponse:
    """Retourne une vente par son id. 404 si introuvable."""
    sale = await SaleService(db).get_sale(sale_id)
    return SaleResponse.model_validate(sale)


@router.get(
    "/{sale_id}/receipt",
    summary="Télécharger le reçu PDF d'une vente",
    responses={
        status.HTTP_200_OK: {
            "description": "Reçu PDF de la vente.",
            "content": {"application/pdf": {"schema": {"type": "string", "format": "binary"}}},
        },
    },
    dependencies=[permission(Permission.SALES_VIEW_ALL)],
)
async def download_sale_receipt(
    sale_id: UUID,
    db: TenantDbSession,
    store_id: CurrentStoreId,
) -> Response:
    """Génère un reçu PDF (format ticket de caisse) pour une vente. 404 si introuvable."""
    sale = await SaleService(db).get_sale(sale_id)
    stores = StoreService(db)
    store = await stores.get_by_id(store_id)
    logo = await stores.get_logo_content(store.id)
    seller_name = await UserService(db).get_display_name(sale.created_by)
    content = build_receipt_pdf(sale, store, logo=logo, seller_name=seller_name)
    filename = f"recu-{sale.receipt_number or sale.id}.pdf"
    return Response(
        content=content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
