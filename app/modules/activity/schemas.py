"""Schémas du module activity (journal d'activité de la boutique, ADR-0019)."""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.core.attribution import OperationAuthor


class ActivityEvent(StrEnum):
    """Événements du journal. Jamais de PIN, de mot de passe ni de secret."""

    DEVICE_ENROLLED = "device_enrolled"
    DEVICE_REVOKED = "device_revoked"
    DEVICE_REFRESH_REUSE = "device_refresh_reuse"
    MEMBER_ACTIVATED = "member_activated"
    MEMBER_CREATED = "member_created"
    MEMBER_RENAMED = "member_renamed"
    MEMBER_ROLE_CHANGED = "member_role_changed"
    MEMBER_DISABLED = "member_disabled"
    MEMBER_REACTIVATED = "member_reactivated"
    # Déclassement de formule (phase 7b, §9.8) : acteur NULL (système).
    MEMBERS_PLAN_SUSPENDED = "members_plan_suspended"
    MEMBERS_PLAN_RESTORED = "members_plan_restored"
    OWNER_PIN_INITIALIZED = "owner_pin_initialized"
    PIN_CHANGED = "pin_changed"
    PIN_RESET = "pin_reset"
    PIN_BLOCKED = "pin_blocked"
    # Opération créée alors que l'appareil savait (désactivation, révocation) :
    # app modifiée ou défaillante (§9.4, s > h1).
    ATTRIBUTION_ANOMALY = "attribution_anomaly"
    # Catalogue (phase 9) : écrits par trigger (migration c0c200c8fae6).
    PRODUCT_CREATED = "product_created"
    PRODUCT_UPDATED = "product_updated"
    PRODUCT_DELETED = "product_deleted"
    PRODUCT_RESTORED = "product_restored"
    CATEGORY_CREATED = "category_created"
    CATEGORY_UPDATED = "category_updated"
    CATEGORY_DELETED = "category_deleted"
    CATEGORY_RESTORED = "category_restored"
    # Appareil (phase 9) : mis en file par l'app, POST /sync/activity.
    OPERATOR_SWITCHED = "operator_switched"
    PIN_LOCKED = "pin_locked"
    CASH_HANDOVER_SKIPPED = "cash_handover_skipped"


# --- Événements de l'appareil (POST /sync/activity) ---------------------------
# `details` en liste blanche stricte : aucun autre champ n'est accepté.


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OperatorSwitchedDetails(_Strict):
    """Opérateur sortant (absent au premier choix de profil)."""

    from_member_id: UUID | None = None


class PinLockedDetails(_Strict):
    """Aucun détail : l'auteur est le membre dont le PIN s'est bloqué."""


class CashHandoverSkippedDetails(_Strict):
    """Passation ignorée : entrant et session de caisse restée ouverte."""

    to_member_id: UUID
    cash_session_id: UUID


class _DeviceEventBase(_Strict):
    # UUID généré par l'app : idempotence.
    id: UUID
    # Auteur, capturé à la création de l'événement (obligatoire : seule l'app
    # Business envoie ces événements).
    author: OperationAuthor
    # Horloge du téléphone, informative.
    occurred_at: datetime


class OperatorSwitchedEvent(_DeviceEventBase):
    """Changement d'opérateur : l'auteur est le membre entrant."""

    event_type: Literal["operator_switched"]
    details: OperatorSwitchedDetails = Field(default_factory=OperatorSwitchedDetails)


class PinLockedEvent(_DeviceEventBase):
    """PIN bloqué hors ligne par le barème local."""

    event_type: Literal["pin_locked"]
    details: PinLockedDetails = Field(default_factory=PinLockedDetails)


class CashHandoverSkippedEvent(_DeviceEventBase):
    """Passation de caisse proposée et ignorée : l'auteur est le sortant."""

    event_type: Literal["cash_handover_skipped"]
    details: CashHandoverSkippedDetails


DeviceEvent = Annotated[
    OperatorSwitchedEvent | PinLockedEvent | CashHandoverSkippedEvent,
    Field(discriminator="event_type"),
]


class ActivityBatchSyncRequest(BaseModel):
    """Lot d'événements de l'appareil, dans l'ordre de leur `device_seq`."""

    events: list[DeviceEvent] = Field(..., min_length=1, max_length=50)


class ActivitySyncResultStatus(StrEnum):
    """Résultat d'un événement poussé."""

    created = "created"
    already_exists = "already_exists"
    # Refus définitif (auteur, cible ou session invalide) : ne pas renvoyer.
    rejected = "rejected"
    # Erreur inattendue : à renvoyer plus tard.
    failed = "failed"


class ActivitySyncResult(BaseModel):
    """Résultat d'un événement."""

    id: UUID
    status: ActivitySyncResultStatus
    error_code: str | None = None
    error: str | None = None


class ActivityBatchSyncResponse(BaseModel):
    """Résultats, dans l'ordre du lot."""

    processed: int
    results: list[ActivitySyncResult]


# --- Consultation (GET /activity) ---------------------------------------------

ActivityKind = Literal[
    "sale",
    "return",
    "cash_movement",
    "cash_open",
    "cash_close",
    "stock_adjustment",
    "event",
]


class ActivityItem(BaseModel):
    """Une ligne de l'activité : opération lue dans sa table, ou événement du journal."""

    kind: ActivityKind
    # Pour `event` : type de l'événement (product_updated, operator_switched…).
    event_type: str | None
    id: UUID
    # Auteur (NULL : ancienne opération, système ou support).
    member_id: UUID | None
    # Membre visé (désactivation, changement d'opérateur…).
    target_member_id: UUID | None
    device_id: UUID | None
    # Heure SERVEUR (tri et filtres).
    at: datetime
    # Horloge du téléphone, informative.
    client_at: datetime | None
    attribution_status: str | None
    amount: Decimal | None
    details: dict[str, Any]


class ActivityPage(BaseModel):
    """Page d'activité, de la plus récente à la plus ancienne."""

    items: list[ActivityItem]
    next_cursor: str | None
    has_more: bool
