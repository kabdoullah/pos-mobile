"""Accès aux données du module activity."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.activity.models import StoreActivityLog


class ActivityRepository:
    """Repository du journal (insertion seule : la table est immuable)."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def add(self, entry: StoreActivityLog) -> None:
        """Ajoute un événement (contexte boutique posé, RLS)."""
        self.db.add(entry)
        await self.db.flush()
