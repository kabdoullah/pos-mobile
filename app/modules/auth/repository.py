"""Accès aux données du module auth."""

from datetime import UTC, datetime
from uuid import UUID

from pydantic import EmailStr
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.models import EmailVerificationToken, PasswordResetToken, User


class UserRepository:
    """Repository pour l'entité User."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def get_by_id(self, user_id: UUID) -> User | None:
        """Retourne l'utilisateur par son id, ou None."""
        stmt = select(User).where(User.id == user_id)
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_phone(self, phone: str) -> User | None:
        """Retourne l'utilisateur par son numéro de téléphone, ou None."""
        stmt = select(User).where(User.phone_number == phone)
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_email(self, email: EmailStr) -> User | None:
        """Retourne l'utilisateur par son email (insensible à la casse), ou None."""
        stmt = select(User).where(User.email == email.lower())
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def create(self, user: User) -> User:
        """Crée un nouvel utilisateur."""
        self.db.add(user)
        await self.db.flush()
        await self.db.refresh(user)
        return user

    async def update_display_name(self, user: User, display_name: str | None) -> User:
        """Met à jour le nom affiché sur les reçus."""
        user.display_name = display_name
        await self.db.flush()
        await self.db.refresh(user)
        return user

    async def cut_off_legacy_refresh(self, user_id: UUID) -> None:
        """Refuse désormais les refresh JWT historiques déjà émis pour ce compte."""
        await self.db.execute(
            update(User)
            .where(User.id == user_id)
            .values(legacy_refresh_cutoff_at=datetime.now(UTC))
        )

    async def update_password(self, user: User, new_password_hash: str) -> User:
        """Met à jour le mot de passe et révoque toutes les sessions antérieures (TD-4).

        L'horloge est celle de l'API, comme l'`iat` des jetons : un jeton émis
        après cet instant reste valable, tout jeton antérieur est refusé.
        """
        user.password_hash = new_password_hash
        user.password_changed_at = datetime.now(UTC)
        await self.db.flush()
        return user

    async def update_email(self, user: User, email: str) -> User:
        """Remplace l'email du compte ; la nouvelle adresse repart non vérifiée."""
        user.email = email
        user.email_verified_at = None
        await self.db.flush()
        await self.db.refresh(user)
        return user

    async def mark_email_verified(self, user: User) -> None:
        """Marque l'adresse email de l'utilisateur comme vérifiée."""
        user.email_verified_at = datetime.now(UTC)
        await self.db.flush()

    async def delete(self, user: User) -> None:
        """Supprime définitivement l'utilisateur (tokens e-mail/reset en CASCADE)."""
        await self.db.execute(delete(User).where(User.id == user.id))
        self.db.expunge(user)


class EmailVerificationTokenRepository:
    """Repository pour EmailVerificationToken."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def create(
        self, user_id: UUID, token_hash: str, expires_at: datetime
    ) -> EmailVerificationToken:
        """Crée et persiste un token de vérification email."""
        token = EmailVerificationToken(
            user_id=user_id, token_hash=token_hash, expires_at=expires_at
        )
        self.db.add(token)
        await self.db.flush()
        await self.db.refresh(token)
        return token

    async def get_by_hash(self, token_hash: str) -> EmailVerificationToken | None:
        """Retourne le token correspondant au hash, ou None."""
        stmt = select(EmailVerificationToken).where(EmailVerificationToken.token_hash == token_hash)
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def mark_used(self, token: EmailVerificationToken) -> None:
        """Marque le token comme utilisé."""
        token.used_at = datetime.now(UTC)
        await self.db.flush()

    async def invalidate_previous(self, user_id: UUID) -> None:
        """Invalide tous les tokens non utilisés d'un utilisateur avant d'en créer un nouveau."""
        stmt = (
            update(EmailVerificationToken)
            .where(
                EmailVerificationToken.user_id == user_id,
                EmailVerificationToken.used_at.is_(None),
            )
            .values(used_at=datetime.now(UTC))
        )
        await self.db.execute(stmt)


class PasswordResetTokenRepository:
    """Repository pour PasswordResetToken."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def create(
        self, user_id: UUID, token_hash: str, expires_at: datetime
    ) -> PasswordResetToken:
        """Crée et persiste un token de réinitialisation de mot de passe."""
        token = PasswordResetToken(user_id=user_id, token_hash=token_hash, expires_at=expires_at)
        self.db.add(token)
        await self.db.flush()
        await self.db.refresh(token)
        return token

    async def get_by_hash(self, token_hash: str) -> PasswordResetToken | None:
        """Retourne le token correspondant au hash, ou None."""
        stmt = select(PasswordResetToken).where(PasswordResetToken.token_hash == token_hash)
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def consume(self, token_hash: str) -> UUID | None:
        """Marque le token utilisé s'il est valide et retourne son user_id, sinon None.

        Une seule requête UPDATE : deux requêtes simultanées avec le même token ne
        peuvent pas réussir toutes les deux (la seconde revoit used_at après le verrou).
        """
        now = datetime.now(UTC)
        stmt = (
            update(PasswordResetToken)
            .where(
                PasswordResetToken.token_hash == token_hash,
                PasswordResetToken.used_at.is_(None),
                PasswordResetToken.expires_at > now,
            )
            .values(used_at=now)
            .returning(PasswordResetToken.user_id)
        )
        return (await self.db.execute(stmt)).scalar_one_or_none()

    async def invalidate_unused(self, user_id: UUID) -> None:
        """Invalide tous les tokens non utilisés d'un utilisateur."""
        stmt = (
            update(PasswordResetToken)
            .where(PasswordResetToken.user_id == user_id, PasswordResetToken.used_at.is_(None))
            .values(used_at=datetime.now(UTC))
        )
        await self.db.execute(stmt)
