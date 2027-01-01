"""Accès données du module subscriptions (ADR-0017)."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.subscriptions.models import PaymentRequest, Subscription, SubscriptionSettings


class SubscriptionRepository:
    """Requêtes sur les abonnements, demandes de paiement et réglages."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def get_settings(self) -> SubscriptionSettings:
        """Ligne unique des réglages (créée par la migration)."""
        return (await self.db.execute(select(SubscriptionSettings))).scalar_one()

    async def periods_covering(self, store_id: UUID, moment: datetime) -> list[Subscription]:
        """Périodes actives à [moment]."""
        rows = await self.db.execute(
            select(Subscription).where(
                Subscription.store_id == store_id,
                Subscription.starts_at <= moment,
                Subscription.expires_at > moment,
            )
        )
        return list(rows.scalars())

    async def list_periods(self, store_id: UUID) -> list[Subscription]:
        """Toutes les périodes, de la plus récente à la plus ancienne."""
        rows = await self.db.execute(
            select(Subscription)
            .where(Subscription.store_id == store_id)
            .order_by(Subscription.expires_at.desc())
        )
        return list(rows.scalars())

    async def latest_expiry(self, store_id: UUID) -> datetime | None:
        """Fin de la période payée la plus lointaine."""
        return (
            await self.db.execute(
                select(func.max(Subscription.expires_at)).where(Subscription.store_id == store_id)
            )
        ).scalar_one_or_none()

    async def list_requests(self, store_id: UUID) -> list[PaymentRequest]:
        """Demandes de la boutique, de la plus récente à la plus ancienne."""
        rows = await self.db.execute(
            select(PaymentRequest)
            .where(PaymentRequest.store_id == store_id)
            .order_by(PaymentRequest.created_at.desc())
        )
        return list(rows.scalars())

    async def has_pending_request(self, store_id: UUID) -> bool:
        """Vrai si une demande attend déjà une validation."""
        found = await self.db.execute(
            select(PaymentRequest.id).where(
                PaymentRequest.store_id == store_id, PaymentRequest.status == "pending"
            )
        )
        return found.first() is not None

    async def get_request(
        self, request_id: UUID, *, for_update: bool = False
    ) -> PaymentRequest | None:
        """Demande par id (visible selon le RLS), verrouillée si [for_update]."""
        stmt = select(PaymentRequest).where(PaymentRequest.id == request_id)
        if for_update:
            stmt = stmt.with_for_update()
        return (await self.db.execute(stmt)).scalar_one_or_none()

    async def lock_store(self, store_id: UUID) -> bool:
        """Verrouille la boutique pour la transaction ; faux si elle n'existe pas."""
        row = await self.db.execute(
            text("SELECT id FROM stores WHERE id = :sid FOR UPDATE"), {"sid": store_id}
        )
        return row.first() is not None

    async def get_proof(self, request_id: UUID) -> tuple[bytes, str, str] | None:
        """Justificatif (contenu, type, sha256) d'une demande visible, ou None."""
        row = (
            await self.db.execute(
                select(
                    PaymentRequest.proof_content,
                    PaymentRequest.proof_content_type,
                    PaymentRequest.proof_sha256,
                ).where(PaymentRequest.id == request_id)
            )
        ).first()
        if row is None or row[0] is None:
            return None
        return bytes(row[0]), str(row[1]), str(row[2])

    async def admin_list_requests(
        self, *, status: str | None, limit: int, offset: int
    ) -> tuple[list[dict[str, Any]], int]:
        """Demandes de toutes les boutiques (session admin).

        En attente : les plus anciennes d'abord (file de traitement).
        """
        where = "WHERE pr.status = :status" if status else ""
        order = "pr.created_at ASC" if status == "pending" else "pr.created_at DESC"
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if status:
            params["status"] = status
        total = (
            await self.db.execute(
                text(f"SELECT count(*) FROM payment_requests pr {where}"),  # noqa: S608
                params,
            )
        ).scalar_one()
        rows = await self.db.execute(
            text(
                f"""
                SELECT pr.id, pr.plan, pr.amount_fcfa, pr.sender_phone, pr.wave_reference,
                       pr.paid_on, pr.status, pr.rejection_reason,
                       pr.proof_sha256 IS NOT NULL AS has_proof,
                       pr.created_at, pr.reviewed_at,
                       pr.store_id, s.name AS store_name, u.phone_number AS owner_phone,
                       a.email AS reviewed_by_email
                FROM payment_requests pr
                JOIN stores s ON s.id = pr.store_id
                LEFT JOIN users u ON u.id = s.owner_id
                LEFT JOIN platform_admins a ON a.id = pr.reviewed_by_admin_id
                {where}
                ORDER BY {order}, pr.id
                LIMIT :limit OFFSET :offset
                """  # noqa: S608 — fragments constants, valeurs bindées
            ),
            params,
        )
        return [dict(r) for r in rows.mappings()], int(total)

    async def all_periods_covering(self, moment: datetime) -> list[Subscription]:
        """Périodes actives à [moment], toutes boutiques (session admin)."""
        rows = await self.db.execute(
            select(Subscription).where(
                Subscription.starts_at <= moment, Subscription.expires_at > moment
            )
        )
        return list(rows.scalars())

    async def payment_stats(self, since: datetime) -> dict[str, int]:
        """Demandes en attente, et paiements validés depuis [since] (session admin)."""
        approved = (PaymentRequest.status == "approved") & (PaymentRequest.reviewed_at >= since)
        row = (
            await self.db.execute(
                select(
                    func.count().filter(PaymentRequest.status == "pending").label("pending"),
                    func.count().filter(approved).label("approved"),
                    func.coalesce(func.sum(PaymentRequest.amount_fcfa).filter(approved), 0).label(
                        "revenue"
                    ),
                )
            )
        ).one()
        return {"pending": row.pending, "approved": row.approved, "revenue": int(row.revenue)}

    async def store_owner(self, store_id: UUID) -> dict[str, Any] | None:
        """Nom de la boutique et compte propriétaire (pour le journal admin)."""
        row = (
            (
                await self.db.execute(
                    text(
                        "SELECT s.name AS store_name, u.id AS user_id, u.phone_number AS user_phone "
                        "FROM stores s LEFT JOIN users u ON u.id = s.owner_id WHERE s.id = :sid"
                    ),
                    {"sid": store_id},
                )
            )
            .mappings()
            .first()
        )
        return dict(row) if row is not None else None
