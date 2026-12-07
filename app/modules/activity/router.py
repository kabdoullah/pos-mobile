"""Routes du module activity (phase 9 de Business)."""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Query, status

from app.core.db import TenantDbSession
from app.core.dependencies import CurrentStoreId, permission
from app.core.permissions import Permission
from app.modules.activity.schemas import ActivityKind, ActivityPage
from app.modules.activity.service import ActivityService
from app.modules.subscriptions.plans import Feature
from app.modules.subscriptions.service import SubscriptionService

router = APIRouter()


@router.get(
    "",
    response_model=ActivityPage,
    status_code=status.HTTP_200_OK,
    summary="Activité de la boutique (qui a fait quoi)",
    dependencies=[permission(Permission.ACTIVITY_VIEW)],
)
async def list_activity(
    db: TenantDbSession,
    store_id: CurrentStoreId,
    member_id: UUID | None = Query(None, description="Auteur ou membre visé"),
    since: datetime | None = Query(None, alias="from", description="Heure serveur, incluse"),
    until: datetime | None = Query(None, alias="to", description="Heure serveur, exclue"),
    kinds: list[ActivityKind] = Query([], alias="kind"),
    cursor: str | None = Query(None),
    limit: int = Query(50, ge=1, le=100),
) -> ActivityPage:
    """Ventes, retours, caisse, ajustements de stock et événements du journal
    (catalogue, membres, appareils, changements d'opérateur), de la plus récente
    à la plus ancienne par heure serveur. Formule Business (403 `PLAN_REQUIRED`).
    """
    await SubscriptionService(db).require(store_id, Feature.employee_activity)
    return await ActivityService(db).page(
        member_id=member_id,
        since=since,
        until=until,
        kinds=list(kinds),
        cursor=cursor,
        limit=limit,
    )
