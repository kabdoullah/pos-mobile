"""Réconciliation horaire des formules (phase 7b, §9.8, TD-3).

Lancée chaque heure par le cron du serveur dans le conteneur API :
`python -m app.jobs.reconcile_plans`. Connexion en `pos_app` (RLS active) :

1. liste, sous le contexte admin (politiques de lecture sur stores et
   store_members), les boutiques à examiner : suspendues, ou avec des
   employés actifs ; aucune donnée métier n'est lue ;
2. réconcilie chaque boutique dans sa propre transaction, sous son contexte
   (`MemberService.reconcile_plan`, idempotent et verrouillé : sans risque
   face à une requête concurrente).

Garantie : au plus une heure après la fin des droits Business, aucun employé
non propriétaire n'est actif, même dans une boutique sans activité.
"""

import asyncio
import sys
from uuid import UUID

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.db import AsyncSessionLocal, check_db_role_on_startup
from app.core.logging import setup_logging
from app.modules.members.service import MemberService

logger = structlog.get_logger()


async def stores_to_check(maker: async_sessionmaker[AsyncSession]) -> list[UUID]:
    """Boutiques suspendues par la formule, ou qui ont des employés actifs."""
    async with maker() as db:
        await db.execute(text("SET LOCAL app.is_platform_admin = 'on'"))
        rows = await db.execute(
            text(
                "SELECT s.id FROM stores s "
                "WHERE s.members_plan_suspended_at IS NOT NULL OR EXISTS ("
                "  SELECT 1 FROM store_members m "
                "  WHERE m.store_id = s.id AND m.is_active AND m.role <> 'owner') "
                "ORDER BY s.id"
            )
        )
        ids = [r[0] for r in rows]
        await db.rollback()
    return ids


async def run(maker: async_sessionmaker[AsyncSession] = AsyncSessionLocal) -> tuple[int, int]:
    """Réconcilie les boutiques à examiner ; renvoie (examinées, en échec)."""
    store_ids = await stores_to_check(maker)
    failed = 0
    for store_id in store_ids:
        try:
            async with maker() as db:
                await MemberService(db).reconcile_plan(store_id)
                await db.commit()
        except Exception:
            failed += 1
            logger.exception("reconcile_plan_failed", store_id=str(store_id))
    logger.info("reconcile_plans_done", checked=len(store_ids), failed=failed)
    return len(store_ids), failed


async def _main() -> int:
    # Comme l'API : refus de tourner avec un rôle qui ignore la RLS (staging/prod).
    await check_db_role_on_startup()
    _, failed = await run()
    return failed


def main() -> None:
    setup_logging()
    sys.exit(1 if asyncio.run(_main()) else 0)


if __name__ == "__main__":
    main()
