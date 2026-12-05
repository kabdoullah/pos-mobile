"""Routes du module auth."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status

from app.core.db import DbSession, TenantDbSession
from app.core.dependencies import CurrentDeviceId, CurrentStoreId, CurrentUserId, permission
from app.core.email import EmailService, get_email_service
from app.core.exceptions import (
    DeviceEnrollmentForbiddenError,
    StoreSuspendedError,
    ValidationError,
)
from app.core.permissions import Permission
from app.core.rate_limit import client_ip, rate_limiter
from app.modules.attribution.dependencies import SeqHeader
from app.modules.auth import schemas
from app.modules.auth.service import AuthService, UserService, normalize_login_phone
from app.modules.devices.schemas import DeviceRefreshRequest
from app.modules.members.schemas import (
    ActivateRequest,
    OperatorLoginRequest,
    OperatorTokenResponse,
)
from app.modules.members.service import PinService

router = APIRouter()
users_router = APIRouter()

_MINUTE = 60
_HOUR = 3600

# Limites strictes par compte visé, plus larges par IP : les opérateurs mobiles
# partagent souvent une IP entre de nombreux abonnés (CGNAT).
#
# Login : chaque tentative est comptée, et un succès remet les compteurs à
# zéro (seuls les échecs restent donc comptés).
# La limite stricte porte sur (numéro, IP). La limite par numéro seul freine
# le brute force distribué. Les deux partagent la même fenêtre : une IP
# apporte au plus _LOGIN_FAILS_PER_PHONE_IP échecs au compteur du numéro, donc
# bloquer un compte demande au moins 50 / 5 = 10 IP distinctes.
_LOGIN_WINDOW = 15 * 60
_LOGIN_FAILS_PER_PHONE_IP = 5  # par 15 minutes
_LOGIN_FAILS_PER_PHONE = 50  # par 15 minutes
_LOGIN_PER_IP = 30  # par minute, toutes tentatives
_FORGOT_PER_EMAIL = 3  # par heure
_FORGOT_PER_IP = 10  # par heure
_REGISTER_PER_IP = 10  # par heure
_RESET_PER_IP = 10  # par heure
_VERIFY_PER_IP = 10  # par heure
_RESEND_VERIFICATION_PER_USER = 3  # par heure
_UPDATE_EMAIL_PER_USER = 5  # par heure (chaque appel envoie un email)
_STEP_UP_FAILS_PER_USER = 5  # par 15 minutes, un succès remet à zéro
# PIN (ADR-0020) : le barème par membre est en base ; ces limites freinent le
# balayage de plusieurs membres depuis un même appareil ou une même IP.
_OPERATOR_PER_DEVICE = 30  # par 15 minutes
_OPERATOR_PER_IP = 60  # par minute
_ACTIVATE_PER_DEVICE = 10  # par 15 minutes


def get_auth_service(
    db: DbSession, email_service: Annotated[EmailService, Depends(get_email_service)]
) -> AuthService:
    """Construit l'AuthService de la requête avec ses dépendances injectées."""
    return AuthService(db, email_service)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


@router.post(
    "/register",
    response_model=schemas.RegisterResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Créer un compte",
)
async def register(
    payload: schemas.RegisterRequest, service: AuthServiceDep, request: Request
) -> schemas.RegisterResponse:
    """Crée un compte utilisateur avec numéro de téléphone, mot de passe et email."""
    await rate_limiter.hit(f"register:ip:{client_ip(request)}", _REGISTER_PER_IP, _HOUR)
    user = await service.register(payload)
    return schemas.RegisterResponse(
        user_id=user.id,
        phone_number=user.phone_number,
        message="Account created. Check your email to verify your address.",
    )


@router.post(
    "/login",
    response_model=schemas.TokenResponse,
    summary="Obtenir un JWT",
)
async def login(
    payload: schemas.LoginRequest, service: AuthServiceDep, request: Request
) -> schemas.TokenResponse:
    """Authentifie l'utilisateur via numéro de téléphone + mot de passe."""
    ip = client_ip(request)
    # Même normalisation que la recherche en base : une clé ⇔ un compte visé.
    phone = normalize_login_phone(payload.phone_number)
    await rate_limiter.hit(f"login:ip:{ip}", _LOGIN_PER_IP, _MINUTE)
    # Familles de clés aux préfixes distincts ; l'IP (sans « | ») précède le
    # numéro saisi librement, pour qu'aucune saisie ne fabrique la clé d'un autre.
    attempt_keys = (
        (f"login:attempt:phone_ip:{ip}|{phone}", _LOGIN_FAILS_PER_PHONE_IP, _LOGIN_WINDOW),
        (f"login:attempt:phone:{phone}", _LOGIN_FAILS_PER_PHONE, _LOGIN_WINDOW),
    )
    # La tentative est comptée AVANT la vérification (atomiquement) : des
    # requêtes concurrentes ne peuvent pas toutes passer avant le 1er échec.
    await rate_limiter.hit_many(attempt_keys)
    try:
        tokens = await service.login(payload)
    except (StoreSuspendedError, DeviceEnrollmentForbiddenError):
        # Boutique suspendue ou enregistrement d'appareil refusé : levées
        # seulement après vérification du mot de passe, identifiants justes, ce
        # n'est pas un échec. Toute autre erreur (identifiants refusés, panne)
        # laisse la tentative comptée.
        await _clear_login_attempts(attempt_keys)
        raise
    await _clear_login_attempts(attempt_keys)
    return tokens


