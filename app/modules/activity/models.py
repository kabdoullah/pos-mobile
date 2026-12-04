"""Modèles SQLAlchemy du module activity.

store_activity_log est immuable (trigger : ni UPDATE ni DELETE, sauf purge_store).
Contraintes et RLS : migration 1bb4101967a3.
"""

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, DateTime, String, func
from sqlalchemy.dialects.postgresql import JSONB, UUID as SQLUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class StoreActivityLog(Base):
    """Événement du journal d'activité d'une boutique (horloge serveur)."""

    __tablename__ = "store_activity_log"

    id: Mapped[UUID] = mapped_column(SQLUUID(as_uuid=True), primary_key=True, default=uuid4)
    store_id: Mapped[UUID] = mapped_column(SQLUUID(as_uuid=True), nullable=False)
    # NULL : support plateforme ou système.
    actor_member_id: Mapped[UUID | None] = mapped_column(SQLUUID(as_uuid=True), nullable=True)
    target_member_id: Mapped[UUID | None] = mapped_column(SQLUUID(as_uuid=True), nullable=True)
    device_id: Mapped[UUID | None] = mapped_column(SQLUUID(as_uuid=True), nullable=True)
    device_seq: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    attribution_status: Mapped[str] = mapped_column(String(16), nullable=False, default="verified")
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    client_occurred_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
