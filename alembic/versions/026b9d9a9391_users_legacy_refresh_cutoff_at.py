"""users.legacy_refresh_cutoff_at.

Revision ID: 026b9d9a9391
Revises: 1bb4101967a3
Create Date: 2026-12-04

Phase 3 de Ma Caisse Business (ADR-0019), correctif de sécurité : date du
dernier enregistrement d'appareil d'un compte. Tout refresh JWT historique
émis avant est refusé, pour qu'un refresh volé ne puisse pas réenregistrer
un appareil révoqué. Colonne nullable, aucune donnée modifiée.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "026b9d9a9391"
down_revision: str | None = "1bb4101967a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE users ADD COLUMN legacy_refresh_cutoff_at TIMESTAMPTZ NULL;")


def downgrade() -> None:
    op.execute("ALTER TABLE users DROP COLUMN legacy_refresh_cutoff_at;")
