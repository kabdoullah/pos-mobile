"""Exceptions métier et handlers FastAPI."""

import logging
from collections.abc import Sequence
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError as PydanticValidationError

from app.core.config import settings

logger = logging.getLogger(__name__)


class AppError(Exception):
    """Exception de base pour les erreurs métier."""

    status_code: int = status.HTTP_400_BAD_REQUEST
    code: str = "APP_ERROR"

    def __init__(
        self,
        message: str,
        field: str | None = None,
        details: dict[str, str] | None = None,
    ) -> None:
        self.message = message
        self.field = field
        self.details = details
        super().__init__(message)


class NotFoundError(AppError):
    """Ressource non trouvée."""

    status_code = status.HTTP_404_NOT_FOUND
    code = "NOT_FOUND"


class UnauthorizedError(AppError):
    """JWT manquant, invalide, ou expiré."""

    status_code = status.HTTP_401_UNAUTHORIZED
    code = "UNAUTHORIZED"


class ForbiddenError(AppError):
    """L'utilisateur n'a pas les droits d'accéder à cette ressource."""

    status_code = status.HTTP_403_FORBIDDEN
    code = "FORBIDDEN"


class OperatorSessionRequiredError(ForbiddenError):
    """Jeton d'appareil seul dans une boutique avec employés : ouvrir une session (PIN).

    Phase 7b : seuls la file et la réception des changements restent permises.
    """

    code = "OPERATOR_SESSION_REQUIRED"

    def __init__(self, permission: str) -> None:
        super().__init__("Sign in with your PIN to do this.", details={"permission": permission})


class DeviceRevokedError(UnauthorizedError):
    """Appareil révoqué ou expiré : l'app affiche « Appareil révoqué » et garde sa file."""

    code = "DEVICE_REVOKED"

    def __init__(self) -> None:
        super().__init__("Device is revoked.")


class LegacyRefreshExpiredError(UnauthorizedError):
    """Ancien refresh JWT présenté après la fin de la transition (DM-14)."""

    code = "LEGACY_REFRESH_EXPIRED"

    def __init__(self) -> None:
        super().__init__("Legacy refresh token is no longer accepted. Log in again.")


class DeviceEnrollmentForbiddenError(ForbiddenError):
    """Seul le propriétaire d'une boutique enregistre un appareil (ADR-0019).

    Levée au login après vérification du mot de passe : le login ne la compte
    pas comme un échec.
    """

    code = "DEVICE_ENROLLMENT_FORBIDDEN"

    def __init__(self) -> None:
        super().__init__("Only the store owner can enroll a device.")


class StepUpRequiredError(ForbiddenError):
    """Action sensible sans authentification renforcée valide (X-Step-Up-Token)."""

    code = "STEP_UP_REQUIRED"

    def __init__(self) -> None:
        super().__init__("Step-up authentication required.")


class PermissionDeniedError(ForbiddenError):
    """Le rôle du membre n'accorde pas cette action (ADR-0021).

    L'app recharge alors le profil du membre (`GET /members/me`) : ses
    permissions ont pu changer depuis le dernier chargement.
    """

    code = "PERMISSION_DENIED"

    def __init__(self, permission: str) -> None:
        super().__init__(
            "You do not have permission to do this.", details={"permission": permission}
        )


class AttributionRejectedError(ForbiddenError):
    """Auteur d'une opération refusé par le serveur (phase 6, §9.5).

    Dans un lot de synchro, l'opération est renvoyée `rejected` avec ce code ;
    l'app la place dans « Opérations refusées », sans la renvoyer. `anomaly` :
    détails à journaliser quand l'appareil savait déjà (§9.4, s > h1).
    """

    anomaly: dict[str, str] | None = None


class DeviceMismatchError(AttributionRejectedError):
    """`author.device_id` n'est ni l'appareil du jeton ni un ancien enregistrement de la même
    installation."""

    code = "DEVICE_MISMATCH"

    def __init__(self) -> None:
        super().__init__("The operation was not created on this device.", field="author.device_id")


class MemberNotInStoreError(AttributionRejectedError):
    """`author.member_id` n'est pas un membre de la boutique."""

    code = "MEMBER_NOT_IN_STORE"

    def __init__(self) -> None:
        super().__init__("The author is not a member of this store.", field="author.member_id")


class MemberDisabledError(AttributionRejectedError):
    """L'auteur était désactivé et l'appareil le savait (§9.4, s > h1)."""

    code = "MEMBER_DISABLED"

    def __init__(self) -> None:
        super().__init__("The author is disabled.", field="author.member_id")


class AuthorDeviceRevokedError(AttributionRejectedError):
    """L'appareil de l'opération était révoqué et le savait (§9.4, s > h1).

    Code distinct de DEVICE_REVOKED (401) : la requête, elle, est valable.
    """

    code = "AUTHOR_DEVICE_REVOKED"

    def __init__(self) -> None:
        super().__init__(
            "The operation was created after the device knew it was revoked.",
            field="author.device_id",
        )


