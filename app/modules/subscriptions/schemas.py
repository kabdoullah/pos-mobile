"""Schémas Pydantic du module subscriptions (ADR-0017)."""

from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.validators import validate_e164, validate_mobile_number
from app.modules.subscriptions.plans import Feature, Plan

# Délai maximal entre le paiement et la demande : au-delà, on ne retrouve plus
# la transaction dans l'historique Wave.
_MAX_PAYMENT_AGE_DAYS = 31


class SubscriptionStatus(StrEnum):
    """Statut affiché au commerçant (calculé, jamais stocké)."""

    free = "free"
    pending = "pending"
    active = "active"
    rejected = "rejected"
    expired = "expired"


class PlanResponse(BaseModel):
    """Formule telle qu'affichée par l'app."""

    plan: Plan
    name: str
    price_fcfa: int
    duration_months: int = 1
    features: list[Feature]
    highlights: list[str]


class PaymentInstructions(BaseModel):
    """Où envoyer le paiement Wave. `available` faux tant que le numéro n'est pas réglé."""

    available: bool
    wave_receiver_phone: str | None
    wave_receiver_name: str | None


class PlansResponse(BaseModel):
    """Catalogue des formules et instructions de paiement."""

    plans: list[PlanResponse]
    payment: PaymentInstructions
    free_history_days: int


class PaymentRequestCreate(BaseModel):
    """Formulaire de demande de validation (champs multipart)."""

    plan: Literal[Plan.starter, Plan.business]
    amount_fcfa: int = Field(..., gt=0)
    sender_phone: str = Field(..., max_length=20)
    wave_reference: str | None = Field(None, max_length=64)
    paid_on: date

    @field_validator("sender_phone")
    @classmethod
    def check_sender_phone(cls, v: str) -> str:
        return validate_mobile_number(v.strip())

    @field_validator("wave_reference")
    @classmethod
    def normalize_reference(cls, v: str | None) -> str | None:
        stripped = (v or "").strip()
        return stripped or None

    @field_validator("paid_on")
    @classmethod
    def check_paid_on(cls, v: date) -> date:
        today = datetime.now(UTC).date()
        # +1 jour : tolérance de décalage d'horloge du téléphone.
        if v > today + timedelta(days=1):
            raise ValueError("paid_on cannot be in the future")
        if v < today - timedelta(days=_MAX_PAYMENT_AGE_DAYS):
            raise ValueError("paid_on is too old")
        return v


class PaymentRequestResponse(BaseModel):
    """Demande de paiement vue par le commerçant."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    plan: Plan
    amount_fcfa: int
    sender_phone: str
    wave_reference: str | None
    paid_on: date
    status: Literal["pending", "approved", "rejected"]
    rejection_reason: str | None
    has_proof: bool
    created_at: datetime
    reviewed_at: datetime | None


class SubscriptionPeriodResponse(BaseModel):
    """Période d'abonnement activée."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    plan: Plan
    starts_at: datetime
    expires_at: datetime
    created_at: datetime


class MySubscriptionResponse(BaseModel):
    """État d'abonnement de la boutique, avec les droits effectifs."""

    plan: Plan
    status: SubscriptionStatus
    starts_at: datetime | None
    expires_at: datetime | None
    # Fin de la dernière période déjà payée (renouvellements anticipés inclus).
    paid_until: datetime | None
    features: list[Feature]
    history_days: int | None
    latest_request: PaymentRequestResponse | None
    server_time: datetime


class SubscriptionHistoryResponse(BaseModel):
    """Historique des périodes et des demandes."""

    periods: list[SubscriptionPeriodResponse]
    requests: list[PaymentRequestResponse]


# ---------------------------------------------------------------- admin


class AdminPaymentRequestItem(PaymentRequestResponse):
    """Demande vue par l'admin, avec la boutique et le compte."""

    store_id: UUID
    store_name: str
    owner_phone: str | None
    reviewed_by_email: str | None


class AdminStoreSubscription(BaseModel):
    """Abonnement d'une boutique vu par l'admin : état et demandes de paiement."""

    plan: Plan
    status: SubscriptionStatus
    expires_at: datetime | None
    paid_until: datetime | None
    requests: list[PaymentRequestResponse]


class SubscriptionMetrics(BaseModel):
    """Indicateurs d'abonnement de la plateforme (montants en FCFA entiers)."""

    stores_starter: int
    stores_business: int
    payments_pending: int
    payments_approved_30d: int
    revenue_30d_fcfa: int


class AdminPaymentRequestPage(BaseModel):
    """Page de demandes."""

    items: list[AdminPaymentRequestItem]
    total: int


class RecordPayment(PaymentRequestCreate):
    """Paiement reçu sans demande du commerçant, saisi par l'admin.

    `id` est généré par le backoffice : un envoi rejoué n'active qu'un mois.
    """

    id: UUID
    note: str | None = Field(None, max_length=300)

    @field_validator("note")
    @classmethod
    def strip_note(cls, v: str | None) -> str | None:
        return (v or "").strip() or None


class RejectPaymentRequest(BaseModel):
    """Motif de rejet, montré au commerçant."""

    reason: str = Field(..., min_length=3, max_length=500)


class SubscriptionSettingsResponse(BaseModel):
    """Réglages de paiement."""

    model_config = ConfigDict(from_attributes=True)

    wave_receiver_phone: str | None
    wave_receiver_name: str | None
    updated_at: datetime


class SubscriptionSettingsUpdate(BaseModel):
    """Nouveaux réglages de paiement (numéro E.164 du compte Wave qui reçoit)."""

    wave_receiver_phone: str | None = Field(None, max_length=20)
    wave_receiver_name: str | None = Field(None, max_length=100)

    @field_validator("wave_receiver_phone")
    @classmethod
    def check_phone(cls, v: str | None) -> str | None:
        stripped = (v or "").strip()
        return validate_e164(stripped) if stripped else None

    @field_validator("wave_receiver_name")
    @classmethod
    def strip_name(cls, v: str | None) -> str | None:
        stripped = (v or "").strip()
        return stripped or None
