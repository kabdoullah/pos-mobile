"""Exceptions métier du module members (PIN, ADR-0020).

Les codes sont stables : l'app les traduit (docs/error-mapping.md). Un PIN
faux répond 403, pas 401 : un 401 ferait rafraîchir le jeton et renvoyer le
même PIN, comptant deux échecs.
"""

from app.core.exceptions import ConflictError, ForbiddenError, ValidationError


class PinInvalidError(ForbiddenError):
    """PIN faux, ou membre inconnu ou désactivé (réponse identique)."""

    code = "PIN_INVALID"

    def __init__(self, locked_for_seconds: int | None = None) -> None:
        details = {"retry_after_seconds": str(locked_for_seconds)} if locked_for_seconds else None
        super().__init__("Invalid PIN.", details=details)


class PinBlockedError(ForbiddenError):
    """10 échecs : PIN bloqué jusqu'à sa réinitialisation (propriétaire : mot de passe)."""

    code = "PIN_BLOCKED"

    def __init__(self) -> None:
        super().__init__("PIN blocked. It must be reset.")


class PinNotSetError(ForbiddenError):
    """Le membre n'a pas encore de PIN (activation ou initialisation requise)."""

    code = "PIN_NOT_SET"

    def __init__(self) -> None:
        super().__init__("This member has no PIN yet.")


class PinAlreadySetError(ConflictError):
    """Initialisation refusée : le PIN existe déjà (le changer par PUT /members/me/pin)."""

    code = "PIN_ALREADY_SET"

    def __init__(self) -> None:
        super().__init__("PIN already set.")


class PinTooWeakError(ValidationError):
    """PIN trop prévisible (règles R1 à R6)."""

    code = "PIN_TOO_WEAK"

    def __init__(self, reason: str) -> None:
        super().__init__("PIN too weak.", field="pin", details={"reason": reason})


class ActivationInvalidError(ForbiddenError):
    """Code d'activation faux, expiré, déjà utilisé ou d'un autre membre (réponse identique)."""

    code = "ACTIVATION_INVALID"

    def __init__(self) -> None:
        super().__init__("Invalid or expired activation code.")


class OwnerPinMigrationRequiredError(ConflictError):
    """Création d'un employé refusée : le propriétaire n'a pas encore de PIN à 6 chiffres (RC-1)."""

    code = "OWNER_PIN_MIGRATION_REQUIRED"

    def __init__(self) -> None:
        super().__init__("Set the owner's PIN before adding employees.")


class DevicesOutdatedError(ConflictError):
    """Un appareil actif de la boutique a une app qui ne gère pas les membres (§9.7)."""

    code = "DEVICES_OUTDATED"

    def __init__(self, count: int) -> None:
        super().__init__(
            "Update the app on every device before adding employees.",
            details={"outdated_devices": str(count)},
        )


class MemberNameTakenError(ConflictError):
    """Un membre actif de la boutique porte déjà ce nom."""

    code = "MEMBER_NAME_TAKEN"

    def __init__(self) -> None:
        super().__init__("An active member already has this name.", field="display_name")


class OwnerNotEditableError(ForbiddenError):
    """Le propriétaire ne se modifie pas par la gestion des membres."""

    code = "OWNER_NOT_EDITABLE"

    def __init__(self) -> None:
        super().__init__("The owner cannot be changed here.")
