"""store_id_for_owner : retrouver la boutique d'un utilisateur sous RLS.

Revision ID: c8e1f4a2b7d9
Revises: b5d8e2f4a6c1
Create Date: 2026-11-30

La politique rls_stores_self_access ne laisse voir une boutique que si
app.current_store_id vaut son id. Or la connexion, le rafraîchissement du
token, la création de boutique et la suppression de compte doivent trouver la
boutique d'un utilisateur AVANT de connaître son id. Avec un rôle soumis à la
RLS (pos_app, VPS — ADR-0018), cette recherche ne voyait rien : le token
partait sans store_id et toutes les routes boutique répondaient 401.

store_id_for_owner(owner) renvoie seulement l'id de la boutique (ou NULL), en
SECURITY DEFINER : elle s'exécute avec les droits du rôle des migrations
(propriétaire des tables, superutilisateur), qui n'est pas filtré par la RLS.
Aucune autre colonne n'est exposée ; l'appelant pose ensuite
app.current_store_id et lit la boutique sous RLS.

Schéma uniquement : aucune donnée n'est modifiée. Downgrade : suppression de la
fonction.

ATTENTION : SQL raw (fonction) non détecté par autogenerate.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c8e1f4a2b7d9"
down_revision: str | None = "b5d8e2f4a6c1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION store_id_for_owner(p_owner_id uuid)
        RETURNS uuid
        LANGUAGE sql
        STABLE
        SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $$ SELECT id FROM stores WHERE owner_id = p_owner_id $$;
    """)


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS store_id_for_owner(uuid);")
