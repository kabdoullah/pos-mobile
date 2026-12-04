"""Exceptions métier du module devices."""

from app.core.exceptions import ConflictError, ForbiddenError


class OwnerRequiredError(ForbiddenError):
    """Seul le propriétaire gère les appareils (DM-7)."""

    code = "OWNER_REQUIRED"

    def __init__(self) -> None:
        super().__init__("Only the store owner can manage devices.")


class CashSessionOpenOnDeviceError(ConflictError):
    """Retrait de l'appareil refusé : une caisse y est ouverte."""

    code = "CASH_SESSION_OPEN"

    def __init__(self) -> None:
        super().__init__("Close the cash session open on this device first.")
