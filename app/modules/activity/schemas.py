"""Schémas du module activity (journal d'activité de la boutique, ADR-0019)."""

from enum import StrEnum


class ActivityEvent(StrEnum):
    """Événements serveur du journal. Jamais de PIN, de mot de passe ni de secret."""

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
