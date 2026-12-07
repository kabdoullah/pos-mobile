"""Schémas du module members (membres d'une boutique, ADR-0019)."""

from datetime import datetime
from enum import StrEnum
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.core.permissions import Permission, Role
from app.modules.members.pin_policy import PIN_PATTERN

# Rôle d'un membre (type PostgreSQL member_role) : défini avec la matrice des
# permissions, dans core (ADR-0021).
MemberRole = Role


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


# PIN : exactement 6 chiffres (DM-1). Jamais journalisé ni renvoyé.
Pin = Annotated[str, Field(pattern=PIN_PATTERN, repr=False)]
# Code d'activation : 8 chiffres (TD-1).
ActivationCode = Annotated[str, Field(pattern=r"^[0-9]{8}$", repr=False)]


class MemberProfile(BaseModel):
    """Profil d'un membre, vu par l'app."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    display_name: str
    role: MemberRole
    # Version du PIN : l'app efface son vérificateur local s'il est plus ancien.
    credential_version: int
    pin_set: bool
    # Clés accordées par le rôle (ADR-0021) : l'app masque le reste, sans matrice locale.
    permissions: list[Permission]


class OperatorLoginRequest(BaseModel):
    """Ouverture d'une session d'opérateur par PIN, sur un appareil enregistré."""

    member_id: UUID
    pin: Pin


class ActivateRequest(BaseModel):
    """Première activation d'un employé : code remis par le propriétaire, puis PIN choisi."""

    member_id: UUID
    activation_code: ActivationCode
    pin: Pin


class PinInitializeRequest(BaseModel):
    """Premier PIN serveur du propriétaire (X-Step-Up-Token requis)."""

    pin: Pin


class PinChangeRequest(BaseModel):
    """Changement de PIN : avec le PIN actuel, ou (propriétaire) avec X-Step-Up-Token."""

    # Pas `Pin | None` : un Field dans un membre d'union perd `repr=False`.
    current_pin: str | None = Field(None, pattern=PIN_PATTERN, repr=False)
    new_pin: Pin


class OperatorTokenResponse(BaseModel):
    """Jeton d'une session d'opérateur (15 min, renouvelable jusqu'à 12 h)."""

    access_token: str
    token_type: str = "bearer"  # noqa: S105
    expires_in: int
    operator_session_expires_at: datetime
    member: MemberProfile
    roster_version: int


class ActivationCodeResponse(BaseModel):
    """Code d'activation, affiché une seule fois au propriétaire."""

    member_id: UUID
    activation_code: str
    expires_at: datetime


# Nom d'un membre : 1 à 80 caractères après suppression des espaces.
MemberName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class EmployeeRole(StrEnum):
    """Rôles attribuables par le propriétaire (il n'y a qu'un propriétaire)."""

    MANAGER = "manager"
    CASHIER = "cashier"


class MemberCreate(BaseModel):
    """Nouvel employé : nom et rôle. Il s'active avec le code renvoyé (TD-1)."""

    display_name: MemberName
    role: EmployeeRole


class MemberUpdate(BaseModel):
    """Modification d'un employé : champs absents inchangés."""

    display_name: MemberName | None = None
    role: EmployeeRole | None = None
    is_active: bool | None = None


class MemberSummary(BaseModel):
    """Membre de la boutique, pour le propriétaire et le delta des appareils.

    Aucun haché, aucun code d'activation.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    display_name: str
    role: MemberRole
    is_active: bool
    disabled_reason: MemberDisabledReason | None
    disabled_at: datetime | None
    activated_at: datetime | None
    pin_set: bool
    # L'app efface le vérificateur local d'un membre si cette version change.
    credential_version: int
    # Version de la liste à laquelle ce membre a changé pour la dernière fois.
    roster_version: int
    created_at: datetime


class MemberCreatedResponse(BaseModel):
    """Employé créé et son code d'activation (affiché une seule fois)."""

    member: MemberSummary
    activation_code: str
    expires_at: datetime


class RosterDelta(BaseModel):
    """Membres changés depuis la version annoncée par l'appareil (tous sans version)."""

    roster_version: int
    members: list[MemberSummary]
