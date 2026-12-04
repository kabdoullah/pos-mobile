"""Journal d'activité de la boutique (ADR-0019).

Les événements serveur sont écrits par le service qui agit, dans la même
transaction que l'action. La consultation arrive en phase 9.
"""

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.activity.models import StoreActivityLog
from app.modules.activity.repository import ActivityRepository
from app.modules.activity.schemas import ActivityEvent


class ActivityService:
    """Écriture des événements du journal."""

    def __init__(self, db: AsyncSession) -> None:
        self.repo = ActivityRepository(db)

    async def record(
        self,
        store_id: UUID,
        event: ActivityEvent,
        *,
        actor_member_id: UUID | None = None,
        target_member_id: UUID | None = None,
        device_id: UUID | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Enregistre un événement. `details` : jamais de PIN, mot de passe ni secret."""
        await self.repo.add(
            StoreActivityLog(
                store_id=store_id,
                event_type=event.value,
                actor_member_id=actor_member_id,
                target_member_id=target_member_id,
                device_id=device_id,
                details=details or {},
            )
        )
