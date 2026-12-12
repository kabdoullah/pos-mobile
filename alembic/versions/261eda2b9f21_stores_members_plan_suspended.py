"""stores.members_plan_suspended_at : employés suspendus par le déclassement de formule.

Revision ID: 261eda2b9f21
Revises: 9d4b7e1a3c62
Create Date: 2026-12-05

Phase 7b de Ma Caisse Business (§9.8, TD-3). Marqueur posé par
MemberService.reconcile_plan quand la boutique perd la formule Business avec
des employés actifs (passés en `plan_downgrade`), remis à NULL au retour en
Business (seuls ces membres sont réactivés). Colonne nullable, sans backfill :
aucune boutique n'est suspendue avant la première réconciliation.

Downgrade : refusé si une boutique est suspendue (ses employés ne seraient
plus jamais réactivés automatiquement).

Sauvegarde obligatoire avant application en production.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "261eda2b9f21"
down_revision: str | None = "9d4b7e1a3c62"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE stores ADD COLUMN members_plan_suspended_at TIMESTAMPTZ NULL;")


def downgrade() -> None:
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM stores WHERE members_plan_suspended_at IS NOT NULL) THEN
                RAISE EXCEPTION 'stores with plan-suspended members exist: downgrade refused';
            END IF;
        END $$;
    """)
    op.execute("ALTER TABLE stores DROP COLUMN members_plan_suspended_at;")
