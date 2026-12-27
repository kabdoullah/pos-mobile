"""Accès aux données du module inventory."""

from datetime import datetime
from typing import TypedDict
from uuid import UUID

from sqlalchemy import ColumnElement, and_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.pagination import decode_cursor
from app.modules.inventory.models import StockMovement
from app.modules.inventory.schemas import StockMovementReason


class _CursorData(TypedDict):
    id: UUID
    created_at: datetime


def _parse_cursor(cursor: str) -> _CursorData | None:
    """Décode et valide un cursor opaque. Retourne None si invalide."""
    raw = decode_cursor(cursor)
    if raw is None:
        return None
    try:
        return _CursorData(
            id=UUID(str(raw["id"])),
            created_at=datetime.fromisoformat(str(raw["created_at"])),
        )
    except (KeyError, ValueError):
        return None


def _is_initial_stock() -> ColumnElement[bool]:
    """Vrai pour le stock de départ d'un produit.

    Mouvement `catalog_update` parti de zéro (quantité = stock obtenu), sans
    aucun mouvement plus ancien du même produit : un passage de 0 à 24 garde
    donc son motif. S'appuie sur idx_stock_movements_store_product_created_at.
    """
    older = aliased(StockMovement)
    has_older = (
        select(older.id)
        .where(
            older.store_id == StockMovement.store_id,
            older.product_id == StockMovement.product_id,
            tuple_(older.created_at, older.id) < tuple_(StockMovement.created_at, StockMovement.id),
        )
        .exists()
    )
    return and_(
        StockMovement.reason == StockMovementReason.catalog_update.value,
        StockMovement.quantity_delta.is_not(None),
        StockMovement.quantity_delta == StockMovement.resulting_stock,
        ~has_older,
    )


class InventoryRepository:
    """Repository pour l'entité StockMovement."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def create(self, movement: StockMovement) -> StockMovement:
        """Crée et persiste un mouvement de stock."""
        self.db.add(movement)
        await self.db.flush()
        await self.db.refresh(movement)
        return movement

    async def list_movements(
        self,
        store_id: UUID,
        product_id: UUID | None = None,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[list[tuple[StockMovement, bool]], bool]:
        """Liste les mouvements de stock avec pagination cursor-based.

        Tri par (created_at DESC, id DESC). Retourne (items, has_more) ;
        chaque item est (mouvement, stock de départ ?).
        """
        stmt = select(StockMovement, _is_initial_stock()).where(StockMovement.store_id == store_id)

        if product_id is not None:
            stmt = stmt.where(StockMovement.product_id == product_id)

        if cursor:
            parsed = _parse_cursor(cursor)
            if parsed is not None:
                stmt = stmt.where(
                    tuple_(StockMovement.created_at, StockMovement.id)
                    < (parsed["created_at"], parsed["id"])
                )

        stmt = stmt.order_by(StockMovement.created_at.desc(), StockMovement.id.desc()).limit(
            limit + 1
        )

        result = await self.db.execute(stmt)
        rows = [(movement, bool(is_initial)) for movement, is_initial in result.all()]

        has_more = len(rows) > limit
        if has_more:
            rows = rows[:limit]

        return rows, has_more
