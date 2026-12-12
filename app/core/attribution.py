"""Auteur d'une opération (phase 6 de Business, ADR-0019 §9.1).

Types partagés par les modules qui enregistrent une opération (ventes,
retours, caisse, stock) : code pur, sans import de module.

- `OperationAuthor` : enveloppe envoyée par l'app avec chaque opération,
  capturée sur l'appareil au moment de la création (pas à l'envoi).
- `Actor` : qui fait la requête (compte, boutique, appareil, membre).
- `Author` : auteur retenu par le serveur après contrôle, écrit en base.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

# Séquence entière exacte en JSON (Dart, JavaScript) : < 2^53.
_MAX_SEQ = 2**53


class AuthLevel(StrEnum):
    """Comment l'auteur a été authentifié."""

    SERVER = "server"  # PIN vérifié par le serveur (session d'opérateur en ligne)
    DEVICE = "device"  # PIN vérifié par l'appareil (hors ligne)
    LEGACY = "legacy"  # ancienne app : aucune enveloppe


class AttributionStatus(StrEnum):
    """Qualité de l'attribution (§5.4)."""

    VERIFIED = "verified"
    OFFLINE_WINDOW = "offline_window"
    LEGACY = "legacy"


class OperationAuthor(BaseModel):
    """Enveloppe d'auteur d'une opération (§9.1), absente des anciennes versions de l'app."""

    member_id: UUID
    # Enregistrement d'appareil (store_devices.id) où l'opération a été créée.
    device_id: UUID
    # Compteur strictement croissant de l'appareil (device_state.next_seq).
    device_seq: int = Field(..., gt=0, lt=_MAX_SEQ)
    auth_level: Literal["server", "device"]


@dataclass(frozen=True)
class Actor:
    """Auteur de la requête : compte du jeton, boutique, appareil et membre."""

    user_id: UUID
    store_id: UUID
    device_id: UUID | None
    member_id: UUID | None
    # Rôle du membre, relu en base pour cette requête (ADR-0021).
    role: str | None


@dataclass(frozen=True)
class Author:
    """Auteur retenu pour une opération, après contrôle par le serveur."""

    member_id: UUID | None
    device_id: UUID | None
    device_seq: int | None
    auth_level: AuthLevel
    status: AttributionStatus


def operation_columns(author: Author | None) -> dict[str, object]:
    """Colonnes d'auteur d'une vente ou d'un retour (toutes NULL sans auteur)."""
    if author is None:
        return {}
    return {
        "performed_by_member_id": author.member_id,
        "device_id": author.device_id,
        "device_seq": author.device_seq,
        "auth_level": author.auth_level.value,
        "attribution_status": author.status.value,
    }


def classify(seq: int, h0: int, h1: int | None) -> AttributionStatus | None:
    """Classement d'une opération face à un événement (désactivation, révocation, §9.4).

    `h0` : séquence atteinte par l'appareil avant l'événement ; `h1` : séquence
    au premier contact où l'appareil le connaissait (None : pas encore).
    None signifie « refusée » : l'appareil savait. Aucune horloge du téléphone.
    """
    if seq <= h0:
        return AttributionStatus.VERIFIED
    if h1 is None or seq <= h1:
        return AttributionStatus.OFFLINE_WINDOW
    return None
