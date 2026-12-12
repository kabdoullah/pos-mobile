"""store_id_for_owner : exécution réservée à pos_app.

Revision ID: c119812f7d7b
Revises: 985be052730f
Create Date: 2026-12-03

TD-7 (phase 1 de Ma Caisse Business). store_id_for_owner est SECURITY DEFINER
et appartient au rôle des migrations (superutilisateur). PostgreSQL accorde
EXECUTE à PUBLIC par défaut : lu en production le 2026-12-02 (V-P1), la
fonction n'avait aucune ACL, donc tout rôle pouvait l'appeler.

On retire le droit à PUBLIC et on le donne au seul rôle de l'API, pos_app,
s'il existe (il est créé par scripts/postgres-init sur le VPS et par
tests/conftest.py avant les migrations). Les deux instructions tournent dans
la même transaction : l'API ne perd jamais l'accès.

Schéma (droits) uniquement : aucune donnée n'est modifiée. Downgrade : le
droit est rendu à PUBLIC (état précédent).

ATTENTION : SQL raw (droits) non détecté par autogenerate.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c119812f7d7b"
down_revision: str | None = "985be052730f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("REVOKE EXECUTE ON FUNCTION store_id_for_owner(uuid) FROM PUBLIC;")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'pos_app') THEN
                GRANT EXECUTE ON FUNCTION store_id_for_owner(uuid) TO pos_app;
            END IF;
        END $$;
    """)


def downgrade() -> None:
    op.execute("GRANT EXECUTE ON FUNCTION store_id_for_owner(uuid) TO PUBLIC;")
