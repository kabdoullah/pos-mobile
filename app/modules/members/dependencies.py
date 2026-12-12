"""Dépendances FastAPI du module members."""

from app.core.db import TenantDbSession
from app.core.dependencies import CurrentStoreId
from app.modules.members.service import MemberService


async def reconcile_store_plan(db: TenantDbSession, store_id: CurrentStoreId) -> None:
    """Réconcilie la formule avant la route (§9.8, TD-3).

    Sur /sync/* : aucune opération n'est classée avant que les employés d'une
    boutique déclassée soient suspendus.
    """
    await MemberService(db).reconcile_plan(store_id)
