"""Accès aux données du module activity."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import bindparam, select, text
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.activity.models import StoreActivityLog

# Activité = opérations lues dans leurs tables + événements du journal (§11.2 :
# aucune recopie). Heure SERVEUR dans `at` (tri, filtres), horloge du téléphone
# dans `client_at` (informative). Texte fixe : aucun fragment venu du client.
_ACTIVITY_UNION = """
    SELECT 'sale' AS kind, NULL::text AS event_type, id,
           performed_by_member_id AS member_id, NULL::uuid AS target_member_id, device_id,
           synced_at AS at, created_at AS client_at, attribution_status,
           total_amount AS amount,
           jsonb_build_object('receipt_number', receipt_number) AS details
      FROM sales
    UNION ALL
    SELECT 'return', NULL, id, performed_by_member_id, NULL, device_id,
           synced_at, created_at, attribution_status, refund_amount,
           jsonb_build_object('return_number', return_number, 'sale_id', sale_id)
      FROM sale_returns
    UNION ALL
    SELECT 'cash_movement', NULL, id, performed_by_member_id, NULL, device_id,
           synced_at, created_at, attribution_status, amount,
           jsonb_build_object('type', type, 'reason', reason, 'cash_session_id', session_id)
      FROM cash_movements
    UNION ALL
    SELECT 'cash_open', NULL, id, opened_by_member_id, NULL, store_device_id,
           created_at, opened_at, attribution_status, opening_amount, '{}'::jsonb
      FROM cash_sessions
    UNION ALL
    SELECT 'cash_close', NULL, id, closed_by_member_id, NULL, store_device_id,
           closure_recorded_at, closed_at, close_attribution_status, counted_amount,
           jsonb_build_object('discrepancy_amount', discrepancy_amount::text)
      FROM cash_sessions WHERE closure_recorded_at IS NOT NULL
    UNION ALL
    SELECT 'stock_adjustment', NULL, id, performed_by_member_id, NULL, device_id,
           created_at, NULL, NULL, NULL,
           jsonb_build_object('product_id', product_id, 'quantity_delta', quantity_delta,
                              'resulting_stock', resulting_stock, 'reason', reason)
      FROM stock_movements WHERE reason NOT IN ('sale', 'customer_return')
    UNION ALL
    SELECT 'event', event_type, id, actor_member_id, target_member_id, device_id,
           recorded_at, client_occurred_at, attribution_status, NULL, details
      FROM store_activity_log
"""


@dataclass(frozen=True)
class ActivityFilter:
    """Filtres de consultation (tous facultatifs)."""

    member_id: UUID | None = None
    since: datetime | None = None
    until: datetime | None = None
    kinds: tuple[str, ...] = ()


class ActivityRepository:
    """Repository du journal (insertion seule : la table est immuable)."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def add(self, entry: StoreActivityLog) -> None:
        """Ajoute un événement (contexte boutique posé, RLS)."""
        self.db.add(entry)
        await self.db.flush()

    async def exists(self, event_id: UUID) -> bool:
        """Un événement de cet id est déjà dans le journal de la boutique (idempotence)."""
        found = await self.db.scalar(
            select(StoreActivityLog.id).where(StoreActivityLog.id == event_id)
        )
        return found is not None

    async def page(
        self, filters: ActivityFilter, limit: int, before: tuple[datetime, UUID, str] | None
    ) -> list[Row[Any]]:
        """Activité de la boutique (RLS), de la plus récente à la plus ancienne.

        Clé de tri : heure serveur, id, kind (ouverture et clôture d'une même
        session partagent leur id).
        """
        clauses: list[str] = []
        params: dict[str, Any] = {"limit": limit}
        if filters.member_id is not None:
            clauses.append("(member_id = :member_id OR target_member_id = :member_id)")
            params["member_id"] = filters.member_id
        if filters.since is not None:
            clauses.append("at >= :since")
            params["since"] = filters.since
        if filters.until is not None:
            clauses.append("at < :until")
            params["until"] = filters.until
        if filters.kinds:
            clauses.append("kind IN :kinds")
            params["kinds"] = list(filters.kinds)
        if before is not None:
            clauses.append("(at, id, kind) < (:at, :id, :kind)")
            params["at"], params["id"], params["kind"] = before
        where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
        query = text(
            f"SELECT * FROM ({_ACTIVITY_UNION}) AS activity {where}"  # noqa: S608 (texte fixe)
            "ORDER BY at DESC, id DESC, kind DESC LIMIT :limit"
        )
        if filters.kinds:
            query = query.bindparams(bindparam("kinds", expanding=True))
        return list((await self.db.execute(query, params)).all())
