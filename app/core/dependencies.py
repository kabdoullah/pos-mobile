"""Dépendances FastAPI réutilisables (auth, current user, etc.)."""

from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, Header, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.attribution import Actor
from app.core.db import get_db, set_store_context
from app.core.exceptions import (
    DeviceRevokedError,
    OperatorSessionExpiredError,
    OperatorSessionRequiredError,
    PermissionDeniedError,
    StepUpRequiredError,
    UnauthorizedError,
    ValidationError,
)
from app.core.permissions import DEVICE_ONLY_PERMISSIONS, Permission, permissions_for
from app.core.security import (
    PASSWORD_AUTH_LEVEL,
    decode_token,
    operator_session_expired,
    session_revoked,
)


async def get_current_user_id(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> UUID:
    """Récupère l'user_id de l'utilisateur authentifié, si sa session est toujours valable.

    Le middleware StoreContextMiddleware a extrait l'user_id et l'`iat` du JWT.
    On refuse ici toute session antérieure au dernier changement de mot de passe
    (TD-4), pour toutes les routes protégées, y compris celles qui n'utilisent
    pas TenantDbSession (ex. POST /stores).

    `db` est la session de la requête : FastAPI met `get_db` en cache par
    requête, donc la route, `get_tenant_db` et cette dépendance partagent la
    même connexion (V-D1). `users` n'est pas soumise à la RLS.
    """
    user_id: UUID | None = getattr(request.state, "user_id", None)
    if user_id is None:
        raise UnauthorizedError("Authentication required")

    row = (
        await db.execute(
            text("SELECT password_changed_at FROM users WHERE id = :uid"), {"uid": user_id}
        )
    ).one_or_none()
    if row is None or session_revoked(getattr(request.state, "token_iat", None), row[0]):
        raise UnauthorizedError("Session expired")
    request.state.password_changed_at = row[0]

    # Jeton de session d'opérateur : refusé au-delà de 12 h depuis le PIN (TD-8).
    operator_at = getattr(request.state, "operator_session_at", None)
    if operator_at is not None and operator_session_expired(operator_at):
        raise OperatorSessionExpiredError
    device_id: UUID | None = getattr(request.state, "device_id", None)
    if device_id is not None:
        await _assert_device_and_operator(request, db, device_id, operator_at is not None)
    else:
        await _load_account_role(request, db, user_id)
    return user_id


async def _load_account_role(request: Request, db: AsyncSession, user_id: UUID) -> None:
    """Jeton historique (sans appareil) : rôle de l'appartenance active du compte (ADR-0021).

    store_members est sous RLS : contexte de la boutique du jeton (signé).
    """
    store_id: UUID | None = getattr(request.state, "store_id", None)
    if store_id is None:
        return
    await set_store_context(db, store_id)
    row = (
        await db.execute(
            text(
                "SELECT id, role FROM store_members "
                "WHERE user_id = :uid AND store_id = :sid AND is_active"
            ),
            {"uid": user_id, "sid": store_id},
        )
    ).one_or_none()
    if row is not None:
        request.state.member_role = row[1]
        await _set_actor(request, db, row[0])


async def _assert_device_and_operator(
    request: Request, db: AsyncSession, device_id: UUID, operator: bool
) -> None:
    """Refuse un appareil révoqué (ADR-0019) et une session d'opérateur périmée (ADR-0020).

    Une seule requête : l'appareil, et pour un jeton d'opérateur, son membre
    (toujours actif, même version de PIN qu'à l'ouverture : une
    réinitialisation ou un changement de PIN coupe la session aussitôt).
    Le rôle du membre est relu ici, en base, pour les permissions (ADR-0021) :
    un changement de rôle s'applique dès la requête suivante.
    store_devices et store_members sont sous RLS : on pose le contexte de la
    boutique du jeton (signé), comme get_tenant_db le fera pour la route.
    """
    store_id: UUID | None = getattr(request.state, "store_id", None)
    if store_id is None:
        raise DeviceRevokedError
    await set_store_context(db, store_id)
    row = (
        await db.execute(
            text(
                "SELECT d.revoked_at IS NOT NULL, m.is_active, m.credential_version, m.role, "
                "EXISTS (SELECT 1 FROM store_members e WHERE e.is_active AND e.role <> 'owner') "
                "FROM store_devices d LEFT JOIN store_members m ON m.id = :mid "
                "WHERE d.id = :did"
            ),
            {"did": device_id, "mid": getattr(request.state, "member_id", None)},
        )
    ).one_or_none()
    if row is None or row[0]:
        raise DeviceRevokedError
    if operator and (
        not row[1] or row[2] != getattr(request.state, "operator_credential_version", None)
    ):
        raise OperatorSessionExpiredError
    if not operator and row[4] and request.state.token_auth_level != PASSWORD_AUTH_LEVEL:
        # Jeton d'appareil seul, boutique avec employés : pas les droits du
        # propriétaire qui a enregistré l'appareil (phase 7b, §7.3).
        request.state.device_only = True
        return
    if row[1]:
        request.state.member_role = row[3]
        await _set_actor(request, db, request.state.member_id)


async def _set_actor(request: Request, db: AsyncSession, member_id: UUID) -> None:
    """Membre actif qui fait la requête (phase 6).

    Posé aussi dans la transaction (app.actor_member_id) : le trigger de
    products et categories y lit le dernier auteur (updated_by_member_id).
    """
    request.state.actor_member_id = member_id
    await db.execute(text(f"SET LOCAL app.actor_member_id = '{UUID(str(member_id))}'"))


async def get_current_store_id(
    request: Request,
    _user_id: Annotated[UUID, Depends(get_current_user_id)],
) -> UUID:
    """Récupère le store_id de l'utilisateur authentifié.

    Passe par get_current_user_id : une route qui ne demande que la boutique
    est soumise au même contrôle de session. Lève UnauthorizedError si pas de
    store associé au JWT (ex: utilisateur juste inscrit qui n'a pas encore
    configuré sa boutique).
    """
    store_id: UUID | None = getattr(request.state, "store_id", None)
    if store_id is None:
        raise UnauthorizedError("Store context required")
    return store_id


def get_current_device_id(request: Request) -> UUID | None:
    """Enregistrement d'appareil du jeton (claim `dev`), ou None (jeton historique).

    À combiner avec CurrentUserId, qui vérifie que l'appareil n'est pas révoqué.
    """
    device_id: UUID | None = getattr(request.state, "device_id", None)
    return device_id


async def get_current_actor(
    request: Request,
    user_id: Annotated[UUID, Depends(get_current_user_id)],
    store_id: Annotated[UUID, Depends(get_current_store_id)],
) -> Actor:
    """Auteur de la requête : compte, boutique, appareil et membre actif (phase 6)."""
    return Actor(
        user_id=user_id,
        store_id=store_id,
        device_id=getattr(request.state, "device_id", None),
        member_id=getattr(request.state, "actor_member_id", None),
        role=getattr(request.state, "member_role", None),
    )


def get_current_member_id(
    request: Request,
    _user_id: Annotated[UUID, Depends(get_current_user_id)],
) -> UUID:
    """Membre du jeton (claim `mid`) : appareil enregistré requis (ADR-0019)."""
    member_id: UUID | None = getattr(request.state, "member_id", None)
    if member_id is None or getattr(request.state, "device_id", None) is None:
        raise ValidationError("This request does not come from an enrolled device.")
    return member_id


def step_up_valid(request: Request, user_id: UUID, token: str | None) -> bool:
    """Vrai si `token` est un jeton d'authentification renforcée valide pour cette requête.

    Il doit appartenir au même compte, au même appareil et au même membre que
    le jeton d'accès.
    """
    payload = decode_token(token) if token else None
    if payload is None or payload.get("type") != "step_up" or payload.get("sub") != str(user_id):
        return False
    device_id = getattr(request.state, "device_id", None)
    member_id = getattr(request.state, "member_id", None)
    return payload.get("dev") == (str(device_id) if device_id is not None else None) and (
        payload.get("mid") == (str(member_id) if member_id is not None else None)
    )


async def require_step_up(
    request: Request,
    user_id: Annotated[UUID, Depends(get_current_user_id)],
    x_step_up_token: Annotated[str | None, Header()] = None,
) -> None:
    """Exige un jeton d'authentification renforcée valide (POST /auth/step-up)."""
    if not step_up_valid(request, user_id, x_step_up_token):
        raise StepUpRequiredError


def first_pin_valid(request: Request, user_id: UUID, token: str | None) -> bool:
    """Vrai si `token` autorise le premier PIN pour cette requête (ADR-0022).

    Même compte, même appareil et même membre que le jeton d'accès, et émis
    après le dernier changement de mot de passe.
    """
    payload = decode_token(token) if token else None
    if payload is None or payload.get("type") != "first_pin" or payload.get("sub") != str(user_id):
        return False
    device_id = getattr(request.state, "device_id", None)
    member_id = getattr(request.state, "member_id", None)
    return (
        device_id is not None
        and member_id is not None
        and payload.get("dev") == str(device_id)
        and payload.get("mid") == str(member_id)
        and not session_revoked(
            payload.get("iat"), getattr(request.state, "password_changed_at", None)
        )
    )


async def require_first_pin_proof(
    request: Request,
    user_id: Annotated[UUID, Depends(get_current_user_id)],
    x_first_pin_token: Annotated[str | None, Header()] = None,
    x_step_up_token: Annotated[str | None, Header()] = None,
) -> None:
    """Premier PIN seulement : autorisation de la connexion (24 h) ou step-up (ADR-0022)."""
    if not (
        first_pin_valid(request, user_id, x_first_pin_token)
        or step_up_valid(request, user_id, x_step_up_token)
    ):
        raise StepUpRequiredError


class RequirePermission:
    """Dépendance : la route exige `permission` pour le rôle du membre (ADR-0021).

    Le rôle est posé par get_current_user_id (relu en base) ; une permission
    n'existe que dans une boutique (401 sans boutique dans le jeton). Le test
    de couverture des routes repère cette classe dans les dépendances.
    """

    def __init__(self, permission: Permission) -> None:
        self.permission = permission

    async def __call__(
        self, request: Request, _store_id: Annotated[UUID, Depends(get_current_store_id)]
    ) -> None:
        if getattr(request.state, "device_only", False):
            if self.permission not in DEVICE_ONLY_PERMISSIONS:
                raise OperatorSessionRequiredError(self.permission)
            return
        if self.permission not in permissions_for(getattr(request.state, "member_role", None)):
            raise PermissionDeniedError(self.permission)


def permission(p: Permission) -> Any:
    """`dependencies=[permission(Permission.X)]` dans le décorateur d'une route."""
    return Depends(RequirePermission(p))


# Type aliases pour les routes
CurrentUserId = Annotated[UUID, Depends(get_current_user_id)]
CurrentStoreId = Annotated[UUID, Depends(get_current_store_id)]
CurrentDeviceId = Annotated[UUID | None, Depends(get_current_device_id)]
CurrentMemberId = Annotated[UUID, Depends(get_current_member_id)]
CurrentActor = Annotated[Actor, Depends(get_current_actor)]
StepUp = Annotated[None, Depends(require_step_up)]
FirstPinProof = Annotated[None, Depends(require_first_pin_proof)]
