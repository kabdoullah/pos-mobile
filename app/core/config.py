"""Configuration centralisée chargée depuis les variables d'environnement."""

from datetime import datetime
from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_MIN_ADMIN_SECRET_LENGTH = 32


class Settings(BaseSettings):
    """Settings de l'application, chargées depuis .env et l'environnement."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        populate_by_name=True,
    )

    # Application
    environment: Literal["local", "test", "staging", "production"] = "local"
    log_level: str = "INFO"

    # Database
    database_url: str = Field(..., description="URL PostgreSQL avec asyncpg")
    database_pool_size: int = 10
    database_max_overflow: int = 5

    # Auth
    jwt_secret_key: SecretStr
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = 60
    jwt_refresh_token_expire_days: int = 30
    # Appareils enregistrés (ADR-0019, phase 3 de Business) : jeton d'accès court,
    # secret de rafraîchissement tourné à chaque usage.
    device_access_token_expire_minutes: int = 15
    device_refresh_grace_seconds: int = 120
    device_inactivity_days: int = 60
    step_up_token_expire_minutes: int = 5
    # Autorisation de créer le premier PIN, donnée à la connexion (ADR-0022).
    first_pin_token_expire_hours: int = 24
    # Fin de l'ancien refresh JWT (DM-14) : 60 jours après la publication de
    # l'app qui enregistre les appareils. Vide = pas de fin (transition en cours).
    legacy_refresh_until: datetime | None = None
    # PIN des membres (ADR-0020) : poivre du HMAC appliqué avant Argon2id, hors
    # de la base et de ses sauvegardes. Obligatoire en staging et production ;
    # le changer invalide tous les PIN.
    pin_pepper: SecretStr = SecretStr("")
    operator_session_max_hours: int = 12
    activation_code_ttl_hours: int = 24

    # Email (API HTTP Brevo — port 443, marche derrière hébergeurs bloquant SMTP)
    email_enabled: bool = True
    brevo_api_key: SecretStr = SecretStr("")
    # Expéditeur validé dans Brevo (Senders) : obligatoire pour envoyer.
    mail_from_email: str = ""
    mail_from_name: str = "POS Mobile CI"

    # Frontend
    app_frontend_url: str = "http://localhost:3000"

    # Android App Links : apps autorisées à ouvrir les liens des emails
    # (servi dans /.well-known/assetlinks.json). Packages des flavors servis
    # par ce backend et empreintes SHA-256 de leurs clés (signature Play,
    # importation, debug), au format JSON en env :
    # ANDROID_PACKAGE_NAMES='["ci.pos.macaisse","ci.pos.macaisse.dev"]'
    # ANDROID_CERT_SHA256_FINGERPRINTS='["AB:CD:…"]'. Vide = aucune app déclarée.
    android_package_names: list[str] = []
    android_cert_sha256_fingerprints: list[str] = []

    # Rate limiting (app/core/rate_limit.py) : d'où lire l'IP du client.
    # CLIENT_IP_HEADER : en-tête écrit par un proxy de confiance qui écrase la
    # valeur envoyée par le client (ex. cf-connecting-ip derrière Cloudflare).
    # Vide = X-Forwarded-For, lu à TRUSTED_PROXY_COUNT crans de la droite
    # (0 = IP de connexion). Derrière Caddy seul (VPS, ADR-0018) : vide et 1.
    client_ip_header: str = ""
    trusted_proxy_count: int = 1

    # CORS
    cors_origins: str = ""

    # Super admin seed (optionnel — laissez vide pour ne pas créer de compte au démarrage)
    superadmin_phone: str = ""
    superadmin_password: SecretStr = SecretStr("")
    superadmin_email: str = ""

    # Backoffice admin plateforme (clé JWT distincte de celle des commerçants ;
    # vide = accès admin désactivé)
    admin_jwt_secret_key: SecretStr = Field(
        SecretStr(""),
        validation_alias=AliasChoices("ADMIN_JWT_SECRET", "ADMIN_JWT_SECRET_KEY"),
    )
    admin_token_expire_minutes: int = 120
    admin_email: str = ""
    admin_password: SecretStr = SecretStr("")
    support_contact: str = ""
    # Numéro WhatsApp du support (indicatif pays inclus, ex. +225…), optionnel.
    support_whatsapp: str = ""
    # Build minimal de l'app mobile (versionCode Android) : en dessous, l'app
    # bloque sur un dialogue de mise à jour obligatoire. 0 = jamais de blocage.
    min_app_build: int = Field(0, ge=0)
    # Build minimal qui gère les membres (phase 8) : tant qu'un appareil actif
    # de la boutique est plus ancien, créer ou réactiver un employé est refusé
    # (409 DEVICES_OUTDATED, §9.7). 0 = pas de contrôle (app pas encore publiée).
    members_min_app_build: int = Field(0, ge=0)

    @model_validator(mode="after")
    def _check_admin_secret(self) -> "Settings":
        """Impose un secret admin robuste et distinct en staging/production."""
        secret = self.admin_jwt_secret_key.get_secret_value()
        if self.environment in ("staging", "production") and secret:
            if len(secret) < _MIN_ADMIN_SECRET_LENGTH:
                raise ValueError("ADMIN_JWT_SECRET doit faire au moins 32 caractères")
            if secret == self.jwt_secret_key.get_secret_value():
                raise ValueError("ADMIN_JWT_SECRET doit différer de JWT_SECRET_KEY")
        return self

    @model_validator(mode="after")
    def _check_pin_pepper(self) -> "Settings":
        """Impose un poivre de PIN robuste et distinct en staging/production (TD-2)."""
        if self.environment not in ("staging", "production"):
            return self
        pepper = self.pin_pepper.get_secret_value()
        if len(pepper) < _MIN_ADMIN_SECRET_LENGTH:
            raise ValueError("PIN_PEPPER doit faire au moins 32 caractères")
        if pepper in (
            self.jwt_secret_key.get_secret_value(),
            self.admin_jwt_secret_key.get_secret_value(),
        ):
            raise ValueError("PIN_PEPPER doit différer des secrets JWT")
        return self

    @property
    def cors_origins_list(self) -> list[str]:
        """Convertit la string CSV en liste."""
        if not self.cors_origins:
            return []
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    """Retourne l'instance de Settings (cached)."""
    return Settings()


settings = get_settings()