async def _clear_login_attempts(keys: tuple[tuple[str, int, int], ...]) -> None:
    for key, _, _ in keys:
        await rate_limiter.clear(key)


@router.post(
    "/refresh",
    response_model=schemas.TokenResponse,
    summary="Renouveler un JWT",
)
async def refresh(
    payload: schemas.RefreshRequest, service: AuthServiceDep
) -> schemas.TokenResponse:
    """Renouvelle l'access token à partir d'un refresh JWT historique.

    Accepté jusqu'à LEGACY_REFRESH_UNTIL (401 LEGACY_REFRESH_EXPIRED ensuite).
    """
    return await service.refresh(payload.refresh_token)


@router.post(
    "/device/refresh",
    response_model=schemas.TokenResponse,
    summary="Renouveler le jeton d'un appareil enregistré",
)
async def device_refresh(
    payload: DeviceRefreshRequest,
    service: AuthServiceDep,
    x_device_seq_head: SeqHeader = None,
    x_roster_version: SeqHeader = None,
) -> schemas.TokenResponse:
    """Échange le secret de l'appareil contre un jeton d'accès et un **nouveau** secret.

    L'ancien secret ne vaut plus que 2 min (réponse perdue) ; présenté plus tard,
    il révoque l'appareil. 401 DEVICE_REVOKED : appareil révoqué. En-têtes
    facultatifs `X-Device-Seq-Head` et `X-Roster-Version` (point de contrôle) ;
    la réponse porte `min_next_seq`.
    """
    return await service.device_refresh(
        payload.device_refresh,
        payload.operator_token,
        x_device_seq_head,
        x_roster_version,
        payload.app_build,
    )


def _enrolled(device_id: UUID | None) -> UUID:
    if device_id is None:
        raise ValidationError("This request does not come from an enrolled device.")
    return device_id


@router.post(
    "/operator",
    response_model=OperatorTokenResponse,
    summary="Ouvrir une session d'opérateur par PIN",
)
async def operator_login(
    payload: OperatorLoginRequest,
    request: Request,
    db: TenantDbSession,
    user_id: CurrentUserId,
    store_id: CurrentStoreId,
    device_id: CurrentDeviceId,
) -> OperatorTokenResponse:
    """PIN d'un membre de la boutique, sur un appareil enregistré → jeton d'opérateur.

    403 PIN_INVALID (avec `details.retry_after_seconds` quand une attente
    commence), 429 PIN_LOCKED pendant l'attente, 403 PIN_BLOCKED après 10 échecs,
    403 PIN_NOT_SET si le membre n'a pas encore de PIN.
    """
    device = _enrolled(device_id)
    await rate_limiter.hit_many(
        [
            (f"operator:device:{device}", _OPERATOR_PER_DEVICE, _LOGIN_WINDOW),
            (f"operator:ip:{client_ip(request)}", _OPERATOR_PER_IP, _MINUTE),
        ]
    )
    return await PinService(db).open_session(
        user_id, store_id, device, payload.member_id, payload.pin
    )


@router.post(
    "/activate",
    response_model=OperatorTokenResponse,
    summary="Activer un employé (code puis PIN)",
)
async def activate(
    payload: ActivateRequest,
    db: TenantDbSession,
    user_id: CurrentUserId,
    store_id: CurrentStoreId,
    device_id: CurrentDeviceId,
) -> OperatorTokenResponse:
    """Code d'activation remis par le propriétaire + PIN choisi par l'employé.

    403 ACTIVATION_INVALID (code faux, expiré ou déjà utilisé ; effacé après
    5 échecs), 422 PIN_TOO_WEAK (`details.reason`).
    """
    device = _enrolled(device_id)
    await rate_limiter.hit(f"activate:device:{device}", _ACTIVATE_PER_DEVICE, _LOGIN_WINDOW)
    return await PinService(db).activate(user_id, store_id, device, payload)


@router.post(
    "/step-up",
    response_model=schemas.StepUpResponse,
    summary="Authentification renforcée",
)
async def step_up(
    payload: schemas.StepUpRequest,
    request: Request,
    service: AuthServiceDep,
    user_id: CurrentUserId,
    device_id: CurrentDeviceId,
) -> schemas.StepUpResponse:
    """Mot de passe du compte → jeton de 5 min pour l'en-tête X-Step-Up-Token.

    403 si le mot de passe est faux. Lié au compte, à l'appareil et au membre
    du jeton : un autre opérateur du même appareil ne peut pas le réutiliser.
    """
    # Comme le login : chaque essai compte, un succès remet le compteur à zéro.
    key = f"step_up:user:{user_id}"
    await rate_limiter.hit(key, _STEP_UP_FAILS_PER_USER, _LOGIN_WINDOW)
    member_id = getattr(request.state, "member_id", None)
    response = await service.step_up(user_id, device_id, member_id, payload.password)
    await rate_limiter.clear(key)
    return response


