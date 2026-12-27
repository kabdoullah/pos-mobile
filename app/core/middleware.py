"""Middlewares applicatifs."""

from uuid import UUID

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response  # noqa: TC002
from starlette.types import ASGIApp

from app.core.security import decode_token


class StoreContextMiddleware(BaseHTTPMiddleware):
    """Extrait le store_id du JWT et l'injecte dans request.state.

    Cette information est ensuite consommée par get_tenant_db() pour activer
    le Row-Level Security PostgreSQL. Voir docs/adr/0002-multi-tenancy-rls.md.
    """

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = None
        request.state.store_id = None
        # Date d'émission du jeton, comparée à users.password_changed_at par
        # get_current_user_id (None pour un jeton antérieur à la phase 1).
        request.state.token_iat = None
        # users.password_changed_at, posé par get_current_user_id.
        request.state.password_changed_at = None
        # Appareil enregistré (claim `dev`, ADR-0019) : contrôlé par get_current_user_id.
        request.state.device_id = None
        # Membre (claim `mid`) et session d'opérateur (claim `osat`, ADR-0020).
        request.state.member_id = None
        request.state.member_role = None
        request.state.actor_member_id = None
        request.state.operator_session_at = None
        request.state.operator_credential_version = None
        # Claim `alv` : `password` si le jeton suit la saisie du mot de passe (phase 7b).
        request.state.token_auth_level = None
        # Jeton d'appareil seul dans une boutique qui a des employés actifs (phase 7b).
        request.state.device_only = False

        auth_header = request.headers.get("authorization")
        if auth_header and auth_header.lower().startswith("bearer "):
            token = auth_header.split(" ", 1)[1]
            payload = decode_token(token)
            if payload and payload.get("type") == "access":
                user_id = payload.get("sub")
                store_id = payload.get("store_id")
                if user_id:
                    request.state.user_id = UUID(user_id)
                    request.state.token_iat = payload.get("iat")
                    device_id = payload.get("dev")
                    if device_id:
                        request.state.device_id = UUID(device_id)
                    request.state.token_auth_level = payload.get("alv")
                    member_id = payload.get("mid")
                    if member_id:
                        request.state.member_id = UUID(member_id)
                    if "osid" in payload:
                        request.state.operator_session_at = payload.get("osat")
                        request.state.operator_credential_version = payload.get("cv")
                if store_id:
                    request.state.store_id = UUID(store_id)

        response: Response = await call_next(request)
        return response
