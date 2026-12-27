"""Helpers de sécurité : hash des mots de passe et gestion JWT."""

import hashlib
import hmac
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import jwt
from pwdlib import PasswordHash

from app.core.config import settings

password_hash = PasswordHash.recommended()


def hash_password(password: str) -> str:
    """Hash un mot de passe avec Argon2 (via pwdlib)."""
    return password_hash.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Vérifie qu'un mot de passe correspond au hash."""
    return password_hash.verify(plain_password, hashed_password)


# Hash factice : la vérification d'un membre sans PIN coûte autant qu'une vraie.
_DUMMY_PIN_HASH = password_hash.hash("dummy-pin-digest")

# Poivre de développement : seulement hors staging/production (config refuse sinon).
_DEV_PIN_PEPPER = b"local-dev-pin-pepper-not-secret"


def _pin_digest(member_id: UUID, pin: str) -> str:
    """HMAC-SHA256(PIN_PEPPER, member_id ‖ PIN), en hex : entrée d'Argon2id (TD-2)."""
    pepper = settings.pin_pepper.get_secret_value().encode() or _DEV_PIN_PEPPER
    return hmac.new(pepper, f"{member_id}:{pin}".encode(), hashlib.sha256).hexdigest()


def hash_pin(member_id: UUID, pin: str) -> str:
    """Hash d'un PIN de membre : Argon2id d'un HMAC poivré (ADR-0020)."""
    return password_hash.hash(_pin_digest(member_id, pin))


def verify_pin(member_id: UUID, pin: str, pin_hash: str | None) -> bool:
    """Vérifie un PIN. Sans hash, fait quand même un calcul Argon2id (temps constant)."""
    if pin_hash is None:
        password_hash.verify(_pin_digest(member_id, pin), _DUMMY_PIN_HASH)
        return False
    return password_hash.verify(_pin_digest(member_id, pin), pin_hash)


def access_token_lifetime(device_id: UUID | None) -> int:
    """Durée de vie d'un jeton d'accès, en secondes (15 min pour un appareil enregistré)."""
    minutes = (
        settings.device_access_token_expire_minutes
        if device_id is not None
        else settings.jwt_access_token_expire_minutes
    )
    return minutes * 60


# Claim `alv` d'un jeton d'appareil émis juste après la saisie du mot de passe.
PASSWORD_AUTH_LEVEL = "password"  # noqa: S105 (niveau d'authentification, pas un secret)


def create_access_token(
    user_id: UUID,
    store_id: UUID | None = None,
    device_id: UUID | None = None,
    member_id: UUID | None = None,
    auth_level: str | None = None,
) -> str:
    """Génère un JWT access token.

    Avec `device_id` (appareil enregistré, ADR-0019) : claims `dev`, `mid` et
    `ver=2`, durée courte. Sans : format historique (~1 h). `auth_level`
    (claim `alv`) : `password` si le jeton suit la saisie du mot de passe.
    """
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "iat": now.timestamp(),
        "exp": now + timedelta(seconds=access_token_lifetime(device_id)),
        "type": "access",
    }
    if store_id is not None:
        payload["store_id"] = str(store_id)
    if device_id is not None:
        payload["dev"] = str(device_id)
        payload["ver"] = 2
        if member_id is not None:
            payload["mid"] = str(member_id)
        if auth_level is not None:
            payload["alv"] = auth_level
    return jwt.encode(
        payload,
        settings.jwt_secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )


def create_operator_token(
    user_id: UUID,
    store_id: UUID,
    device_id: UUID,
    member_id: UUID,
    *,
    credential_version: int,
    osid: str,
    osat: float,
) -> str:
    """Jeton d'accès d'une session d'opérateur ouverte par PIN (ADR-0020).

    `osid` et `osat` (ouverture de la session, horloge serveur) sont recopiés
    tels quels à chaque renouvellement : la session ne dépasse pas
    OPERATOR_SESSION_MAX_HOURS (TD-8). `cv` : version du PIN à l'ouverture.
    En phase 4, `sub` reste le compte du propriétaire de l'appareil.
    """
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "iat": now.timestamp(),
        "exp": now + timedelta(seconds=access_token_lifetime(device_id)),
        "type": "access",
        "store_id": str(store_id),
        "dev": str(device_id),
        "mid": str(member_id),
        "ver": 2,
        "alv": "server",
        "cv": credential_version,
        "osid": osid,
        "osat": osat,
    }
    return jwt.encode(
        payload,
        settings.jwt_secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )


