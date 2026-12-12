"""Routes du module attribution (phase 6b)."""

from fastapi import APIRouter, Query, status

from app.core.db import TenantDbSession
from app.core.dependencies import CurrentStoreId, permission
from app.core.permissions import Permission
from app.modules.attribution.schemas import OperationsToReview
from app.modules.attribution.service import AttributionService

router = APIRouter()


@router.get(
    "/to-review",
    response_model=OperationsToReview,
    status_code=status.HTTP_200_OK,
    summary="Opérations à vérifier (fenêtres hors ligne)",
    dependencies=[permission(Permission.ACTIVITY_VIEW)],
)
async def operations_to_review(
    db: TenantDbSession,
    _store_id: CurrentStoreId,
    cursor: str | None = Query(None),
    limit: int = Query(50, ge=1, le=100),
) -> OperationsToReview:
    """Ventes, retours, mouvements, ouvertures et clôtures de caisse acceptés en
    fenêtre hors ligne : créés après la désactivation de leur auteur ou la
    révocation de leur appareil, avant que l'appareil le sache (§9.4).

    Triés par heure serveur de réception, du plus récent au plus ancien.
    """
    return await AttributionService(db).to_review(cursor, limit)
