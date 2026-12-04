"""Schémas du module members (membres d'une boutique, ADR-0019)."""

from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class MemberRole(StrEnum):
    """Rôle d'un membre dans sa boutique (type PostgreSQL member_role)."""

    OWNER = "owner"
    MANAGER = "manager"
    CASHIER = "cashier"


class MemberDisabledReason(StrEnum):
    """Motif de désactivation (type PostgreSQL member_disabled_reason)."""

    MANUAL = "manual"
    PLAN_DOWNGRADE = "plan_downgrade"


# Nom du membre propriétaire quand le compte n'a pas de nom affiché.
OWNER_DEFAULT_NAME = "Propriétaire"


def owner_display_name(user_display_name: str | None) -> str:
    """Nom du membre propriétaire, déduit du nom affiché du compte."""
    name = (user_display_name or "").strip()
    return name or OWNER_DEFAULT_NAME


class Membership(BaseModel):
    """Appartenance active d'un compte à une boutique."""

    model_config = ConfigDict(frozen=True)

    store_id: UUID
    member_id: UUID
    role: MemberRole
