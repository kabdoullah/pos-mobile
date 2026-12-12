"""Journal d'activité de la boutique (ADR-0019, §11 du document de conception).

Les événements serveur sont écrits par le service qui agit, dans la même
transaction que l'action ; ceux du catalogue par trigger (c0c200c8fae6) ;
ceux de l'appareil par POST /sync/activity. La consultation (phase 9) lit les
opérations dans leurs tables et le journal, sans recopie.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.attribution import Author
from app.core.pagination import decode_cursor, encode_cursor
from app.modules.activity.models import StoreActivityLog
from app.modules.activity.repository import ActivityFilter, ActivityRepository
from app.modules.activity.schemas import ActivityEvent, ActivityItem, ActivityPage


class ActivityService:
    """Écriture et consultation du journal."""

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
        """Enregistre un événement serveur. `details` : jamais de PIN, mot de passe ni secret."""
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

    async def exists(self, event_id: UUID) -> bool:
        """Événement de l'appareil déjà reçu (idempotence, avant tout contrôle d'auteur)."""
        return await self.repo.exists(event_id)

    async def record_device_event(
        self,
        store_id: UUID,
        event_id: UUID,
        event: ActivityEvent,
        author: Author,
        *,
        occurred_at: datetime,
        target_member_id: UUID | None,
        details: dict[str, Any],
    ) -> None:
        """Enregistre un événement de l'appareil, avec son auteur contrôlé (§9.4)."""
        await self.repo.add(
            StoreActivityLog(
                id=event_id,
                store_id=store_id,
                event_type=event.value,
                actor_member_id=author.member_id,
                target_member_id=target_member_id,
                device_id=author.device_id,
                device_seq=author.device_seq,
                attribution_status=author.status.value,
                client_occurred_at=occurred_at,
                details=details,
            )
        )

    async def page(
        self,
        *,
        member_id: UUID | None,
        since: datetime | None,
        until: datetime | None,
        kinds: list[str],
        cursor: str | None,
        limit: int,
    ) -> ActivityPage:
        """Activité de la boutique, de la plus récente à la plus ancienne (heure serveur)."""
        filters = ActivityFilter(member_id, since, until, tuple(kinds))
        rows = await self.repo.page(filters, limit + 1, _parse_cursor(cursor))
        has_more = len(rows) > limit
        rows = rows[:limit]
        last = rows[-1] if has_more and rows else None
        return ActivityPage(
            items=[ActivityItem.model_validate(r, from_attributes=True) for r in rows],
            next_cursor=encode_cursor(
                {"at": last.at.isoformat(), "id": str(last.id), "kind": last.kind}
            )
            if last is not None
            else None,
            has_more=has_more,
        )


def _parse_cursor(cursor: str | None) -> tuple[datetime, UUID, str] | None:
    data = decode_cursor(cursor) if cursor else None
    if not data:
        return None
    try:
        return datetime.fromisoformat(str(data["at"])), UUID(str(data["id"])), str(data["kind"])
    except (KeyError, ValueError):
        return None
