"""Modèles SQLAlchemy du module devices (ADR-0019).

Contraintes (FK composites vers store_members, unicité de l'installation
active), RLS : migration 1bb4101967a3.
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.dialects.postgresql import UUID as SQLUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class StoreDevice(Base):
    """Un enregistrement d'appareil : une ligne par enregistrement, id attribué par le serveur.

    Réenregistrer la même installation crée une nouvelle ligne et révoque
    l'ancienne. Le secret de rafraîchissement n'est stocké que haché.
    """

    __tablename__ = "store_devices"

    id: Mapped[UUID] = mapped_column(SQLUUID(as_uuid=True), primary_key=True, default=uuid4)
    store_id: Mapped[UUID] = mapped_column(
        SQLUUID(as_uuid=True),
        ForeignKey("stores.id", ondelete="RESTRICT", name="fk_store_devices_store"),
        nullable=False,
        index=True,
    )
    installation_id: Mapped[UUID] = mapped_column(SQLUUID(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    platform: Mapped[str] = mapped_column(String(16), nullable=False)
    app_build: Mapped[int] = mapped_column(Integer, nullable=False)
    enrolled_by_member_id: Mapped[UUID] = mapped_column(SQLUUID(as_uuid=True), nullable=False)
    enrolled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # SHA-256 hex du secret courant et du précédent (toléré pendant la période de grâce).
    refresh_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    refresh_prev_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    refresh_rotated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by_member_id: Mapped[UUID | None] = mapped_column(SQLUUID(as_uuid=True), nullable=True)
    revoke_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Dernière séquence annoncée par l'appareil (X-Device-Seq-Head, phase 6).
    last_seq_head: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    def __repr__(self) -> str:
        return f"<StoreDevice id={self.id} revoked={self.revoked_at is not None}>"