class AuthorNotSeenOnDeviceError(AttributionRejectedError):
    """L'auteur n'a jamais ouvert de session en ligne sur cette installation (phase 6b)."""

    code = "AUTHOR_NOT_SEEN_ON_DEVICE"

    def __init__(self) -> None:
        super().__init__(
            "The author never signed in online on this device.", field="author.member_id"
        )


class UpgradeRequiredError(AppError):
    """Opération sans auteur dans une boutique à plusieurs membres : mettre l'app à jour."""

    status_code = status.HTTP_426_UPGRADE_REQUIRED
    code = "UPGRADE_REQUIRED"

    def __init__(self) -> None:
        super().__init__("Update the app to record operations in a store with employees.")


class OperatorSessionExpiredError(UnauthorizedError):
    """Session d'opérateur au-delà de sa durée maximale (12 h, TD-8) : ressaisir le PIN."""

    code = "OPERATOR_SESSION_EXPIRED"

    def __init__(self) -> None:
        super().__init__("Operator session expired. Enter the PIN again.")


class StoreSuspendedError(ForbiddenError):
    """La boutique est suspendue par la plateforme."""

    code = "STORE_SUSPENDED"

    def __init__(self) -> None:
        super().__init__(
            "Store is suspended.",
            details={
                "support_contact": settings.support_contact,
                "support_whatsapp": settings.support_whatsapp,
            },
        )


class PlanRequiredError(ForbiddenError):
    """Fonctionnalité réservée à une formule supérieure (ADR-0017)."""

    code = "PLAN_REQUIRED"

    def __init__(self, feature: str, required_plan: str) -> None:
        super().__init__(
            "This feature requires a higher subscription plan.",
            details={"feature": feature, "required_plan": required_plan},
        )


class ConflictError(AppError):
    """Conflit lors d'un upsert ou d'un sync (état serveur plus récent)."""

    status_code = status.HTTP_409_CONFLICT
    code = "CONFLICT"


class ValidationError(AppError):
    """Validation métier échouée (différent de la validation Pydantic)."""

    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY
    code = "VALIDATION_ERROR"


class PayloadTooLargeError(AppError):
    """Fichier envoyé trop volumineux (ex. image > 5 Mo)."""

    status_code = status.HTTP_413_CONTENT_TOO_LARGE
    code = "PAYLOAD_TOO_LARGE"


class TooManyRequestsError(AppError):
    """Trop de requêtes sur une même clé (IP, compte) : rate limiting."""

    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    code = "RATE_LIMITED"

    def __init__(self, retry_after: int) -> None:
        self.retry_after = retry_after
        super().__init__("Too many requests. Try again later.")


class PinLockedError(TooManyRequestsError):
    """PIN temporairement bloqué après plusieurs échecs (barème, ADR-0020)."""

    code = "PIN_LOCKED"

    def __init__(self, retry_after: int) -> None:
        super().__init__(retry_after)
        self.message = "PIN temporarily locked. Try again later."
        self.details = {"retry_after_seconds": str(retry_after)}


# Préfixes de `loc` ajoutés par FastAPI pour situer le champ dans la requête.
_REQUEST_LOCATIONS = {"body", "query", "path", "header", "cookie"}
_VALUE_ERROR_PREFIX = "Value error, "


def _validation_error_response(errors: Sequence[Any]) -> JSONResponse:
    """Aplatit des erreurs Pydantic/FastAPI au format `{detail, code, field}`.

    Seule la première erreur est renvoyée (le client affiche un message). Les
    valeurs saisies (`input`) ne sont jamais loguées : elles peuvent contenir
    un mot de passe ou un PIN.
    """
    first = errors[0] if errors else {}
    detail = str(first.get("msg", "Validation error")).removeprefix(_VALUE_ERROR_PREFIX)
    loc = [part for part in first.get("loc", ()) if part not in _REQUEST_LOCATIONS]
    field = next((str(part) for part in loc if isinstance(part, str)), None)
    logger.info(
        "validation_error",
        extra={"errors": [{"loc": e.get("loc"), "type": e.get("type")} for e in errors]},
    )
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={"detail": detail, "code": "VALIDATION_ERROR", "field": field},
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Enregistre les handlers d'exception sur l'app FastAPI."""

    @app.exception_handler(AppError)
    async def handle_app_exception(_request: Request, exc: AppError) -> JSONResponse:
        content: dict[str, object] = {
            "detail": exc.message,
            "code": exc.code,
            "field": exc.field,
        }
        if exc.details is not None:
            content["details"] = exc.details
        headers = (
            {"Retry-After": str(exc.retry_after)} if isinstance(exc, TooManyRequestsError) else None
        )
        return JSONResponse(status_code=exc.status_code, content=content, headers=headers)

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(PydanticValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError | PydanticValidationError
    ) -> JSONResponse:
        return _validation_error_response(exc.errors())
