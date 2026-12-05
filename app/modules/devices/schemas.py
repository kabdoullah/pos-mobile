"""Schémas du module devices (appareils enregistrés, ADR-0019)."""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class DevicePlatform(StrEnum):
    """Plateforme de l'appareil."""

    ANDROID = "android"
    IOS = "ios"


class DeviceRevokeReason(StrEnum):
    """Motif de révocation d'un enregistrement d'appareil."""

    OWNER_REVOKED = "owner_revoked"
    REFRESH_REUSE = "refresh_reuse"
    PASSWORD_RESET = "password_reset"  # noqa: S105
    UNENROLLED = "unenrolled"
    REPLACED = "replaced"
    INACTIVE = "inactive"


class DeviceInfo(BaseModel):
    """Description de l'appareil envoyée par l'app au login (ou à l'enregistrement)."""

    # Identifiant d'installation de l'app (cash_device_id), non secret.
    installation_id: UUID
    device_name: str = Field(..., min_length=1, max_length=60)
    platform: DevicePlatform
    app_build: int = Field(..., ge=0)

    @field_validator("device_name", mode="before")
    @classmethod
    def _strip_name(cls, v: object) -> object:
        return v.strip() if isinstance(v, str) else v


class DeviceEnrollRequest(BaseModel):
    """Transition : échange d'un ancien refresh JWT contre un enregistrement d'appareil."""

    refresh_token: str = Field(..., max_length=2000)
    device: DeviceInfo


class DeviceRefreshRequest(BaseModel):
    """Renouvellement par le secret de l'appareil (tourné à chaque usage)."""

    device_refresh: str = Field(..., min_length=1, max_length=200)
    # Jeton de la session d'opérateur en cours (même expiré) : renouvelé dans la
    # limite de 12 h depuis le PIN (ADR-0020, TD-8).
    operator_token: str | None = Field(default=None, max_length=4000)
    # Build de l'app installée (versionCode) : tenu à jour pour DEVICES_OUTDATED (§9.7).
    app_build: int | None = Field(default=None, ge=0, lt=2**31)


class EnrolledDevice(BaseModel):
    """Résultat d'un enregistrement ou d'un renouvellement : secret à remettre à l'app."""

    model_config = ConfigDict(frozen=True)

    store_id: UUID
    device_id: UUID
    member_id: UUID
    device_refresh: str


class DeviceResponse(BaseModel):
    """Appareil de la boutique, pour l'écran « Appareils » du propriétaire."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    platform: DevicePlatform
    app_build: int
    enrolled_at: datetime
    last_seen_at: datetime
    revoked_at: datetime | None
    revoke_reason: DeviceRevokeReason | None
    is_current: bool = False
