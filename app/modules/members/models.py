"""Modèles SQLAlchemy du module members (ADR-0019).

Les contraintes (unicités partielles, FK composites, cohérence de la
désactivation), la RLS et le trigger anti-DELETE sont définis dans la
migration de803566a021 ; ce modèle n'en reprend que les colonnes.
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import ENUM as PgEnum, UUID as SQLUUID  # noqa: N811
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.modules.members.schemas import MemberDisabledReason, MemberRole

# Types créés par la migration (create_type=False).
member_role_type = PgEnum(*(r.value for r in MemberRole), name="member_role", create_type=False)
member_disabled_reason_type = PgEnum(
    *(r.value for r in MemberDisabledReason), name="member_disabled_reason", create_type=False
)


class StoreMember(Base):
    """Personne qui travaille dans une boutique : propriétaire, gérant ou caissier.

    Un membre peut ne pas avoir de compte (user_id NULL, employé connu par son
    seul PIN). Il n'est jamais supprimé, seulement désactivé : il reste l'auteur
    de l'historique.
    """

    __tablename__ = "store_members"

    id: Mapped[UUID] = mapped_column(SQLUUID(as_uuid=True), primary_key=True, default=uuid4)
    store_id: Mapped[UUID] = mapped_column(
        SQLUUID(as_uuid=True),
        ForeignKey("stores.id", ondelete="RESTRICT", name="fk_store_members_store"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[UUID | None] = mapped_column(
        SQLUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL", name="fk_store_members_user"),
        nullable=True,
    )
    display_name: Mapped[str] = mapped_column(String(80), nullable=False)
    role: Mapped[str] = mapped_column(member_role_type, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # stores.roster_version au dernier changement de ce membre.
    roster_version: Mapped[int] = mapped_column(BigInteger, nullable=False)

    # PIN (ADR-0020) : Argon2id d'un HMAC poivré ; NULL = PIN à définir.
    pin_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    credential_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pin_failed_count: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)
    pin_locked_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Code d'activation à usage unique (TD-1) : SHA-256, 24 h, 5 essais.
    activation_code_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    activation_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    activation_failed_count: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=0)

    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    disabled_roster_version: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    disabled_reason: Mapped[str | None] = mapped_column(member_disabled_reason_type, nullable=True)
    disabled_by_member_id: Mapped[UUID | None] = mapped_column(SQLUUID(as_uuid=True), nullable=True)
    created_by_member_id: Mapped[UUID | None] = mapped_column(SQLUUID(as_uuid=True), nullable=True)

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
        return f"<StoreMember id={self.id} role={self.role}>"
