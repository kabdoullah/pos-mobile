"""Dépendance FastAPI : contact d'un appareil (en-têtes de séquence, phase 6 §9.3)."""

from typing import Annotated

from fastapi import Header, Response

from app.core.db import TenantDbSession
from app.core.dependencies import CurrentActor
from app.modules.attribution.service import AttributionService

# Entier exact en JSON côté app (Dart, JavaScript) : < 2^53.
SeqHeader = Annotated[int | None, Header(ge=0, lt=2**53)]


async def record_device_contact(
    response: Response,
    db: TenantDbSession,
    actor: CurrentActor,
    x_device_seq_head: SeqHeader = None,
    x_roster_version: SeqHeader = None,
) -> None:
    """Enregistre le contact d'un appareil enregistré et renvoie `X-Min-Next-Seq`.

    Sans appareil (ancien jeton) : rien. Les en-têtes sont facultatifs (ancienne
    app) ; l'en-tête de réponse est toujours posé pour un appareil.
    """
    if actor.device_id is None:
        return
    min_next = await AttributionService(db).record_contact(
        actor.store_id, actor.device_id, x_device_seq_head, x_roster_version
    )
    response.headers["X-Min-Next-Seq"] = str(min_next)