def operator_session_expired(osat: object, now: datetime | None = None) -> bool:
    """Vrai si une session d'opérateur ouverte à `osat` a dépassé sa durée maximale."""
    if not isinstance(osat, int | float) or isinstance(osat, bool):
        return True
    limit = osat + settings.operator_session_max_hours * 3600
    return (now or datetime.now(UTC)).timestamp() >= limit


def create_refresh_token(user_id: UUID) -> str:
    """Génère un JWT refresh token (durée longue, ~30j)."""
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "iat": now.timestamp(),
        "exp": now + timedelta(days=settings.jwt_refresh_token_expire_days),
        "type": "refresh",
    }
    return jwt.encode(
        payload,
        settings.jwt_secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )


def create_step_up_token(
    user_id: UUID, device_id: UUID | None, member_id: UUID | None = None
) -> str:
    """Jeton d'authentification renforcée (5 min), lié au compte, à l'appareil et au membre.

    Le membre (`mid`) empêche qu'un autre opérateur du même appareil réutilise
    le jeton dans les 5 minutes (changement d'utilisateur).
    """
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "iat": now.timestamp(),
        "exp": now + timedelta(minutes=settings.step_up_token_expire_minutes),
        "type": "step_up",
        "dev": str(device_id) if device_id is not None else None,
        "mid": str(member_id) if member_id is not None else None,
    }
    return jwt.encode(
        payload,
        settings.jwt_secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )


def create_first_pin_token(user_id: UUID, device_id: UUID, member_id: UUID) -> str:
    """Autorisation de créer le premier PIN (24 h), donnée à la connexion (ADR-0022).

    Son type propre la fait refuser partout ailleurs que par
    POST /members/me/pin/initialize : ni jeton d'accès, ni step-up.
    """
    now = datetime.now(UTC)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "iat": now.timestamp(),
        "exp": now + timedelta(hours=settings.first_pin_token_expire_hours),
        "type": "first_pin",
        "dev": str(device_id),
        "mid": str(member_id),
    }
    return jwt.encode(
        payload,
        settings.jwt_secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )


def session_revoked(iat: object, password_changed_at: datetime | None) -> bool:
    """Vrai si un jeton commerçant est antérieur au dernier changement de mot de passe.

    `iat` est en secondes, avec fraction (les jetons émis depuis la phase 1 de
    Business). Un jeton sans `iat` vient d'une version antérieure : il reste
    accepté tant que le mot de passe n'a jamais été changé (transition), et il
    est refusé dès qu'il l'a été, quelle que soit sa date réelle. En cas
    d'égalité, la session est révoquée.
    """
    if password_changed_at is None:
        return False
    if not isinstance(iat, int | float) or isinstance(iat, bool):
        return True
    return iat <= password_changed_at.timestamp()


def decode_token(token: str) -> dict[str, Any] | None:
    """Décode un JWT. Retourne None si invalide ou expiré."""
    try:
        return jwt.decode(
            token,
            settings.jwt_secret_key.get_secret_value(),
            algorithms=[settings.jwt_algorithm],
        )
    except jwt.PyJWTError:
        return None


def decode_expired_access_token(token: str) -> dict[str, Any] | None:
    """Décode un jeton d'accès signé par ce serveur, même expiré (renouvellement d'opérateur).

    La signature reste vérifiée ; seule l'expiration est ignorée. L'appelant
    impose ses propres bornes (même appareil, durée maximale de la session).
    """
    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            settings.jwt_secret_key.get_secret_value(),
            algorithms=[settings.jwt_algorithm],
            options={"verify_exp": False},
        )
    except jwt.PyJWTError:
        return None
    if payload.get("type") != "access":
        return None
    return payload


ADMIN_TOKEN_AUDIENCE = "pos-admin"  # noqa: S105


def create_admin_token(admin_id: UUID) -> str:
    """Génère un JWT admin (clé et audience distinctes des tokens commerçants)."""
    expire = datetime.now(UTC) + timedelta(minutes=settings.admin_token_expire_minutes)
    payload: dict[str, Any] = {
        "sub": str(admin_id),
        "exp": expire,
        "type": "admin",
        "aud": ADMIN_TOKEN_AUDIENCE,
    }
    return jwt.encode(
        payload,
        settings.admin_jwt_secret_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )


def decode_admin_token(token: str) -> dict[str, Any] | None:
    """Décode un JWT admin. None si clé vide, token invalide, expiré ou mauvais type."""
    secret = settings.admin_jwt_secret_key.get_secret_value()
    if not secret:
        return None
    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            secret,
            algorithms=[settings.jwt_algorithm],
            audience=ADMIN_TOKEN_AUDIENCE,
        )
    except jwt.PyJWTError:
        return None
    if payload.get("type") != "admin":
        return None
    return payload
