"""Modèles SQLAlchemy du module subscriptions (ADR-0017)."""

from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import UUID as SQLUUID
from sqlalchemy.orm import Mapped, deferred, mapped_column

from app.core.db import Base


class PaymentRequest(Base):
    """Demande de validation d'un paiement Wave manuel.

    Le montant est fixé par le serveur d'après la formule. Seul un admin fait
    passer le statut de `pending` à `approved` ou `rejected`, une seule fois.
    """

    __tablename__ = "payment_requests"
    __table_args__ = (
        CheckConstraint("plan IN ('starter', 'business')", name="chk_payment_requests_plan"),
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')", name="chk_payment_requests_status"
        ),
        CheckConstraint("amount_fcfa > 0", name="chk_payment_requests_amount_positive"),
    )

    id: Mapped[UUID] = mapped_column(SQLUUID(as_uuid=True), primary_key=True, default=uuid4)
    store_id: Mapped[UUID] = mapped_column(
        SQLUUID(as_uuid=True),
        ForeignKey("stores.id", ondelete="CASCADE", name="fk_payment_requests_store"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[UUID | None] = mapped_column(SQLUUID(as_uuid=True), nullable=True)
    plan: Mapped[str] = mapped_column(String(20), nullable=False)
    amount_fcfa: Mapped[int] = mapped_column(Integer, nullable=False)
    sender_phone: Mapped[str] = mapped_column(String(20), nullable=False)
    wave_reference: Mapped[str | None] = mapped_column(String(64), nullable=True)
    paid_on: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="pending")
    rejection_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    reviewed_by_admin_id: Mapped[UUID | None] = mapped_column(
        SQLUUID(as_uuid=True),
        ForeignKey("platform_admins.id", ondelete="SET NULL"),
        nullable=True,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Justificatif facultatif, ré-encodé en WebP sans métadonnées (core/images).
    proof_content: Mapped[bytes | None] = deferred(mapped_column(LargeBinary, nullable=True))
    proof_content_type: Mapped[str | None] = mapped_column(String(30), nullable=True)
    proof_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Subscription(Base):
    """Période d'abonnement activée par un admin (immuable, historique)."""

    __tablename__ = "subscriptions"
    __table_args__ = (
        CheckConstraint("plan IN ('starter', 'business')", name="chk_subscriptions_plan"),
        CheckConstraint("expires_at > starts_at", name="chk_subscriptions_period"),
    )

    id: Mapped[UUID] = mapped_column(SQLUUID(as_uuid=True), primary_key=True, default=uuid4)
    store_id: Mapped[UUID] = mapped_column(
        SQLUUID(as_uuid=True),
        ForeignKey("stores.id", ondelete="CASCADE", name="fk_subscriptions_store"),
        nullable=False,
        index=True,
    )
    plan: Mapped[str] = mapped_column(String(20), nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Unique : une demande n'active jamais deux périodes.
    payment_request_id: Mapped[UUID] = mapped_column(
        SQLUUID(as_uuid=True),
        ForeignKey("payment_requests.id", ondelete="CASCADE", name="fk_subscriptions_request"),
        nullable=False,
        unique=True,
    )
    activated_by_admin_id: Mapped[UUID | None] = mapped_column(
        SQLUUID(as_uuid=True),
        ForeignKey("platform_admins.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class SubscriptionSettings(Base):
    """Réglages de paiement modifiables depuis le backoffice (ligne unique, id = 1).

    Table plateforme : ni store_id ni RLS, lue par tous, écrite par l'admin seul.
    """

    __tablename__ = "subscription_settings"
    __table_args__ = (CheckConstraint("id = 1", name="chk_subscription_settings_single_row"),)

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, default=1)
    wave_receiver_phone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    wave_receiver_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
