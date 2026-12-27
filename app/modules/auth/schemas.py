"""Schémas Pydantic du module auth."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.core.validators import validate_mobile_number
from app.modules.devices.schemas import DeviceInfo
from app.modules.members.schemas import OperatorTokenResponse, RosterDelta

# Stocké en minuscules (contrainte chk_users_email_lowercase) : EmailStr ne met
# en minuscules que le domaine, et les claviers mobiles capitalisent la 1re lettre.
LowerEmailStr = Annotated[EmailStr, AfterValidator(str.lower)]


class RegisterRequest(BaseModel):
    """Payload d'inscription."""

    phone_number: str = Field(..., min_length=8, max_length=20)
    password: str = Field(..., min_length=8, max_length=128)
    # Obligatoire : seul canal de réinitialisation du mot de passe.
    email: LowerEmailStr

    @field_validator("phone_number")
    @classmethod
    def validate_phone_e164(cls, v: str) -> str:
        return validate_mobile_number(v)


class RegisterResponse(BaseModel):
    """Réponse après inscription réussie."""

    user_id: UUID
    phone_number: str
    message: str


class LoginRequest(BaseModel):
    """Payload de connexion."""

    phone_number: str = Field(..., min_length=8, max_length=20)
    password: str = Field(..., min_length=1, max_length=128)
    # Présent (app qui gère les appareils, ADR-0019) : le propriétaire enregistre
    # l'appareil et reçoit un secret d'appareil au lieu d'un refresh JWT.
    device: DeviceInfo | None = None


class RefreshRequest(BaseModel):
    """Payload de renouvellement de token."""

    refresh_token: str


class TokenResponse(BaseModel):
    """Réponse contenant les JWT access et refresh."""

    access_token: str
    # Refresh JWT historique ; absent quand l'appareil est enregistré.
    refresh_token: str | None = None
    token_type: str = "bearer"  # noqa: S105
    expires_in: int  # durée de vie de l'access_token en secondes
    # Appareil enregistré (ADR-0019) : son id et son secret, à garder dans le
    # stockage sécurisé et à présenter à POST /auth/device/refresh.
    device_id: UUID | None = None
    device_refresh: str | None = None
    # Membre de l'appareil : son propriétaire (ADR-0019).
    member_id: UUID | None = None
    # Connexion par mot de passe d'un propriétaire sans PIN (ADR-0022) :
    # autorise seulement POST /members/me/pin/initialize (X-First-Pin-Token),
    # 24 h. À garder dans le stockage sécurisé, à effacer une fois le PIN créé.
    first_pin_token: str | None = None
    # Renouvellement d'une session d'opérateur (`operator_token` envoyé à
    # /auth/device/refresh, ADR-0020) : nouveau jeton d'opérateur, ou motif de
    # fin (`invalid`, `expired`, `member_disabled`, `credential_changed`) :
    # l'app redemande alors le PIN.
    operator: OperatorTokenResponse | None = None
    operator_session_end_reason: str | None = None
    # Renouvellement d'appareil (phase 6, §9.2) : séquence minimale de la
    # prochaine opération. L'app garde max(sa valeur, min_next_seq).
    min_next_seq: int | None = None
    # Renouvellement d'appareil (phase 7, §7.3) : membres changés depuis la
    # version X-Roster-Version annoncée (tous sans en-tête). À appliquer AVANT
    # de pousser la file : un membre désactivé n'opère plus.
    roster: RosterDelta | None = None


class StepUpRequest(BaseModel):
    """Authentification renforcée : mot de passe du compte."""

    password: str = Field(..., min_length=1, max_length=128)


class StepUpResponse(BaseModel):
    """Jeton à présenter dans l'en-tête X-Step-Up-Token (5 min)."""

    step_up_token: str
    expires_in: int


class ForgotPasswordRequest(BaseModel):
    """Demande d'email de réinitialisation."""

    email: EmailStr


class ResetPasswordRequest(BaseModel):
    """Confirmation de réinitialisation avec nouveau mot de passe."""

    token: str
    new_password: str = Field(..., min_length=8, max_length=128)


class VerifyEmailRequest(BaseModel):
    """Confirmation d'adresse email avec le token reçu par email."""

    token: str = Field(..., min_length=1, max_length=256)


class UpdateEmailRequest(BaseModel):
    """Ajout ou correction de l'email du compte ; le mot de passe est revérifié."""

    email: LowerEmailStr
    password: str = Field(..., min_length=1, max_length=128)


class UserMeResponse(BaseModel):
    """Profil de l'utilisateur connecté."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    phone_number: str
    email: str | None
    # None tant que l'email n'est pas vérifié : le reset de mot de passe est alors refusé.
    email_verified_at: datetime | None = None
    display_name: str | None = None


class DeleteAccountRequest(BaseModel):
    """Suppression du compte (ADR-0011) : le mot de passe est revérifié."""

    password: str = Field(..., min_length=1, max_length=128)


class UserMeUpdate(BaseModel):
    """Mise à jour du profil. `display_name` vide ou null = retiré du reçu."""

    display_name: str | None = Field(None, max_length=80)

    @field_validator("display_name", mode="before")
    @classmethod
    def blank_to_none(cls, v: object) -> object:
        if isinstance(v, str):
            v = v.strip()
            return v or None
        return v
