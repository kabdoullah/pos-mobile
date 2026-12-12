"""Schémas du module attribution (phase 6b)."""

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel


class OperationToReview(BaseModel):
    """Opération acceptée en fenêtre hors ligne (`offline_window`, §9.4)."""

    kind: Literal["sale", "return", "cash_movement", "cash_open", "cash_close"]
    # Vente, retour, mouvement, ou session de caisse (ouverture, clôture).
    id: UUID
    member_id: UUID | None
    device_id: UUID | None
    device_seq: int | None
    # Horloge du téléphone, informative.
    created_at: datetime | None
    amount: Decimal | None
    # Heure serveur de réception (tri).
    received_at: datetime


class OperationsToReview(BaseModel):
    """Page d'opérations à vérifier, de la plus récemment reçue à la plus ancienne."""

    items: list[OperationToReview]
    next_cursor: str | None
    has_more: bool
