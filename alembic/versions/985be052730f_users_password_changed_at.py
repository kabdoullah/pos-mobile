"""users.password_changed_at : révoquer les sessions après un changement de mot de passe.

Revision ID: 985be052730f
Revises: c8e1f4a2b7d9
Create Date: 2026-12-03

TD-4 (phase 1 de Ma Caisse Business) : la réinitialisation du mot de passe
renseigne cette date ; tout jeton commerçant émis avant (ou sans `iat`, format
antérieur) est alors refusé, au refresh et sur toutes les routes protégées
(app.core.security.session_revoked).

Schéma uniquement, colonne nullable sans valeur par défaut : aucune donnée
n'est modifiée, et NULL signifie « jamais changé » (les sessions existantes
restent valables). Downgrade : suppression de la colonne.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "985be052730f"
down_revision: str | None = "c8e1f4a2b7d9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("password_changed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("users", "password_changed_at")
