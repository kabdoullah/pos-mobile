"""Schémas du module activity (journal d'activité de la boutique, ADR-0019)."""

from enum import StrEnum


class ActivityEvent(StrEnum):
    """Événements serveur du journal. Jamais de PIN, de mot de passe ni de secret."""

    DEVICE_ENROLLED = "device_enrolled"
    DEVICE_REVOKED = "device_revoked"
    DEVICE_REFRESH_REUSE = "device_refresh_reuse"