@router.post(
    "/forgot-password",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Demander un email de reset",
)
async def forgot_password(
    payload: schemas.ForgotPasswordRequest, service: AuthServiceDep, request: Request
) -> None:
    """Envoie un email de réinitialisation. Renvoie 204 même si l'email n'existe pas."""
    await rate_limiter.hit(f"forgot:ip:{client_ip(request)}", _FORGOT_PER_IP, _HOUR)
    await rate_limiter.hit(f"forgot:email:{payload.email.lower()}", _FORGOT_PER_EMAIL, _HOUR)
    await service.send_password_reset(payload.email)


@router.post(
    "/reset-password",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Confirmer la réinitialisation",
)
async def reset_password(
    payload: schemas.ResetPasswordRequest, service: AuthServiceDep, request: Request
) -> None:
    """Réinitialise le mot de passe via le token reçu par email."""
    await rate_limiter.hit(f"reset:ip:{client_ip(request)}", _RESET_PER_IP, _HOUR)
    await service.reset_password(payload.token, payload.new_password)


@router.post(
    "/verify-email",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Confirmer l'adresse email",
)
async def verify_email(
    payload: schemas.VerifyEmailRequest, service: AuthServiceDep, request: Request
) -> None:
    """Confirme l'adresse email via le token reçu par email (appelé par la page /auth/verify-email)."""
    await rate_limiter.hit(f"verify:ip:{client_ip(request)}", _VERIFY_PER_IP, _HOUR)
    await service.verify_email(payload.token)


@router.post(
    "/resend-verification",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Renvoyer l'email de vérification",
)
async def resend_verification(
    db: TenantDbSession,
    user_id: CurrentUserId,
    email_service: Annotated[EmailService, Depends(get_email_service)],
) -> None:
    """Renvoie le lien de vérification à l'utilisateur connecté. 204 si déjà vérifié."""
    await rate_limiter.hit(
        f"resend_verification:user:{user_id}", _RESEND_VERIFICATION_PER_USER, _HOUR
    )
    await AuthService(db, email_service).resend_verification(user_id)


# ---------------------------------------------------------------------------
# Profil (/api/v1/users/me) — ADR-0008
# ---------------------------------------------------------------------------


@users_router.get(
    "/me",
    response_model=schemas.UserMeResponse,
    summary="Mon profil",
    dependencies=[permission(Permission.ACCOUNT_MANAGE)],
)
async def get_me(db: TenantDbSession, user_id: CurrentUserId) -> schemas.UserMeResponse:
    """Profil de l'utilisateur connecté."""
    user = await UserService(db).get_me(user_id)
    return schemas.UserMeResponse.model_validate(user)


@users_router.patch(
    "/me",
    response_model=schemas.UserMeResponse,
    summary="Mettre à jour mon profil",
    dependencies=[permission(Permission.ACCOUNT_MANAGE)],
)
async def update_me(
    payload: schemas.UserMeUpdate, db: TenantDbSession, user_id: CurrentUserId
) -> schemas.UserMeResponse:
    """Met à jour le nom affiché « Vendeur : … » sur les reçus (vide = retiré)."""
    user = await UserService(db).update_me(user_id, payload)
    return schemas.UserMeResponse.model_validate(user)


@users_router.put(
    "/me/email",
    response_model=schemas.UserMeResponse,
    summary="Ajouter ou corriger mon email",
    dependencies=[permission(Permission.ACCOUNT_MANAGE)],
)
async def update_my_email(
    payload: schemas.UpdateEmailRequest,
    db: TenantDbSession,
    user_id: CurrentUserId,
    email_service: Annotated[EmailService, Depends(get_email_service)],
) -> schemas.UserMeResponse:
    """Ajoute un email (comptes créés sans) ou corrige un email non vérifié.

    Mot de passe revérifié (403 s'il est faux), 409 si l'email est déjà pris ou
    si l'email actuel est déjà vérifié. Envoie le lien de vérification.
    """
    await rate_limiter.hit(f"update_email:user:{user_id}", _UPDATE_EMAIL_PER_USER, _HOUR)
    user = await AuthService(db, email_service).update_email(
        user_id, payload.email, payload.password
    )
    return schemas.UserMeResponse.model_validate(user)


@users_router.delete(
    "/me",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Supprimer mon compte",
    dependencies=[permission(Permission.STORE_DELETE)],
)
async def delete_me(
    payload: schemas.DeleteAccountRequest, db: TenantDbSession, user_id: CurrentUserId
) -> None:
    """Supprime définitivement le compte, la boutique et toutes ses données (ADR-0011).

    Mot de passe revérifié : 403 s'il est faux.
    """
    await UserService(db).delete_me(user_id, payload.password)
