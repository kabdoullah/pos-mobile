"""Logique métier du module sales."""

from datetime import datetime
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.attribution import Actor, operation_columns
from app.core.exceptions import NotFoundError
from app.core.pagination import CursorPage, encode_cursor
from app.core.permissions import Permission
from app.modules.attribution.service import AttributionService
from app.modules.catalog.repository import ProductRepository
from app.modules.inventory.service import InventoryService
from app.modules.sales.models import Sale, SaleItem
from app.modules.sales.repository import SaleRepository
from app.modules.sales.schemas import (
    DailySalesSummary,
    PaymentMethodSummary,
    SaleCreate,
    SaleResponse,
    SessionSalesTotals,
    TopProduct,
)

_TZ_ABIDJAN = ZoneInfo("Africa/Abidjan")

logger = structlog.get_logger()


class SaleService:
    """Service métier de la gestion des ventes."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = SaleRepository(db)
        self.product_repo = ProductRepository(db)
        self.inventory_service = InventoryService(db)

    async def create_sale(
        self,
        store_id: UUID,
        payload: SaleCreate,
        user_id: UUID | None = None,
        *,
        actor: Actor | None = None,
    ) -> tuple[Sale, bool]:
        """Crée une vente de manière idempotente.

        Retourne (sale, was_created). was_created=False si la vente existait déjà.
        Si un product_id n'existe plus côté serveur, forçe product_id=NULL
        mais conserve le snapshot (nom + prix) tel qu'envoyé par le client.
        Avec `actor` (requête HTTP), l'auteur est contrôlé après l'idempotence
        (§9.5) : un renvoi n'est jamais refusé. Sans `actor` (appel interne),
        aucune colonne d'auteur.
        """
        existing = await self.repo.get_by_id(payload.id)
        if existing is not None:
            return existing, False
        author = (
            await AttributionService(self.db).resolve(
                actor, payload.author, Permission.SALES_CREATE
            )
            if actor is not None
            else None
        )

        items: list[SaleItem] = []
        for item_payload in payload.items:
            resolved_product_id: UUID | None = item_payload.product_id
            if item_payload.product_id is not None:
                product = await self.product_repo.get_active_by_id(
                    item_payload.product_id, store_id
                )
                if product is None:
                    logger.warning(
                        "Product referenced in sale no longer exists, setting product_id to NULL",
                        product_id=str(item_payload.product_id),
                        sale_id=str(payload.id),
                    )
                    resolved_product_id = None

            items.append(
                SaleItem(
                    id=item_payload.id or uuid4(),
                    product_id=resolved_product_id,
                    product_name_at_sale=item_payload.product_name_at_sale,
                    unit_price_at_sale=item_payload.unit_price_at_sale,
                    quantity=item_payload.quantity,
                    line_total=item_payload.line_total,
                    purchase_price_at_sale=item_payload.purchase_price_at_sale,
                    discount_type=item_payload.discount_type,
                    discount_value=item_payload.discount_value,
                    discount_amount=item_payload.discount_amount,
                )
            )

        sale = Sale(
            id=payload.id,
            store_id=store_id,
            total_amount=payload.total_amount,
            vat_amount=payload.vat_amount,
            payment_method=payload.payment_method.value,
            cash_amount=payload.cash_amount,
            mobile_money_amount=payload.mobile_money_amount,
            created_at=payload.created_at,
            discount_type=payload.discount_type,
            discount_value=payload.discount_value,
            discount_amount=payload.discount_amount,
            created_by=user_id,
            cash_session_id=payload.cash_session_id,
            **operation_columns(author),
        )

        created_sale, was_created = await self.repo.create_sale_atomic(sale, items)

        if was_created:
            resolved_items = [
                (item.product_id, item.quantity) for item in items if item.product_id is not None
            ]
            await self.inventory_service.record_sale_movements(
                store_id, created_sale.id, resolved_items, user_id, author
            )

        return created_sale, was_created

    async def get_sale(self, sale_id: UUID) -> Sale:
        """Retourne une vente par id ou lève NotFoundError."""
        sale = await self.repo.get_by_id(sale_id)
        if sale is None:
            raise NotFoundError("Sale not found.")
        return sale

    @staticmethod
    def today_start() -> datetime:
        """Début du jour en cours, fuseau Africa/Abidjan."""
        now = datetime.now(_TZ_ABIDJAN)
        return now.replace(hour=0, minute=0, second=0, microsecond=0)

    async def get_sale_for_update(self, sale_id: UUID) -> Sale | None:
        """Vente avec ses lignes, verrouillée jusqu'à la fin de la transaction."""
        return await self.repo.get_by_id_for_update(sale_id)

    async def cash_totals_for_session(self, session_id: UUID) -> SessionSalesTotals:
        """Part espèces, nombre et part mobile money des ventes d'une session."""
        cash, cash_count, mobile_money = await self.repo.cash_totals_for_session(session_id)
        return SessionSalesTotals(cash=cash, cash_count=cash_count, mobile_money=mobile_money)

    async def list_sales(
        self,
        store_id: UUID,
        cursor: str | None,
        limit: int,
        date_from: datetime | None,
        date_to: datetime | None,
        member_id: UUID | None = None,
    ) -> CursorPage[SaleResponse]:
        """Liste paginée des ventes de la boutique (d'un membre si `member_id`)."""
        rows, has_more = await self.repo.list_sales(
            store_id=store_id,
            cursor=cursor,
            limit=limit,
            date_from=date_from,
            date_to=date_to,
            member_id=member_id,
        )
        items = [SaleResponse.model_validate(s) for s in rows]
        next_cursor: str | None = None
        if has_more and rows:
            last = rows[-1]
            next_cursor = encode_cursor(
                {"id": str(last.id), "created_at": last.created_at.isoformat()}
            )
        return CursorPage(items=items, next_cursor=next_cursor, has_more=has_more)

    async def get_today_summary(
        self, store_id: UUID, member_id: UUID | None = None
    ) -> DailySalesSummary:
        """Résumé des ventes du jour dans le fuseau Africa/Abidjan (d'un membre si `member_id`)."""
        today = datetime.now(_TZ_ABIDJAN).date()
        raw = await self.repo.get_daily_summary(
            store_id=store_id, target_date=today, member_id=member_id
        )

        by_payment_method = {
            row["payment_method"]: PaymentMethodSummary(
                amount=row["amount"],
                count=row["count"],
            )
            for row in raw["by_payment_method"]
        }

        top_products = [
            TopProduct(
                product_name=row["product_name"],
                quantity_sold=row["quantity_sold"],
                revenue=row["revenue"],
            )
            for row in raw["top_products"]
        ]

        return DailySalesSummary(
            date=today,
            total_amount=raw["total_amount"],
            sales_count=raw["sales_count"],
            by_payment_method=by_payment_method,
            top_products=top_products,
        )
